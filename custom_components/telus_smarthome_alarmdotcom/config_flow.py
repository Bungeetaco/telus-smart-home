"""Config and options flows: the vendored ones, with what a TELUS install needs.

Signing in, the verification-code steps and the arming options are the
vendored flow (`upstream/config_flow.py`). This module subclasses it, and
never edits it, to:

- always sign in to TELUS. The vendored flow offers a provider choice and
  defaults to Alarm.com; this integration has one provider.
- identify an entry by the account's email, as every existing entry of this
  integration already is, and refuse a reauth that would repoint an entry at a
  different account.
- keep the entry's other data across a reauth. The vendored flow replaces the
  entry's data with the three credential keys, which would drop the clip-link
  signing secret and invalidate every clip link already delivered to a phone.
- push changed credentials to the camera bridge, which signs in on its own.
- release the session each sign-in attempt opens.
- offer a reconfigure step, and the doorbell call settings in the options.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.data_entry_flow import AbortFlow, FlowResultType
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import Undefined
from homeassistant.util import dt as dt_util

# The vendored package must be imported before its config_flow module: its
# __init__ is what makes the embedded library importable.
from . import upstream  # noqa: F401  isort: skip
from .upstream import config_flow as upstream_flow  # isort: skip

from .const import (
    CAMERA_BRIDGE_CONTROL_BASE,
    CAMERA_BRIDGE_CONTROL_URL,
    CAMERA_BRIDGE_SHARE_DIR,
    CONF_2FA_COOKIE,
    CONF_CALL_DID,
    CONF_CALL_ENABLED,
    CONF_CALL_SIP_ACCOUNT,
    CONF_CALL_SIP_PASSWORD,
    CONF_CALL_SIP_SERVER,
    CONF_CALL_TARGET,
    CONF_FULL_STATE_POLL_INTERVAL,
    CONF_OPTIONS_DEFAULT,
    CONF_PROVIDER,
    DOMAIN,
    PROVIDER_TELUS,
)

LOGGER = logging.getLogger(__name__)

# Must equal ENTRY_VERSION / ENTRY_MINOR_VERSION in __init__.py: the schema a
# new entry is written with is the schema the migration brings old ones to.
FLOW_VERSION = 5
FLOW_MINOR_VERSION = 2


def _sync_write_call_settings(payload: dict) -> str | None:
    """Write the camera-bridge call-settings fallback file (call_settings.json).

    The credential writer's twin: atomic tmp+replace, 0o600 before content (it
    carries the SIP password), chowned to the share dir's owner so the bridge's
    non-root user can read it, and best-effort throughout -- the bridge being
    absent must never fail the options flow. Runs in an executor thread."""
    share_dir = Path(CAMERA_BRIDGE_SHARE_DIR)
    try:
        share_dir.mkdir(parents=True, exist_ok=True)
        tmp = share_dir / "call_settings.json.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, json.dumps(payload).encode())
            try:
                st = os.stat(share_dir)
                os.fchown(fd, st.st_uid, st.st_gid)
            except OSError:
                pass
        finally:
            os.close(fd)
        os.replace(tmp, share_dir / "call_settings.json")
    except OSError:
        LOGGER.warning("Could not write camera-bridge call settings file at %s.", share_dir)
    try:
        return (share_dir / "control_secret").read_text().strip()
    except OSError:
        return None


def _sync_write_fallback_and_read_secret(payload: dict) -> str | None:
    """Write the camera-bridge credential fallback file and read its control secret.

    Runs in an executor thread (blocking file I/O); never call directly from the
    event loop. Best-effort: any failure here must not surface as a config flow error,
    since HA's own successful Alarm.com login is what determines reconfigure/reauth
    success, not whether the camera bridge is currently reachable.
    """
    share_dir = Path(CAMERA_BRIDGE_SHARE_DIR)
    try:
        share_dir.mkdir(parents=True, exist_ok=True)
        tmp = share_dir / "credentials.json.tmp"
        # This file holds a plaintext TELUS password -- write it 0o600 like the
        # bridge's own control_secret, not world-readable via the default umask.
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, json.dumps(payload).encode())
            # 0o600 alone isn't enough: this code runs as HA's user (root in
            # the container) but the reader is the bridge's non-root user, so
            # a root-owned file is unreadable there (observed live: the
            # bridge's fallback watcher logging PermissionError every 30s).
            # Match the share dir's owner -- the bridge creates and owns that
            # dir. Best-effort: on a non-root HA install chown may be denied,
            # which just preserves today's behavior.
            try:
                st = os.stat(share_dir)
                os.fchown(fd, st.st_uid, st.st_gid)
            except OSError:
                pass
        finally:
            os.close(fd)
        os.replace(tmp, share_dir / "credentials.json")
    except OSError:
        LOGGER.warning("Could not write camera-bridge credential fallback file at %s.", share_dir)

    try:
        return (share_dir / "control_secret").read_text().strip()
    except OSError:
        return None


class TelusFlowHandler(upstream_flow.ADCFlowHandler, domain=DOMAIN):
    """The vendored config flow, for a TELUS account."""

    # The vendored class registered itself for this domain when its module was
    # imported; this subclass, declared for the same domain afterwards, replaces
    # that registration. Home Assistant instantiates this one.
    VERSION = FLOW_VERSION
    MINOR_VERSION = FLOW_MINOR_VERSION

    @staticmethod
    def async_get_options_flow(config_entry: config_entries.ConfigEntry) -> TelusOptionsFlowHandler:
        """Tell Home Assistant that this integration supports configuration options."""
        return TelusOptionsFlowHandler(config_entry)

    # ------------------------------------------------------------------ #
    # Signing in
    # ------------------------------------------------------------------ #

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None, *, setup_error: str | None = None
    ) -> ConfigFlowResult:
        """Ask for the TELUS credentials and sign in with them."""
        if user_input is not None:
            # Each attempt builds a new library session. Release the previous
            # attempt's before it is replaced, or every retyped password leaves
            # one behind.
            await self._async_close_bridge()
            user_input = {
                **user_input,
                # A pasted trailing newline or space is otherwise a silent
                # "wrong password".
                CONF_USERNAME: str(user_input[CONF_USERNAME]).strip(),
                CONF_PASSWORD: str(user_input[CONF_PASSWORD]).strip(),
                CONF_PROVIDER: PROVIDER_TELUS,
            }

            existing = self._existing_entry
            if existing is not None:
                # The vendored flow takes the provider of an existing entry from
                # its stored data and signs in to Alarm.com itself when the key
                # is absent. The entry migration always writes it; should an
                # entry lack it all the same, it is written before anything is
                # sent, so TELUS credentials never go to another sign-in page.
                if existing.data.get(CONF_PROVIDER) != PROVIDER_TELUS:
                    LOGGER.warning("Existing entry has no provider recorded; recording TELUS before signing in.")
                    self.hass.config_entries.async_update_entry(
                        existing, data={**existing.data, CONF_PROVIDER: PROVIDER_TELUS}
                    )
                # Sign in with the trusted-device token the entry already holds.
                # The vendored flow starts every reauthentication without it,
                # which asks an account with two-step verification for a new
                # code although its device is still trusted.
                if not user_input.get(CONF_2FA_COOKIE) and existing.data.get(CONF_2FA_COOKIE):
                    user_input[CONF_2FA_COOKIE] = existing.data[CONF_2FA_COOKIE]

        result = await super().async_step_user(user_input, setup_error=setup_error)

        if result.get("type") is FlowResultType.FORM and result.get("step_id") == "user":
            result = {**result, "data_schema": _without_provider(result.get("data_schema"))}
        return result

    async def async_set_unique_id(self, unique_id: str | None = None, *, raise_on_progress: bool = True) -> Any:
        """Identify the entry by the account's email instead of the system id.

        The vendored flow passes the Alarm.com system id. Every existing entry of
        this integration is keyed by the account email, and the duplicate and
        wrong-account checks below compare against that.
        """
        email = None
        if self.bridge is not None:
            email = getattr(self.bridge.auth_controller, "user_email", None)
        return await super().async_set_unique_id(email or unique_id, raise_on_progress=raise_on_progress)

    @callback
    def async_update_and_abort(  # type: ignore[override]
        self,
        entry: config_entries.ConfigEntry,
        *,
        data: Any = Undefined,
        data_updates: Any = Undefined,
        unique_id: Any = Undefined,
        **kwargs: Any,
    ) -> ConfigFlowResult:
        """Update the entry after a reauth or reconfigure, without losing data.

        `data=` REPLACES the entry's data wholesale, and the vendored flow passes
        it only the credential keys, so the clip-link secret (and any other key
        this fork stores) would be dropped; setup would then generate a fresh
        secret and every clip link already delivered to a phone would stop
        working for good. `data_updates=` merges instead.

        An entry that already has a unique id (the account email) must be
        reauthenticated as the same account: a mistyped username that happens to
        be a valid different account would otherwise silently repoint the entry,
        and its devices, at someone else's system.
        """
        if entry.unique_id is not None and self.unique_id is not None and entry.unique_id != self.unique_id:
            return self.async_abort(reason="unique_id_mismatch")

        if data is not Undefined:
            data_updates = {**(data_updates if data_updates is not Undefined else {}), **data}
            data = Undefined
        if entry.unique_id is None and self.unique_id is not None and unique_id is Undefined:
            # An entry from before entries had a unique id: stamp it now.
            unique_id = self.unique_id

        return super().async_update_and_abort(
            entry, data=data, data_updates=data_updates, unique_id=unique_id, **kwargs
        )

    async def async_step_final(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Finish the vendored flow, then do what this integration adds."""
        updating = self._existing_entry is not None
        try:
            result = await super().async_step_final(user_input)
        except AbortFlow:
            # The account is already configured: the flow ends here, by exception.
            await self._async_close_bridge()
            raise

        finished = result.get("type") in (FlowResultType.ABORT, FlowResultType.CREATE_ENTRY)
        if (
            updating
            and result.get("type") is FlowResultType.ABORT
            and result.get("reason") in ("reauth_successful", "reconfigure_successful")
        ):
            # Only after TELUS accepted the credentials and the entry was
            # updated: the bridge must never be handed a password that did not
            # work, and a wrong-account abort must not reach it either.
            await self._async_sync_bridge_credentials()
        if finished:
            await self._async_close_bridge()
        return result

    async def _async_close_bridge(self) -> None:
        """Release the session belonging to the library bridge this flow created.

        The bridge that serves the entry is a different one, created by entry
        setup, so releasing this one is always safe. The library detaches a
        session it got from Home Assistant's factory instead of closing it: the
        session sits on the shared connector, and closing that would close it
        for everyone (backlog E108).
        """
        bridge = self.bridge
        if bridge is None:
            return
        with contextlib.suppress(Exception):
            await bridge.close()

    async def _async_sync_bridge_credentials(self) -> None:
        """Push updated credentials to the camera bridge; write a fallback file either way.

        Best-effort only: must never block or fail this config flow. HA's own
        successful Alarm.com login is the sole determinant of reconfigure/reauth
        success, not whether the (separate, independently-deployed) camera bridge
        container happens to be reachable right now.
        """
        payload = {
            "username": self.config[CONF_USERNAME],
            "password": self.config[CONF_PASSWORD],
            "updated_at": time.time(),
        }

        secret = await self.hass.async_add_executor_job(_sync_write_fallback_and_read_secret, payload)

        if secret is None:
            LOGGER.debug(
                "No camera-bridge control secret found on disk yet (bridge may not have started once with the"
                " new mount in place); fallback credentials file was written, skipping live push."
            )
            return

        # Shared session, not async_create_clientsession: a created session lives
        # until HA shuts down, so making a fresh one for every credential push leaked
        # one session (and its connector/sockets) per reconfigure/reauth. Nothing
        # about this request needs an isolated cookie jar -- unlike the sign-in
        # itself, which does and gets its own from the vendored flow.
        session = async_get_clientsession(self.hass)
        try:
            async with asyncio.timeout(5):
                async with session.post(
                    CAMERA_BRIDGE_CONTROL_URL,
                    json={"username": self.config[CONF_USERNAME], "password": self.config[CONF_PASSWORD]},
                    headers={"Authorization": f"Bearer {secret}"},
                ) as resp:
                    if resp.status == 200:
                        LOGGER.info("Camera bridge accepted updated credentials.")
                    else:
                        LOGGER.warning(
                            "Camera bridge rejected credential push (HTTP %s); fallback file was written,"
                            " it will self-heal on the bridge's own poll.",
                            resp.status,
                        )
        except (aiohttp.ClientError, TimeoutError, asyncio.TimeoutError):
            LOGGER.warning(
                "Camera bridge unreachable at %s; fallback file was written, it will pick this up on its"
                " own next poll or restart.",
                CAMERA_BRIDGE_CONTROL_URL,
            )

    # ------------------------------------------------------------------ #
    # Reconfigure
    # ------------------------------------------------------------------ #

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Change the username or password in place, without removing the entry.

        The same sign-in as a new setup, applied to the existing entry: its
        devices, entities and options are untouched, and the result is reported
        as a successful reconfigure.
        """
        self._existing_entry = self._get_reconfigure_entry()
        return await self.async_step_user(user_input)


def _without_provider(schema: Any) -> Any:
    """Drop the provider field from the vendored credentials form."""
    if schema is None or not hasattr(schema, "schema"):
        return schema
    return vol.Schema({key: value for key, value in schema.schema.items() if str(key) != CONF_PROVIDER})


class TelusOptionsFlowHandler(upstream_flow.ADCOptionsFlowHandler):
    """The vendored options flow, ending in this integration's own steps.

    The arm code and the arming-mode steps are the vendored ones. The vendored
    last step offers four settings, three of which configure vendored features
    this integration does not run (its activity poll and its browser-side
    cameras); it is replaced by one that offers the fourth, and the flow then
    continues to the doorbell call settings.
    """

    async def async_step_polling(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """How often every device is re-read as a safety net behind live updates."""
        if user_input is not None:
            self.options[CONF_FULL_STATE_POLL_INTERVAL] = int(user_input[CONF_FULL_STATE_POLL_INTERVAL])
            return await self.async_step_call()

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_FULL_STATE_POLL_INTERVAL,
                    default=self.options.get(
                        CONF_FULL_STATE_POLL_INTERVAL, CONF_OPTIONS_DEFAULT[CONF_FULL_STATE_POLL_INTERVAL]
                    ),
                    # The floor is 5 minutes, not the vendored flow's 1: each
                    # refresh re-reads every device from an edge that
                    # rate-limits the whole account.
                ): selector.selector(
                    {"number": {"min": 5, "max": 60, "step": 1, "mode": "box", "unit_of_measurement": "minutes"}}
                ),
            }
        )
        return self.async_show_form(step_id="polling", data_schema=schema, last_step=False)

    async def async_step_call(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Doorbell call feature: the VoIP.ms sub-account, the target number
        and the enable gate, managed here so the bridge never needs hand-edited
        env for it. On save the settings are written to the bridge's shared dir
        (the restart-surviving fallback) and live-pushed to
        /control/call/settings -- the same two-channel pattern as the TELUS
        credentials, and both halves are best-effort: a bridge that is down
        picks the file up when it returns."""
        errors: dict = {}

        if user_input is not None:
            self.options.update(user_input)
            payload = {
                "enabled": bool(user_input.get(CONF_CALL_ENABLED)),
                "sip_server": (user_input.get(CONF_CALL_SIP_SERVER) or "").strip(),
                "sip_account": (user_input.get(CONF_CALL_SIP_ACCOUNT) or "").strip(),
                "sip_password": (user_input.get(CONF_CALL_SIP_PASSWORD) or "").strip(),
                "did": (user_input.get(CONF_CALL_DID) or "").strip(),
                "call_target": (user_input.get(CONF_CALL_TARGET) or "").strip(),
                "updated_at": dt_util.utcnow().isoformat(),
            }
            # Write the fallback and read the secret in one executor hop, the
            # same shape as the credential push above.
            secret = await self.hass.async_add_executor_job(
                _sync_write_call_settings, payload)
            if secret:
                session = async_get_clientsession(self.hass)
                try:
                    async with asyncio.timeout(5):
                        async with session.post(
                            f"{CAMERA_BRIDGE_CONTROL_BASE}/control/call/settings",
                            json=payload,
                            headers={"Authorization": f"Bearer {secret}"},
                        ) as resp:
                            if resp.status != 200:
                                LOGGER.warning(
                                    "Camera bridge rejected call-settings push "
                                    "(HTTP %s); fallback file will self-heal.",
                                    resp.status)
                except (aiohttp.ClientError, TimeoutError, asyncio.TimeoutError):
                    LOGGER.warning(
                        "Camera bridge unreachable; call settings written to the "
                        "fallback file, applied on its next poll or restart.")
            return self.async_create_entry(title="", data=self.options)

        def _opt(key):
            return self.options.get(key, CONF_OPTIONS_DEFAULT[key])

        schema = vol.Schema(
            {
                vol.Required(CONF_CALL_ENABLED, default=_opt(CONF_CALL_ENABLED)):
                    selector.selector({"boolean": {}}),
                vol.Optional(CONF_CALL_SIP_SERVER, default=_opt(CONF_CALL_SIP_SERVER)):
                    selector.selector({"text": {}}),
                vol.Optional(CONF_CALL_SIP_ACCOUNT, default=_opt(CONF_CALL_SIP_ACCOUNT)):
                    selector.selector({"text": {}}),
                vol.Optional(CONF_CALL_SIP_PASSWORD, default=_opt(CONF_CALL_SIP_PASSWORD)):
                    selector.selector({"text": {"type": "password"}}),
                vol.Optional(CONF_CALL_DID, default=_opt(CONF_CALL_DID)):
                    selector.selector({"text": {}}),
                vol.Optional(CONF_CALL_TARGET, default=_opt(CONF_CALL_TARGET)):
                    selector.selector({"text": {}}),
            }
        )
        return self.async_show_form(
            step_id="call",
            data_schema=schema,
            errors=errors,
            last_step=True,
        )
