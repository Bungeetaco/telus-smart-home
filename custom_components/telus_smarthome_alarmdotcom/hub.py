"""The hub: the vendored parent's AlarmHub, with what a TELUS install needs on top.

Everything that talks to Alarm.com is the vendored code in `upstream/`. This
module adds three things the vendored hub does not have, by subclassing it and
never by editing it:

1. It will not remove a device this fork registered. The vendored hub removes
   the device carrying a resource's id when the library reports that resource
   deleted. The bridge-served cameras and the paired Bluetooth arming phones
   are registered under ids from the same `<unit>-<n>` namespace, and the
   library lists both (as cameras and as mobile-phone sensors), so a camera
   that Alarm.com stops listing would take the fork's camera, its settings and
   its stream sensors with it. Those devices belong to the camera bridge's
   view of the account, not to the library's.
2. It keeps the three-state auth health the Auth Health sensor reports.
3. It can shut down without unloading platforms, for a setup that failed
   before any platform was forwarded.

It also makes the platform list the vendored hub unloads the fork's own list,
which is a superset of the vendored one.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util

# Importing the vendored package first is what makes the library importable:
# its __init__ puts its own directory on sys.path.
from . import upstream  # noqa: F401  isort: skip
from .upstream import const as upstream_const  # isort: skip
from .upstream.hub import AlarmHub  # isort: skip

import _telus_pyalarmdotcomajax as pyadc  # isort: skip

from .const import (
    ARMING_DEVICE_MODEL,
    BRIDGE_CAMERA_MANUFACTURER,
    DATA_ARMING_DEVICES_COORDINATOR,
    DATA_CAMERA_COORDINATOR,
    DOMAIN,
    PLATFORMS,
)

LOGGER = logging.getLogger(__name__)

AUTH_HEALTH_OK = "ok"
AUTH_HEALTH_REAUTH_REQUIRED = "reauth_required"
AUTH_HEALTH_TELUS_ERROR = "telus_error"

# The vendored hub unloads, and the vendored entry setup forwards, the list in
# its own const module. Both read the same list object, so replacing its
# contents in place makes them use this integration's platforms (which add
# number, select and switch) without editing vendored code. Checked rather
# than assumed: a vendored release that made it a tuple must fail here, at
# import, and not later as a platform that is never unloaded.
if not isinstance(upstream_const.PLATFORMS, list):
    raise TypeError("upstream.const.PLATFORMS is no longer a list; hub.py replaces its contents in place.")
upstream_const.PLATFORMS[:] = PLATFORMS


class TelusHub(AlarmHub):
    """The vendored hub, fenced for an install that also runs the camera bridge."""

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry) -> None:
        """Build the vendored hub and start recording refresh outcomes."""
        super().__init__(hass, config_entry)

        self.auth_health: str = AUTH_HEALTH_OK
        self.auth_health_detail: str | None = None
        self.last_auth_success: datetime | None = None
        self._health_listeners: list[Callable[[], None]] = []

        # The vendored periodic refresh swallows its own failures after logging
        # them, so the outcome is read where it happens: around the library call
        # the refresh makes.
        self._library_refresh = self.api.refresh_all_resources
        self.api.refresh_all_resources = self._recorded_refresh  # type: ignore[method-assign]

    # ------------------------------------------------------------------ #
    # Auth health
    # ------------------------------------------------------------------ #

    async def initialize(self) -> bool:
        """Sign in and load devices; a success is the first healthy reading."""
        result = await super().initialize()
        self._set_health(AUTH_HEALTH_OK, None, success=True)
        return result

    async def _recorded_refresh(self, *args: Any, **kwargs: Any) -> Any:
        """Run the library's full refresh and record how it ended."""
        try:
            result = await self._library_refresh(*args, **kwargs)
        except pyadc.NotAuthorized:
            # An endpoint this login may not use. The session itself is fine,
            # and the vendored hub treats it the same way.
            raise
        except pyadc.AuthenticationException as err:
            self._set_health(
                AUTH_HEALTH_REAUTH_REQUIRED,
                f"TELUS rejected the session while refreshing devices ({type(err).__name__}).",
            )
            raise
        except Exception as err:
            self._set_health(AUTH_HEALTH_TELUS_ERROR, f"Device refresh failed ({type(err).__name__}).")
            raise
        self._set_health(AUTH_HEALTH_OK, None, success=True)
        return result

    @callback
    def _update_availability(self) -> None:
        """Let a dead event connection show as an error, and its return clear it."""
        super()._update_availability()
        if self._ws_dead and self.auth_health == AUTH_HEALTH_OK:
            self._set_health(AUTH_HEALTH_TELUS_ERROR, "The live update connection is down; reconnecting.")
        elif not self._ws_dead and not self._refresh_auth_failed and self.auth_health == AUTH_HEALTH_TELUS_ERROR:
            self._set_health(AUTH_HEALTH_OK, None)

    @callback
    def _set_health(self, state: str, detail: str | None, *, success: bool = False) -> None:
        self.auth_health = state
        self.auth_health_detail = detail
        if success:
            self.last_auth_success = dt_util.utcnow()
        for listener in list(self._health_listeners):
            listener()

    @callback
    def async_add_health_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        """Call ``listener`` whenever the auth health or its last success changes."""
        self._health_listeners.append(listener)

        @callback
        def _remove() -> None:
            with contextlib.suppress(ValueError):
                self._health_listeners.remove(listener)

        return _remove

    # ------------------------------------------------------------------ #
    # Devices the camera bridge owns
    # ------------------------------------------------------------------ #

    @callback
    def is_bridge_owned_device(self, resource_id: str) -> bool:
        """Whether the device registered under this id is one of the fork's own.

        Two independent signs, either of which is enough: the bridge currently
        reports the id (as a camera or a paired phone), or the registered
        device carries the stamp the fork's own registration puts on it. The
        stamp is what still answers when the bridge is down and its lists are
        empty, which is exactly when a wrong removal could not be undone by the
        next bridge poll.
        """
        entry_data = (self.hass.data.get(DOMAIN) or {}).get(self.config_entry.entry_id) or {}
        for key in (DATA_CAMERA_COORDINATOR, DATA_ARMING_DEVICES_COORDINATOR):
            if resource_id in (getattr(entry_data.get(key), "data", None) or {}):
                return True

        device = dr.async_get(self.hass).async_get_device_by_identifier(
            (DOMAIN, resource_id), self.config_entry.entry_id
        )
        return device is not None and (
            device.manufacturer == BRIDGE_CAMERA_MANUFACTURER or device.model == ARMING_DEVICE_MODEL
        )

    @callback
    def _remove_deleted_device(self, message: pyadc.EventBrokerMessage) -> None:
        """Remove a device Alarm.com no longer lists, unless the fork registered it."""
        if isinstance(message, pyadc.ResourceEventMessage) and self.is_bridge_owned_device(message.id):
            LOGGER.debug(
                "Alarm.com no longer lists %s, but its device belongs to the camera bridge; leaving it.",
                message.id,
            )
            return
        super()._remove_deleted_device(message)

    # ------------------------------------------------------------------ #
    # Shutdown
    # ------------------------------------------------------------------ #

    async def async_shutdown(self) -> None:
        """Stop everything the hub started, without touching platforms.

        What the vendored close() does before it unloads platforms. Setup needs
        the two apart: when it fails after initialize() but before the platforms
        were forwarded there is nothing to unload, and the session, the
        websocket, the refresh timer and the update listener must still go.
        """
        if self._reconnect_task and not self._reconnect_task.done():
            self._reconnect_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reconnect_task

        while self.close_jobs:
            self.close_jobs.pop()()

        await self.api.close()
