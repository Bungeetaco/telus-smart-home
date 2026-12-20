"""TelusHub: what this integration adds around the vendored hub.

Why this exists: the vendored hub removes a registered device when Alarm.com
stops listing its id. The camera bridge's devices are registered under ids
Alarm.com's device catalogue may or may not carry, and a removed device takes
its entities, their history and their dashboard places with it. The hub also
feeds the Auth Health sensor, which is what tells the owner that the
integration needs signing in again.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant.common import MockConfigEntry

from custom_components.telus_smarthome_alarmdotcom import hub as hub_module  # isort: skip  (makes the library importable)

import _telus_pyalarmdotcomajax as pyadc
from custom_components.telus_smarthome_alarmdotcom.const import (
    ARMING_DEVICE_MODEL,
    BRIDGE_CAMERA_MANUFACTURER,
    PLATFORMS,
)
from custom_components.telus_smarthome_alarmdotcom.upstream import const as upstream_const
from custom_components.telus_smarthome_alarmdotcom.upstream import hub as upstream_hub

from .conftest import DOMAIN, EMAIL, PKG


@pytest.fixture
def api():
    api = MagicMock()
    api.refresh_all_resources = AsyncMock(return_value=None)
    api.initialize = AsyncMock(return_value=None)
    api.close = AsyncMock(return_value=None)
    api.start_event_monitoring = AsyncMock(return_value=None)
    return api


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=EMAIL, version=5, minor_version=2,
        data={"username": EMAIL, "password": "hunter2", "provider": "telus", "2fa_cookie": "trusted"},
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def hub(hass: HomeAssistant, entry, api):
    with patch(f"{PKG}.upstream.hub._AlarmBridgeWithHeartbeat", return_value=api) as cls:
        hub = hub_module.TelusHub(hass, entry)
    hub.bridge_class = cls
    # The hub put its recorder in the library method's place; the tests script
    # the library method it wraps.
    api.library_refresh = hub._library_refresh
    hub._async_handle_ws_death = AsyncMock()
    return hub


def deleted(resource_id: str) -> pyadc.ResourceEventMessage:
    return pyadc.ResourceEventMessage(topic=pyadc.EventBrokerTopic.RESOURCE_DELETED, id=resource_id)


def test_the_vendored_hub_unloads_this_integrations_platforms() -> None:
    assert list(upstream_const.PLATFORMS) == list(PLATFORMS)
    # The vendored hub must be reading the same list object that was rewritten.
    assert upstream_hub.PLATFORMS is upstream_const.PLATFORMS
    for platform in ("number", "select", "switch", "camera", "event"):
        assert platform in upstream_const.PLATFORMS


def test_the_hub_signs_in_to_telus_with_the_stored_token(hub) -> None:
    kwargs = hub.bridge_class.call_args.kwargs
    assert kwargs["telus"] is True
    assert kwargs["username"] == EMAIL
    assert kwargs["mfa_token"] == "trusted"


async def test_refresh_outcomes_become_auth_health(hub, api) -> None:
    changes: list[str] = []
    hub.async_add_health_listener(lambda: changes.append(hub.auth_health))
    assert hub.last_auth_success is None

    await hub._async_refresh_state()
    assert hub.auth_health == "ok"
    assert hub.last_auth_success is not None

    api.library_refresh.side_effect = pyadc.AuthenticationFailed("expired")
    await hub._async_refresh_state()
    assert hub.auth_health == "reauth_required"
    assert "AuthenticationFailed" in hub.auth_health_detail

    api.library_refresh.side_effect = None
    await hub._async_refresh_state()
    assert hub.auth_health == "ok"
    assert hub.auth_health_detail is None

    api.library_refresh.side_effect = TimeoutError()
    await hub._async_refresh_state()
    assert hub.auth_health == "telus_error"
    assert "TimeoutError" in hub.auth_health_detail

    assert changes == ["ok", "reauth_required", "ok", "telus_error"]


async def test_a_refused_endpoint_is_not_an_auth_problem(hub, api) -> None:
    await hub._async_refresh_state()
    stamp = hub.last_auth_success

    api.library_refresh.side_effect = pyadc.NotAuthorized("406")
    await hub._async_refresh_state()

    assert hub.auth_health == "ok"
    assert hub.last_auth_success == stamp


async def test_a_dead_event_connection_shows_and_clears(hub) -> None:
    hub._ws_dead = True
    hub._update_availability()
    assert hub.auth_health == "telus_error"
    assert "live update" in hub.auth_health_detail

    hub._ws_dead = False
    hub._update_availability()
    assert hub.auth_health == "ok"


async def test_a_dead_event_connection_never_hides_a_needed_reauth(hub, api) -> None:
    api.library_refresh.side_effect = pyadc.AuthenticationFailed("expired")
    await hub._async_refresh_state()

    hub._ws_dead = True
    hub._update_availability()
    assert hub.auth_health == "reauth_required"

    # The connection coming back does not mean the session is accepted again.
    hub._ws_dead = False
    hub._update_availability()
    assert hub.auth_health == "reauth_required"


def test_a_removed_listener_is_no_longer_called(hub) -> None:
    calls: list[int] = []
    remove = hub.async_add_health_listener(lambda: calls.append(1))
    hub._set_health("telus_error", "x")
    remove()
    remove()  # twice is harmless
    hub._set_health("ok", None)

    assert calls == [1]


def test_a_device_alarmcom_stopped_listing_is_removed(hass: HomeAssistant, hub, entry) -> None:
    registry = dr.async_get(hass)
    device = registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "100-7")}, manufacturer="Qolsys", model="Door sensor"
    )

    hub._remove_deleted_device(deleted("100-7"))

    assert registry.async_get(device.id) is None


@pytest.mark.parametrize(
    "stamp",
    [{"manufacturer": BRIDGE_CAMERA_MANUFACTURER, "model": "ADC-VDB750"}, {"model": ARMING_DEVICE_MODEL}],
    ids=["bridge camera", "paired phone"],
)
def test_a_device_the_bridge_registered_is_kept(hass: HomeAssistant, hub, entry, stamp) -> None:
    """Recognised by its stamp alone: the bridge is down and reports nothing."""
    registry = dr.async_get(hass)
    device = registry.async_get_or_create(config_entry_id=entry.entry_id, identifiers={(DOMAIN, "5551")}, **stamp)

    hub._remove_deleted_device(deleted("5551"))

    assert registry.async_get(device.id) is not None


@pytest.mark.parametrize("key", ["camera_coordinator", "arming_devices_coordinator"])
def test_a_device_the_bridge_reports_is_kept_whatever_its_stamp(hass: HomeAssistant, hub, entry, key) -> None:
    registry = dr.async_get(hass)
    device = registry.async_get_or_create(config_entry_id=entry.entry_id, identifiers={(DOMAIN, "5551")})
    hass.data[DOMAIN] = {entry.entry_id: {key: SimpleNamespace(data={"5551": {}})}}

    hub._remove_deleted_device(deleted("5551"))

    assert registry.async_get(device.id) is not None


async def test_shutdown_releases_the_hub_without_unloading_platforms(hass: HomeAssistant, hub, api) -> None:
    job = MagicMock()
    hub.close_jobs.append(job)

    with patch.object(hass.config_entries, "async_unload_platforms", AsyncMock()) as unload:
        await hub.async_shutdown()

    job.assert_called_once_with()
    assert hub.close_jobs == []
    api.close.assert_awaited_once()
    unload.assert_not_awaited()
