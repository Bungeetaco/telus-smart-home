# TELUS Smart Home (custom_components/telus_smarthome_alarmdotcom)

**Two kinds of code live in this directory, and they are maintained
differently.** Everything under `upstream/` is the parent integration
(`pyalarmdotcom/alarmdotcom`) and its embedded library, copied in unmodified by
`tools/sync_upstream.py`: never edit it by hand, a CI job fails if a file in it
differs from the sync's output, and a change it needs goes in as a patch file
under `tools/upstream_patches/`. Everything else is this project's own code and
is edited here directly. It's installable via HACS as a custom repository (see
the top-level README's "Installing" section), which installs and updates
against *this* repo's own git tags.

## What this is

The community `alarmdotcom` Home Assistant integration, vendored and wrapped
to work with **TELUS Smart Home**, a white-labeled Alarm.com system that uses
its own SSO handoff instead of Alarm.com's normal login flow, plus this
project's camera-bridge features. The domain is
`telus_smarthome_alarmdotcom`.

- `upstream/`: the vendored parent integration: its hub, entity base,
  platforms, config flow and its Alarm.com library, here named
  `_telus_pyalarmdotcomajax` so that it cannot collide with the parent
  integration installed beside this one. `upstream/VENDORED.md` names the
  release it was taken from and the patches applied to it. The library signs
  in to TELUS itself when the config entry carries `provider: telus`.
- `hub.py`: `TelusHub`, a subclass of the vendored hub. It keeps the auth
  health the diagnostic sensor reports (`auth_health` /
  `auth_health_detail` / `last_auth_success`, from how each full device
  refresh ended and whether the live update connection is up), refuses to
  remove a device the camera bridge registered when Alarm.com stops listing
  its id, and can release everything it holds without unloading platforms.
- `__init__.py`: this integration's own entry setup, unload, migration and
  device-removal hook. It does not call the vendored entry setup, and so
  leaves off the vendored features this install must not run: the
  activity-feed poll, the browser-side cameras and their dashboard card, and
  the vendored bypass, auto-off and temporary-access services.
- `upstream_platform.py`: runs a vendored platform for this entry with its
  orphan cleanup replaced by one that removes nothing (the vendored cleanup
  deletes every entity of the entry that the library does not report, which
  here includes all the bridge's), and drops the entities of the features
  left off.
- `config_flow.py`: a subclass of the vendored flow: login (`user`), 2FA
  (`otp_select_method` / `otp_app_submit` / `otp_submit`), reauth
  (`reauth` / `reauth_confirm`), and **reconfigure** (`reconfigure`). It
  always signs in to TELUS, keys the entry by the account email, merges
  instead of replacing the entry's data on reauth, and refuses credentials
  that belong to a different account. The reconfigure flow (Settings →
  Devices & Services → this integration's card → ⋮ → *Reconfigure*) lets you
  update the TELUS username/password in place; it does **not** delete/recreate
  the config entry, so all existing entities/devices/automations referencing
  them are preserved (removing and re-adding the integration would regenerate
  every entity ID). The options flow adds the doorbell call settings.
- `sensor.py`: the vendored sensors (per-device battery level and status,
  battery summaries, water-meter readings), then this project's: the "Auth
  Health" diagnostic sensor (`ok` / `reauth_required` / `telus_error`), so
  auth problems are visible as a normal HA entity/history graph instead of
  only in logs or via the reauth notification; the Recent Events
  activity-feed sensor, the talkdown status/failure sensors, the
  bridge-served per-camera diagnostic (signal / battery / status) and
  solar-panel sensors, and the per-camera stream-health sensors (stream
  state / dropped frames / audio state, off the bridge's `/control/status`);
  see `docs/ha-integration.md` for the full entity list.
- `alarm_control_panel.py`, `lock.py`, `cover.py`, `light.py`, `climate.py`
  and `valve.py` only run the vendored platform of the same name.
  `binary_sensor.py`, `button.py` and `event.py` run the vendored platform and
  then add this project's own entities: the camera-bridge connectivity
  sensor (on the stream-health coordinator it shares with `sensor.py`), the
  camera siren buttons, and the camera, activity and doorbell events.
- `switch.py`, `select.py` and `number.py` have no vendored half. They carry
  the bridge-backed camera/panel settings entities (privacy mode, chime,
  status LED, app-notification toggles, speaker volume, chime type,
  notification format, live resolution, Bluetooth disarming), built on
  `CameraSettingsEntity` and dedicated coordinators.
- `camera.py` and `event.py` serve bridge-backed live video, snapshots and
  clip events; `bridge_client.py` and the coordinator modules
  (`camera_settings_coordinator.py`, `arming_devices_coordinator.py`) are the
  shared plumbing to the bridge's loopback control API; `speak_service.py`,
  `bypass_service.py`, `unpair_service.py` and `clip_view.py` provide this
  project's services and the signed clip-link HTTP view. `diagnostics.py`
  wraps the vendored diagnostics dump and redacts this project's own secrets
  from it; `device_trigger.py` re-exports the vendored scene triggers.
  Details in `docs/ha-integration.md`.

## Credential sync with the camera bridge

There is a **separate**, independently-deployed Docker service (the
`camera-bridge/` directory in this same repo -- see its own README) that
streams camera video into Home Assistant via its own Janus/WebRTC bridge. It
holds its own copy of the TELUS username/password (from its own
`secrets.env` file), so a password change made here must reach it too or
camera streaming silently breaks.

That is why both the `reauth` and `reconfigure` flows
(`async_step_final` → `_async_sync_bridge_credentials` in `config_flow.py`)
push updated credentials to the bridge's local control endpoint
(`http://127.0.0.1:8199/control/credentials`, both containers run with
`--network host` so this is real loopback), authenticated with a shared
secret read from `/share/telus_cam_bridge/control_secret`. This push is
**best-effort and non-blocking**: a fallback credentials file is always
written to `/share/telus_cam_bridge/credentials.json` first (via
`hass.async_add_executor_job`, since this is blocking file I/O), which the
bridge also watches/loads on its own, so a credential update is never lost
even if the bridge container happens to be down or is on an older build that
predates the control endpoint.

See `const.py` (`CAMERA_BRIDGE_SHARE_DIR`, `CAMERA_BRIDGE_CONTROL_URL`) and
the bridge's own README for the other half of this contract.

## Known limitations / deferred work

- Whether a failed sign-in is a wrong password, a verification-code
  challenge or a server error is decided from the HTTP status of each sign-in
  step and the exception type it maps to (`telus_invalid_auth` /
  `cannot_connect` in the config flow), not by inspecting TELUS's response
  bodies; doing that safely would require deliberately triggering those
  responses against a live account, which risks rate-limiting/lockout.
