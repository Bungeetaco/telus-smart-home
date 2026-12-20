"""Entry setup, unload and the device-removal hook, with the hub mocked.

Why this exists: this integration's entry setup is its own, not the vendored
one, precisely so that it can leave vendored features off and release the hub
when a late step fails. Both are invisible when they regress: a feature that
starts polling the account, or a websocket left open by every failed setup.
"""

from __future__ import annotations

import threading
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import async_get_platforms
from pytest_homeassistant.common import MockConfigEntry

import custom_components.telus_smarthome_alarmdotcom as integration
from custom_components.telus_smarthome_alarmdotcom.const import PLATFORMS

from .conftest import DOMAIN, EMAIL, PARTITION_ID, PKG, SYSTEM_ID

DATA = {"username": EMAIL, "password": "hunter2", "provider": "telus"}
FORWARD = "homeassistant.config_entries.ConfigEntries.async_forward_entry_setups"


def make_entry(hass: HomeAssistant, **data) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=EMAIL, data={**DATA, **data}, version=5, minor_version=2)
    entry.add_to_hass(hass)
    return entry


async def setup(hass, entry, hub, forward=None):
    with (
        patch(f"{PKG}.hub.TelusHub", return_value=hub),
        patch(FORWARD, forward or AsyncMock(return_value=None)) as forwarded,
    ):
        result = await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return result, forwarded


async def test_setup_loads_the_entry_and_wires_what_the_platforms_read(hass: HomeAssistant, mock_hub) -> None:
    entry = make_entry(hass)

    result, forwarded = await setup(hass, entry, mock_hub)

    assert result is True
    assert entry.state is ConfigEntryState.LOADED
    mock_hub.initialize.assert_awaited_once()
    forwarded.assert_awaited_once_with(entry, PLATFORMS)

    store = hass.data[DOMAIN][entry.entry_id]
    assert store["hub"] is mock_hub
    assert "camera_coordinator" in store and "activity_coordinator" in store

    runtime = entry.runtime_data
    assert runtime.hub is mock_hub
    # The vendored browser-side camera session is never opened ...
    assert runtime.camera_session is None
    # ... and the vendored activity poll is built for the platforms that take it
    # as an argument, and never started: an unstarted tracker holds no timer.
    assert runtime.activity_feed_tracker._unsub_timer is None

    for service in ("speak", "bypass_sensors", "unpair_arming_device"):
        assert hass.services.has_service(DOMAIN, service), service
    # The vendored services are a second path to the panel and are not offered.
    for service in ("bypass_sensor", "unbypass_sensor", "light_timed_on", "get_activity_history"):
        assert not hass.services.has_service(DOMAIN, service), service


async def test_devices_other_devices_link_to_exist_before_the_platforms(hass: HomeAssistant, mock_hub) -> None:
    entry = make_entry(hass)
    service_id = (DOMAIN, f"{entry.entry_id}_integration")
    seen: dict[str, bool] = {}

    async def forward(config_entry, platforms):
        registry = dr.async_get(hass)
        seen["partition"] = registry.async_get_device_by_identifier((DOMAIN, PARTITION_ID), entry.entry_id) is not None
        seen["service"] = registry.async_get_device_by_identifier(service_id, entry.entry_id) is not None

    await setup(hass, entry, mock_hub, AsyncMock(side_effect=forward))

    assert seen == {"partition": True, "service": True}
    service = dr.async_get(hass).async_get_device_by_identifier(service_id, entry.entry_id)
    assert service.entry_type is dr.DeviceEntryType.SERVICE


async def test_clip_secret_is_generated_once_and_then_kept(hass: HomeAssistant, mock_hub) -> None:
    entry = make_entry(hass)
    await setup(hass, entry, mock_hub)
    secret = entry.data["clip_link_secret"]
    assert len(secret) == 64

    assert await hass.config_entries.async_unload(entry.entry_id)
    await setup(hass, entry, mock_hub)

    # Links already delivered to a phone are signed with it.
    assert entry.data["clip_link_secret"] == secret


async def test_clip_secret_is_written_before_the_hub_signs_in(hass: HomeAssistant, mock_hub) -> None:
    """The hub's update listener reloads the entry on any update made after it."""
    entry = make_entry(hass)
    had_secret: list[bool] = []

    async def initialize():
        had_secret.append("clip_link_secret" in entry.data)
        return True

    mock_hub.initialize = AsyncMock(side_effect=initialize)
    await setup(hass, entry, mock_hub)

    assert had_secret == [True]


async def test_a_failure_after_sign_in_releases_the_hub(hass: HomeAssistant, mock_hub) -> None:
    entry = make_entry(hass)

    result, _ = await setup(hass, entry, mock_hub, AsyncMock(side_effect=RuntimeError("platform import failed")))

    assert result is False
    assert entry.state is ConfigEntryState.SETUP_ERROR
    mock_hub.async_shutdown.assert_awaited_once()
    assert entry.entry_id not in hass.data[DOMAIN]


async def test_rejected_credentials_start_a_reauth(hass: HomeAssistant, mock_hub) -> None:
    import _telus_pyalarmdotcomajax as pyadc

    entry = make_entry(hass)
    # Raw, as if a vendored release stopped mapping it itself.
    mock_hub.initialize = AsyncMock(side_effect=pyadc.AuthenticationFailed("no"))

    result, forwarded = await setup(hass, entry, mock_hub)

    assert result is False
    assert entry.state is ConfigEntryState.SETUP_ERROR
    forwarded.assert_not_awaited()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


@pytest.mark.parametrize("error", ["unexpected", "timeout"])
async def test_a_failed_connection_is_retried_not_reauthenticated(hass: HomeAssistant, mock_hub, error) -> None:
    import _telus_pyalarmdotcomajax as pyadc

    entry = make_entry(hass)
    raised = pyadc.UnexpectedResponse("503") if error == "unexpected" else TimeoutError()
    mock_hub.initialize = AsyncMock(side_effect=raised)

    result, _ = await setup(hass, entry, mock_hub)

    assert result is False
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []


async def test_unload_closes_the_hub_and_removes_the_services(hass: HomeAssistant, mock_hub) -> None:
    entry = make_entry(hass)
    await setup(hass, entry, mock_hub)

    assert await hass.config_entries.async_unload(entry.entry_id)

    mock_hub.close.assert_awaited_once()
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert entry.entry_id not in hass.data[DOMAIN]
    for service in ("speak", "bypass_sensors", "unpair_arming_device"):
        assert not hass.services.has_service(DOMAIN, service), service


async def test_device_removal_is_allowed_only_for_devices_nothing_reports(hass: HomeAssistant, mock_hub) -> None:
    entry = make_entry(hass)
    await setup(hass, entry, mock_hub)
    hass.data[DOMAIN][entry.entry_id]["camera_coordinator"].data = {"5551": {}}
    registry = dr.async_get(hass)

    def device(identifier):
        return registry.async_get_or_create(config_entry_id=entry.entry_id, identifiers={(DOMAIN, identifier)})

    allowed = integration.async_remove_config_entry_device
    assert await allowed(hass, entry, device("100-7")) is False  # a library resource
    assert await allowed(hass, entry, device(SYSTEM_ID)) is False  # the system itself
    assert await allowed(hass, entry, device("5551")) is False  # a bridge camera
    assert await allowed(hass, entry, device(f"{entry.entry_id}_integration")) is False
    assert await allowed(hass, entry, device("100-99")) is True  # retired: nothing reports it

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert await allowed(hass, entry, device("100-7")) is True  # not loaded: protects nothing


async def test_every_platform_sets_up_and_unloads_for_real(hass: HomeAssistant, mock_hub) -> None:
    """All fourteen platforms, vendored halves included, against an empty account.

    Nothing is patched out but the network: this is what catches a platform
    module that no longer imports, or a vendored platform reading something off
    the entry that this integration's setup did not put there.
    """
    entry = make_entry(hass)
    mock_hub.api.partitions = []
    mock_hub.config_entry = entry
    mock_hub.available = True

    async def unload_platforms():
        return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    mock_hub.close = AsyncMock(side_effect=unload_platforms)

    async def no_bridge(*args, **kwargs):
        raise aiohttp.ClientConnectionError("no bridge in this test")

    with (
        patch(f"{PKG}.hub.TelusHub", return_value=mock_hub),
        patch(f"{PKG}.bridge_client.bridge_get", no_bridge),
        patch(f"{PKG}.sensor.bridge_get", no_bridge),
        patch(f"{PKG}.event.bridge_get", no_bridge),
        patch(f"{PKG}.camera.bridge_get", no_bridge),
        patch(f"{PKG}.switch.bridge_get", no_bridge),
        patch(f"{PKG}.camera_settings_coordinator.bridge_get", no_bridge),
        patch(f"{PKG}.arming_devices_coordinator.bridge_get", no_bridge),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id) is True
        await hass.async_block_till_done()

        assert entry.state is ConfigEntryState.LOADED
        loaded = {platform.domain for platform in async_get_platforms(hass, DOMAIN)}
        assert loaded == {str(platform) for platform in PLATFORMS}

        # The entities that exist with no bridge and no devices: this
        # integration's own, on its service device.
        registry = er.async_get(hass)
        unique_ids = {e.unique_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)}
        assert f"{entry.entry_id}_camera_bridge" in unique_ids
        assert f"{entry.entry_id}_auth_health" in unique_ids
        # Entities of vendored features that are left off.
        assert not [uid for uid in unique_ids if "recent_activity" in uid.lower() or "auto_off" in uid.lower()]

        auth_health = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_auth_health")
        assert hass.states.get(auth_health).state == "ok"

        # Nothing polls that sensor: it changes when the hub says its health did.
        mock_hub.async_add_health_listener.assert_called_once()
        mock_hub.auth_health = "reauth_required"
        mock_hub.auth_health_detail = "TELUS rejected the session."
        mock_hub.async_add_health_listener.call_args.args[0]()
        await hass.async_block_till_done()
        state = hass.states.get(auth_health)
        assert state.state == "reauth_required"
        assert state.attributes["detail"] == "TELUS rejected the session."

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_diagnostics_redact_what_this_integration_stores(hass: HomeAssistant, mock_hub) -> None:
    """The vendored redaction list does not know this integration's own secrets."""
    from custom_components.telus_smarthome_alarmdotcom import diagnostics

    entry = make_entry(hass, **{"2fa_cookie": "trusted-device", "clip_link_secret": "c" * 64})
    hass.config_entries.async_update_entry(
        entry,
        options={
            "arm_code": "1234",
            "call_sip_server": "pop.example.net",
            "call_sip_account": "100000_door",
            "call_sip_password": "sip-secret",
            "call_did": "+15555550100",
            "call_target": "+15555550101",
            "call_enabled": True,
        },
    )
    await setup(hass, entry, mock_hub)

    dump = await diagnostics.async_get_config_entry_diagnostics(hass, entry)

    text = repr(dump)
    for secret in ("hunter2", "trusted-device", "c" * 64, "1234", "sip-secret", "100000_door",
                   "pop.example.net", "+15555550100", "+15555550101", EMAIL):
        assert secret not in text, f"{secret!r} is in the diagnostics dump"
    assert dump["config_entry"]["options"]["call_enabled"] is True
    assert dump["telus"]["auth_health"] == "ok"


async def test_vendored_platforms_are_imported_off_the_event_loop_before_setup(hass: HomeAssistant, mock_hub) -> None:
    """A platform's setup runs in the event loop and must find nothing left to
    import: Home Assistant reports an import made there, and it stalls the loop."""
    from custom_components.telus_smarthome_alarmdotcom import upstream_platform

    entry = make_entry(hass)
    prepared: list[tuple[str, bool]] = []
    real_prepare = upstream_platform.prepare

    def recording_prepare(platform):
        prepared.append((platform, threading.current_thread() is threading.main_thread()))
        return real_prepare(platform)

    seen_at_forward: list[int] = []

    async def forward(config_entry, platforms):
        seen_at_forward.append(len(prepared))

    with patch.object(upstream_platform, "prepare", recording_prepare):
        await setup(hass, entry, mock_hub, AsyncMock(side_effect=forward))

    assert {platform for platform, _ in prepared} == set(upstream_platform.VENDORED_PLATFORMS)
    assert not [platform for platform, on_loop in prepared if on_loop], "imported in the event loop"
    assert seen_at_forward == [len(upstream_platform.VENDORED_PLATFORMS)]
