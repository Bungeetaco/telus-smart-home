"""The entry migration from the library-0.5 generation of this integration.

Why this exists: an install made by that generation holds a version 4 entry and
entities whose unique ids the vendored platforms spell differently. If the
migration misses one, nothing fails: the platform creates the entity again
under the new id and the original, with its history and its place in
dashboards and automations, is left behind dead.
"""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.telus_smarthome_alarmdotcom import async_migrate_entry

from .conftest import DOMAIN, EMAIL

OLD_DATA = {
    "username": EMAIL,
    "password": "hunter2",
    "2fa_cookie": "trusted-device",
    "clip_link_secret": "a" * 64,
}
OLD_OPTIONS = {
    "arm_code": "1234",
    "arm_home_options": [],
    "arm_away_options": [],
    "arm_night_options": [],
    "update_interval": 30,
    "ws_reconnect_timeout": 300,
    "call_enabled": True,
    "call_target": "+15555550100",
}


def old_entry(hass: HomeAssistant, **overrides) -> MockConfigEntry:
    kwargs = dict(domain=DOMAIN, unique_id=EMAIL, data=dict(OLD_DATA), options=dict(OLD_OPTIONS),
                  version=4, minor_version=1)
    kwargs.update(overrides)
    entry = MockConfigEntry(**kwargs)
    entry.add_to_hass(hass)
    return entry


def register(hass, entry, domain, unique_id):
    return er.async_get(hass).async_get_or_create(domain, DOMAIN, unique_id, config_entry=entry).entity_id


async def test_entry_reaches_the_current_schema_and_keeps_its_data(hass: HomeAssistant) -> None:
    entry = old_entry(hass)

    assert await async_migrate_entry(hass, entry) is True

    assert (entry.version, entry.minor_version) == (5, 2)
    # Without this key the vendored hub signs in to Alarm.com itself.
    assert entry.data["provider"] == "telus"
    for key, value in OLD_DATA.items():
        assert entry.data[key] == value, f"{key} did not survive the migration"
    assert entry.unique_id == EMAIL
    # The vendored step drops the two options of the old polling design ...
    assert "update_interval" not in entry.options
    assert "ws_reconnect_timeout" not in entry.options
    # ... and nothing else: the arm code and the fork's call settings stay.
    assert entry.options["arm_code"] == "1234"
    assert entry.options["call_enabled"] is True
    assert entry.options["call_target"] == "+15555550100"


async def test_sub_entities_keep_their_entity_ids_under_the_new_unique_ids(hass: HomeAssistant) -> None:
    entry = old_entry(hass)
    registry = er.async_get(hass)
    malfunction = register(hass, entry, "binary_sensor", "100-7_malfunction")
    debug = register(hass, entry, "button", "100-7_debug")
    zone = register(hass, entry, "binary_sensor", "100-7")
    panel = register(hass, entry, "alarm_control_panel", "100-1")
    siren = register(hass, entry, "button", "5551_siren")
    bridge_state = register(hass, entry, "binary_sensor", f"{entry.entry_id}_camera_bridge")

    assert await async_migrate_entry(hass, entry) is True

    assert registry.async_get(malfunction).unique_id == "100-7_Malfunction"
    assert registry.async_get(debug).unique_id == "100-7_Debug"
    # Main entities and the fork's own are already spelled the same way.
    assert registry.async_get(zone).unique_id == "100-7"
    assert registry.async_get(panel).unique_id == "100-1"
    assert registry.async_get(siren).unique_id == "5551_siren"
    assert registry.async_get(bridge_state).unique_id == f"{entry.entry_id}_camera_bridge"


async def test_rename_is_per_domain(hass: HomeAssistant) -> None:
    """A button is not renamed by the binary-sensor rule, nor the reverse."""
    entry = old_entry(hass)
    registry = er.async_get(hass)
    odd_button = register(hass, entry, "button", "100-7_malfunction")
    odd_sensor = register(hass, entry, "sensor", "100-7_debug")

    assert await async_migrate_entry(hass, entry) is True

    assert registry.async_get(odd_button).unique_id == "100-7_malfunction"
    assert registry.async_get(odd_sensor).unique_id == "100-7_debug"


async def test_entities_without_a_successor_are_removed(hass: HomeAssistant) -> None:
    entry = old_entry(hass)
    registry = er.async_get(hass)
    gone = [
        register(hass, entry, "binary_sensor", "100-7_battery"),
        register(hass, entry, "number", "100-9_led_brightness"),
        register(hass, entry, "select", "100-9_indoor_chime"),
        register(hass, entry, "select", "100-9_led_color"),
        register(hass, entry, "switch", "100-9_outdoor_chime_onoff"),
    ]
    # The fork's bridge-served camera settings share those domains and must stay.
    kept = [
        register(hass, entry, "number", "5551_speaker_volume"),
        register(hass, entry, "select", "5551_led_color_mode"),
        register(hass, entry, "switch", "5551_hdr"),
        register(hass, entry, "sensor", "100-7_battery"),
    ]

    assert await async_migrate_entry(hass, entry) is True

    for entity_id in gone:
        assert registry.async_get(entity_id) is None, f"{entity_id} should have been removed"
    for entity_id in kept:
        assert registry.async_get(entity_id) is not None, f"{entity_id} was removed"


async def test_a_rename_never_overwrites_an_existing_entity(hass: HomeAssistant) -> None:
    entry = old_entry(hass)
    registry = er.async_get(hass)
    old = register(hass, entry, "binary_sensor", "100-7_malfunction")
    new = register(hass, entry, "binary_sensor", "100-7_Malfunction")

    assert await async_migrate_entry(hass, entry) is True

    assert registry.async_get(old).unique_id == "100-7_malfunction"
    assert registry.async_get(new).unique_id == "100-7_Malfunction"


async def test_other_entries_entities_are_untouched(hass: HomeAssistant) -> None:
    entry = old_entry(hass)
    other = old_entry(hass, unique_id="someone@example.com", version=5, minor_version=2)
    registry = er.async_get(hass)
    theirs = register(hass, other, "binary_sensor", "200-7_malfunction")

    assert await async_migrate_entry(hass, entry) is True

    assert registry.async_get(theirs).unique_id == "200-7_malfunction"


async def test_a_current_entry_is_left_alone(hass: HomeAssistant) -> None:
    entry = old_entry(hass, version=5, minor_version=2, data={**OLD_DATA, "provider": "telus"})
    registry = er.async_get(hass)
    # Not a leftover: at this schema, an id of this shape is whatever a newer
    # release made it, and is not this step's to rename.
    entity_id = register(hass, entry, "binary_sensor", "100-7_malfunction")

    assert await async_migrate_entry(hass, entry) is True

    assert registry.async_get(entity_id).unique_id == "100-7_malfunction"
    assert (entry.version, entry.minor_version) == (5, 2)


async def test_an_entry_from_a_newer_release_is_refused(hass: HomeAssistant) -> None:
    entry = old_entry(hass, version=6, minor_version=1)

    assert await async_migrate_entry(hass, entry) is False

    assert (entry.version, entry.minor_version) == (6, 1)
    assert "provider" not in entry.data


async def test_flow_and_migration_agree_on_the_schema() -> None:
    """A new entry must be written at the schema old ones are migrated to."""
    from custom_components.telus_smarthome_alarmdotcom import ENTRY_MINOR_VERSION, ENTRY_VERSION
    from custom_components.telus_smarthome_alarmdotcom.config_flow import TelusFlowHandler

    assert (TelusFlowHandler.VERSION, TelusFlowHandler.MINOR_VERSION) == (ENTRY_VERSION, ENTRY_MINOR_VERSION)
