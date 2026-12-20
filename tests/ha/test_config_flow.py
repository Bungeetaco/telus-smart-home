"""The config and options flows: the vendored ones, as this integration runs them.

Why this exists: the vendored flow is written for an install that is nothing
but the vendored integration. Left as it is, it would offer a provider choice
defaulting to Alarm.com, key the entry by the system id (every existing entry is
keyed by the account email), and on reauthentication REPLACE the entry's data
with the credentials -- dropping the clip-link signing secret, after which
every clip link already delivered to a phone is dead for good.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_RECONFIGURE, SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry

from custom_components.telus_smarthome_alarmdotcom import config_flow

import _telus_pyalarmdotcomajax as pyadc  # isort: skip  (importable once the integration is)

from .conftest import DOMAIN, EMAIL, PKG

CREDS = {"username": EMAIL, "password": "new-password"}
ENTRY_DATA = {
    "username": EMAIL,
    "password": "old-password",
    "provider": "telus",
    "2fa_cookie": "trusted-device",
    "clip_link_secret": "c" * 64,
}


@pytest.fixture(autouse=True)
def no_real_setup():
    with (
        patch(f"{PKG}.async_setup_entry", AsyncMock(return_value=True)),
        patch(f"{PKG}.async_unload_entry", AsyncMock(return_value=True)),
    ):
        yield


@pytest.fixture
def bridge_sync():
    with patch.object(config_flow.TelusFlowHandler, "_async_sync_bridge_credentials", AsyncMock()) as sync:
        yield sync


def existing_entry(hass: HomeAssistant, **overrides) -> MockConfigEntry:
    kwargs = dict(domain=DOMAIN, unique_id=EMAIL, data=dict(ENTRY_DATA), version=5, minor_version=2)
    kwargs.update(overrides)
    entry = MockConfigEntry(**kwargs)
    entry.add_to_hass(hass)
    return entry


async def start(hass, source, entry=None):
    context = {"source": source}
    if entry is not None:
        context["entry_id"] = entry.entry_id
    return await hass.config_entries.flow.async_init(DOMAIN, context=context, data=None)


async def submit(hass, result, user_input):
    result = await hass.config_entries.flow.async_configure(result["flow_id"], user_input)
    await hass.async_block_till_done()
    return result


async def test_a_new_entry_is_a_telus_entry_keyed_by_the_account_email(
    hass: HomeAssistant, mock_library_bridge, bridge_sync
) -> None:
    result = await start(hass, SOURCE_USER)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "user"
    # One provider, so no choice: the vendored field defaults to Alarm.com.
    assert [str(key) for key in result["data_schema"].schema] == ["username", "password"]

    result = await submit(hass, result, {"username": f"  {EMAIL}\n", "password": " new-password "})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["provider"] == "telus"
    # A pasted trailing space or newline is otherwise a silent "wrong password".
    assert result["data"]["username"] == EMAIL
    assert result["data"]["password"] == "new-password"
    entry = result["result"]
    assert entry.unique_id == EMAIL
    assert (entry.version, entry.minor_version) == (5, 2)

    kwargs = mock_library_bridge.cls.call_args.kwargs
    assert kwargs["telus"] is True
    assert (kwargs["username"], kwargs["password"]) == (EMAIL, "new-password")
    # The flow's own library session is released; entry setup opens another.
    mock_library_bridge.close.assert_awaited()
    # Nothing to push: a bridge is told about CHANGED credentials only.
    bridge_sync.assert_not_awaited()


async def test_the_same_account_cannot_be_added_twice(hass: HomeAssistant, mock_library_bridge) -> None:
    existing_entry(hass)

    result = await submit(hass, await start(hass, SOURCE_USER), CREDS)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    mock_library_bridge.close.assert_awaited()


async def test_each_retry_releases_the_previous_attempts_session(hass: HomeAssistant, mock_library_bridge) -> None:
    mock_library_bridge.login.side_effect = pyadc.AuthenticationFailed("no")
    result = await submit(hass, await start(hass, SOURCE_USER), CREDS)

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "telus_invalid_auth"}
    assert [str(key) for key in result["data_schema"].schema] == ["username", "password"]
    assert mock_library_bridge.close.await_count == 0

    mock_library_bridge.login.side_effect = None
    result = await submit(hass, result, CREDS)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    # Once for the failed attempt's bridge before it was replaced, once at the end.
    assert mock_library_bridge.close.await_count == 2


async def test_reauth_keeps_everything_else_the_entry_holds(
    hass: HomeAssistant, mock_library_bridge, bridge_sync
) -> None:
    entry = existing_entry(hass)

    result = await start(hass, SOURCE_REAUTH, entry)
    assert result["step_id"] == "reauth_confirm"
    result = await submit(hass, result, {})
    assert result["step_id"] == "user"
    result = await submit(hass, result, CREDS)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data["password"] == "new-password"
    assert entry.data["clip_link_secret"] == "c" * 64
    assert entry.data["provider"] == "telus"
    assert entry.data["2fa_cookie"] == "trusted-device"
    assert entry.unique_id == EMAIL

    kwargs = mock_library_bridge.cls.call_args.kwargs
    assert kwargs["telus"] is True
    # Signed in as the device TELUS already trusts, not as a new one.
    assert kwargs["mfa_token"] == "trusted-device"
    # The camera bridge signs in on its own and needs the new password too.
    bridge_sync.assert_awaited_once()
    mock_library_bridge.close.assert_awaited()


async def test_reauth_as_a_different_account_changes_nothing(
    hass: HomeAssistant, mock_library_bridge, bridge_sync
) -> None:
    entry = existing_entry(hass)
    mock_library_bridge.auth_controller.user_email = "someone-else@example.com"

    result = await submit(hass, await start(hass, SOURCE_REAUTH, entry), {})
    result = await submit(hass, result, {"username": "someone-else@example.com", "password": "theirs"})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert dict(entry.data) == ENTRY_DATA
    assert entry.unique_id == EMAIL
    bridge_sync.assert_not_awaited()


async def test_reconfigure_updates_the_entry_in_place(hass: HomeAssistant, mock_library_bridge, bridge_sync) -> None:
    entry = existing_entry(hass)

    result = await start(hass, SOURCE_RECONFIGURE, entry)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "user"
    result = await submit(hass, result, CREDS)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["password"] == "new-password"
    assert entry.data["clip_link_secret"] == "c" * 64
    bridge_sync.assert_awaited_once()


async def test_an_entry_with_no_provider_is_made_telus_before_anything_is_sent(
    hass: HomeAssistant, mock_library_bridge, bridge_sync
) -> None:
    """The vendored flow would otherwise send TELUS credentials to Alarm.com."""
    data = {key: value for key, value in ENTRY_DATA.items() if key != "provider"}
    entry = existing_entry(hass, data=data)

    result = await submit(hass, await start(hass, SOURCE_REAUTH, entry), {})
    result = await submit(hass, result, CREDS)

    assert result["reason"] == "reauth_successful"
    assert mock_library_bridge.cls.call_count == 1
    assert mock_library_bridge.cls.call_args.kwargs["telus"] is True
    assert entry.data["provider"] == "telus"


async def test_options_offer_one_interval_and_end_in_the_call_settings(hass: HomeAssistant) -> None:
    entry = existing_entry(hass, options={"arm_code": "1234", "call_target": "+15555550100"})
    entry.mock_state(hass, __import__("homeassistant.config_entries").config_entries.ConfigEntryState.LOADED)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"arm_code": "1234", "remove_arm_code": False}
    )
    assert result["step_id"] == "modes"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"arm_home_options": [], "arm_away_options": [], "arm_night_options": []}
    )

    assert result["step_id"] == "polling"
    # The vendored step's other three settings configure features left off.
    assert [str(key) for key in result["data_schema"].schema] == ["full_state_poll_interval"]
    with pytest.raises(Exception):
        # Below the floor: each refresh re-reads every device from a rate-limited edge.
        await hass.config_entries.options.async_configure(result["flow_id"], {"full_state_poll_interval": 1})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"full_state_poll_interval": 10})

    assert result["step_id"] == "call"
    with patch.object(config_flow, "_sync_write_call_settings", return_value=None) as write:
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"call_enabled": False, "call_target": "+15555550100"}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    write.assert_called_once()
    assert entry.options["full_state_poll_interval"] == 10
    assert entry.options["arm_code"] == "1234"
    assert entry.options["call_target"] == "+15555550100"
