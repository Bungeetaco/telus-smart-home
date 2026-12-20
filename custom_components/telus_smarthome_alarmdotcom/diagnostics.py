"""Diagnostics support for TELUS Smart Home.

The Alarm.com half of the dump (connection health, every resource the library
holds, per-device filtering) is the vendored `upstream/diagnostics.py`, which
redacts by key. This module wraps it for two reasons.

The vendored redaction list knows nothing of the keys this fork adds to the
config entry, and some of them are secrets: the clip-link signing secret
(anyone holding it can mint links that open recorded clips) and the SIP
account, password and phone numbers of the doorbell call feature. The whole
result is therefore redacted a second time with the fork's own keys.

And it adds the fork's own state: the auth health the Auth Health sensor
reports.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntry

from .const import (
    CONF_CALL_DID,
    CONF_CALL_SIP_ACCOUNT,
    CONF_CALL_SIP_PASSWORD,
    CONF_CALL_SIP_SERVER,
    CONF_CALL_TARGET,
    CONF_CLIP_LINK_SECRET,
    DATA_HUB,
    DOMAIN,
)

# Keys this fork stores that the vendored redaction does not know. The vendored
# list already covers the credentials, the 2FA cookie and the arm code.
FORK_TO_REDACT = {
    CONF_CLIP_LINK_SECRET,
    CONF_CALL_SIP_SERVER,
    CONF_CALL_SIP_ACCOUNT,
    CONF_CALL_SIP_PASSWORD,
    CONF_CALL_DID,
    CONF_CALL_TARGET,
}


def _import_upstream_diagnostics() -> Any:
    """Import the vendored diagnostics module. Blocking: run in an executor."""
    from .upstream import diagnostics as upstream_diagnostics

    return upstream_diagnostics


def _fork_state(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    hub = ((hass.data.get(DOMAIN) or {}).get(entry.entry_id) or {}).get(DATA_HUB)
    if hub is None:
        return {"status": "not_loaded"}
    return {
        "auth_health": hub.auth_health,
        "auth_health_detail": hub.auth_health_detail,
        "last_auth_success": hub.last_auth_success.isoformat() if hub.last_auth_success else None,
    }


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    upstream_diagnostics = await hass.async_add_import_executor_job(_import_upstream_diagnostics)

    dump = await upstream_diagnostics.async_get_config_entry_diagnostics(hass, entry)
    dump["telus"] = _fork_state(hass, entry)
    return async_redact_data(dump, FORK_TO_REDACT)


async def async_get_device_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry, device: DeviceEntry
) -> dict[str, Any]:
    """Return diagnostics for one device's page."""
    upstream_diagnostics = await hass.async_add_import_executor_job(_import_upstream_diagnostics)

    dump = await upstream_diagnostics.async_get_device_diagnostics(hass, entry, device)
    dump["telus"] = _fork_state(hass, entry)
    return async_redact_data(dump, FORK_TO_REDACT)
