"""Fixtures shared by the real-Home-Assistant suites."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

DOMAIN = "telus_smarthome_alarmdotcom"
PKG = f"custom_components.{DOMAIN}"

EMAIL = "owner@example.com"
SYSTEM_ID = "100"
PARTITION_ID = "100-1"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Let Home Assistant's test harness load `custom_components`."""
    return


@pytest.fixture(autouse=True)
def bridge_offline():
    """No camera bridge: its two setup-time coordinators return nothing.

    Nothing in these suites may open a socket; the bridge-served features have
    their own suites one directory up.
    """
    with (
        patch(f"{PKG}.camera.CameraBridgeCoordinator._async_update_data", AsyncMock(return_value={})),
        patch(f"{PKG}.event.ActivityHistoryCoordinator._async_update_data", AsyncMock(return_value=[])),
    ):
        yield


@pytest.fixture
def mock_hub(hass):
    """A hub that signs in without a network, shaped as entry setup uses it."""
    hub = MagicMock()
    hub.hass = hass
    hub.initialize = AsyncMock(return_value=True)
    hub.close = AsyncMock(return_value=True)
    hub.async_shutdown = AsyncMock(return_value=None)
    hub.api.partitions = [SimpleNamespace(id=PARTITION_ID, name="Panel")]
    hub.api.resources = {PARTITION_ID: object(), "100-7": object()}
    hub.api.active_system.id = SYSTEM_ID
    hub.auth_health = "ok"
    hub.auth_health_detail = None
    hub.last_auth_success = None
    return hub


@pytest.fixture
def mock_library_bridge():
    """The library's AlarmBridge as the config flow uses it: a clean sign-in."""
    bridge = MagicMock()
    bridge.login = AsyncMock(return_value=None)
    bridge.close = AsyncMock(return_value=None)
    bridge.fetch_active_system = AsyncMock(return_value=SimpleNamespace(id=SYSTEM_ID, name="Home"))
    bridge.auth_controller.user_email = EMAIL
    with patch(f"{PKG}.upstream.config_flow.pyadc.AlarmBridge", return_value=bridge) as cls:
        bridge.cls = cls
        yield bridge
