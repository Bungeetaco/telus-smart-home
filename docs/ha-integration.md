# Home Assistant Integration Reference

The `telus_smarthome_alarmdotcom` custom integration is a Home Assistant **hub** integration
that brings a TELUS Smart Home (white-labeled Alarm.com) account into Home
Assistant. Its Alarm.com core is the community `alarmdotcom` integration,
vendored unmodified; this project's own code wraps that core for a TELUS
account and adds a set of camera/video features served by a separate
[camera bridge](camera-bridge.md).

All device support (alarm panels, locks, sensors, thermostats, lights, valves,
etc.) comes from the vendored code under `upstream/`: the parent integration's
hub, entity base and platforms, and the Alarm.com library embedded in it. This
project's code layers on top of it:

- its **own entry setup**, which runs the vendored hub and platforms and
  leaves off the vendored features that would conflict with the camera bridge,
- **fences** that stop vendored housekeeping from deleting the entities and
  devices the bridge owns, and
- a family of **camera / video-clip / activity-feed** entities that are *not*
  part of the library's device model and instead talk to the local camera
  bridge over loopback HTTP.

This document is the reference for the integration package itself
(`custom_components/telus_smarthome_alarmdotcom/`). For the standalone container it depends
on, see [camera-bridge.md](camera-bridge.md); for the two-way-audio "talkdown"
service, see [talkdown-DEPLOY.md](talkdown-DEPLOY.md) and
[talkdown-fullduplex-protocol.md](talkdown-fullduplex-protocol.md).

---

## Manifest and dependencies

From `manifest.json`:

| Field | Value |
| --- | --- |
| `domain` | `telus_smarthome_alarmdotcom` |
| `integration_type` | `hub` |
| `iot_class` | `cloud_push` |
| `config_flow` | `true` |
| `dependencies` | `http` (the signed clip-link view registers on Home Assistant's HTTP server) |
| `requirements` | `beautifulsoup4`, `click`, `mashumaro`, `phonenumbers`, `pyhumps`, `typer` |

The requirements are what the vendored library imports. The library itself is
not one of them: it ships inside the integration. `click` is declared here
although the vendored manifest does not list it, because the library imports
it. `click` and `typer` serve only the library's command-line tool, which Home
Assistant never runs, but the library imports both when it is imported.

The config-entry schema is at **version 5.2** (see [Config-entry
migrations](#config-entry-migrations)). The minimum Home Assistant version is
2026.12.0 (`hacs.json`). State arrives by push (see [The update
model](#the-update-model)); a periodic full refresh is the safety net.

---

## Architecture at a glance

```
┌──────────────────────────── Home Assistant ────────────────────────────┐
│                                                                         │
│  config entry ──► TelusHub (hub.py) ──► vendored Alarm.com library       │
│                     │  subclass of the        │                          │
│                     │  vendored AlarmHub      ▼                          │
│                     │              push websocket + periodic refresh     │
│                     ▼                                                    │
│      ┌──────────────── entity platforms ─────────────────────────────┐  │
│      │ vendored (upstream/): alarm_control_panel, binary_sensor,      │  │
│      │ lock, cover, light, climate, valve, button, sensor, event      │  │
│      │ this project's own: camera, number, select, switch, and the    │  │
│      │ bridge entities added to binary_sensor/button/sensor/event     │  │
│      └────────────────────────────────────────────────────────────────┘ │
│                        │  (loopback HTTP, Bearer secret)                 │
└────────────────────────┼────────────────────────────────────────────────┘
                         ▼
              Camera bridge container  (127.0.0.1:8199/control/*)
```

The hub and the library's resources drive the "real" Alarm.com devices; their
entities subscribe to the library's events and are not polled. A second,
parallel data path (several small `DataUpdateCoordinator`s hitting the camera
bridge's local control server) drives cameras, video-clip events, the activity
feed, and video-automation switches.

---

## Vendored code and its fences

### What is vendored

`upstream/` is a copy of the Home Assistant integration
`pyalarmdotcom/alarmdotcom`, including the Alarm.com library that project
embeds. `upstream/VENDORED.md` names the release and commit it was taken from
(`v2026.12.16` at the time of writing), the patches applied, and the licenses
the directory keeps; `upstream/.vendored.json` records a hash of every file.

The directory is **generated, never edited**. `tools/sync_upstream.py --source
<parent checkout>` produces it: it copies the parent's integration directory
(without its brand images and its dashboard card), applies the patch files in
`tools/upstream_patches/`, sets `DOMAIN` to this integration's, and renames the
embedded library from `_pyalarmdotcomajax` to `_telus_pyalarmdotcomajax`. The
rename is what lets the parent integration be installed beside this one: the
library is imported by a top-level name from a directory the vendored package
puts on `sys.path`, and two copies under one name would be whichever loaded
first.

Three patches are applied, each giving behaviour this integration depends on
and the parent does not have:

| Patch | What it changes |
| --- | --- |
| `01-telus-signin-classification.patch` | In the TELUS sign-in, a refusal of the session check, or a sign-in that does not land on the dashboard, raises `UnexpectedResponse` and not `AuthenticationFailed`. Only the password step is a verdict on the credentials (see [TELUS SSO authentication](#telus-sso-authentication)). |
| `02-websocket-reconnect-floor.patch` | The wait before a websocket reconnect never goes below 2 s, and a connection that is closed within 30 s of opening backs off on its own count, from 30 s doubling to five minutes. Unpatched, each successful handshake resets the wait to almost nothing, so a server that accepts and hangs up at once is retried every few seconds. |
| `03-websocket-replace-before-close.patch` | The planned replacement of the websocket opens the new connection while the old one is still being read, and closes the old one only once the new one is up. A handshake that has not completed in 3 s is given up and tried again with the same token, up to five times. Unpatched, the old connection is closed first; on the TELUS endpoint about four handshakes in ten hang, and each hang was time with no live updates. A replacement that succeeds this way asks for no full refresh, since nothing was missed. If none of the handshakes completes, the reader closes and reconnects as the parent does. |

`tools/sync_upstream.py --check` verifies the tree against its record: every
file's hash, no file added or missing, the patch set unchanged, and that
`manifest.json` declares every requirement the vendored manifest does. CI runs
it (see [development.md](development.md)).

### What wraps it

| Module | Role |
| --- | --- |
| `hub.py` | `TelusHub`, a subclass of the vendored `AlarmHub`. Keeps the auth health the Auth Health sensor reports; refuses to remove a device the bridge owns; adds `async_shutdown()`; makes the vendored platform list this integration's. |
| `__init__.py` | Entry setup, unload, migration and the device-removal hook. This integration's own; the vendored entry setup is never called. |
| `upstream_platform.py` | Runs one vendored platform for the entry, fenced. |
| `alarm_control_panel.py`, `lock.py`, `cover.py`, `light.py`, `climate.py`, `valve.py` | Delegate to the vendored platform of the same name and add nothing. |
| `binary_sensor.py`, `button.py`, `sensor.py`, `event.py` | Run the vendored platform, then add this project's bridge-served entities. |
| `camera.py`, `number.py`, `select.py`, `switch.py` | This project's alone; no vendored half runs. |
| `config_flow.py` | Subclasses the vendored config and options flows (see [Config flow](#config-flow)). |
| `diagnostics.py` | Wraps the vendored diagnostics (see [Diagnostics](#diagnostics)). |
| `device_trigger.py` | Re-exports the vendored device triggers, which Home Assistant looks for under the integration's own package. |

### The fences

Each fence exists because the vendored code is written for an install that is
nothing but the vendored integration, and each **fails loudly** when the
vendored code moves what it depends on, instead of quietly ceasing to protect.

- **Orphan cleanup is disabled.** Every vendored device platform ends its setup
  by deleting each registry entity of the config entry, in its domain, whose
  unique id the library does not report. Here the same entry also owns the
  camera bridge's entities, which the library has never heard of; run as it
  is, the cleanup deletes them on every start. `upstream_platform.prepare()`
  replaces the cleanup function in the vendored platform module with one that
  removes nothing. If a vendored platform listed in `PLATFORMS_WITH_CLEANUP` no
  longer has the function, `prepare()` raises `RuntimeError` and the platform
  does not set up. A retired Alarm.com device's entities are therefore not
  removed automatically at setup; a device Alarm.com stops listing while the
  entry is loaded is still removed by the hub (next item), and anything left
  can be deleted from its device page (see [Deleting a device from its
  page](#deleting-a-device-from-its-page)).
- **Deleted-device removal skips bridge-owned devices.** The vendored hub
  removes a registered device, with its entities, when Alarm.com stops listing
  its id. The bridge's cameras and the paired phones are registered under ids
  in the same `<unit>-<n>` namespace. `TelusHub.is_bridge_owned_device()`
  answers yes on either of two signs: the bridge currently reports the id (as a
  camera or a paired phone), or the registered device carries the stamp this
  project's registration puts on it (manufacturer `TELUS Smart Home` for a
  bridge camera, model `Bluetooth arming device` for a phone). The stamp is
  what still answers when the bridge is down and its lists are empty.
- **Entities of features left off are not added.** The vendored sensor platform
  creates a recent-activity sensor and an active-auto-off-timers sensor that
  report on vendored features this integration never starts.
  `async_setup_upstream_platform()` drops entities of those classes
  (`SKIPPED_ENTITY_CLASSES`); if a class of that name is gone from the vendored
  module, `prepare()` raises.
- **The platform list is replaced in place.** The vendored hub unloads the
  platforms named in the vendored `const.PLATFORMS`. `hub.py` overwrites that
  list's contents with this integration's `PLATFORMS` at import, and raises
  `TypeError` if it is no longer a list.

### Vendored features left off

The vendored entry setup starts these; this integration's does not, and the
code for them sits unused in `upstream/`:

| Feature | Why it is off |
| --- | --- |
| Activity-feed poll (every 15 s against the website) | This integration reads the same feed through the camera bridge, which holds off when TELUS rate-limits. The tracker object is still built, because vendored platforms take it as an argument, but never started; an unstarted tracker makes no request. |
| Browser-side cameras and their dashboard card | They open a second live-video consumer on the cameras the bridge already streams. `runtime_data.camera_session` is `None`, so the vendored event platform creates no doorbell event either; the doorbell-press entity is this project's. |
| `bypass_sensor` / `unbypass_sensor` services | A second bypass path beside `bypass_sensors`, without its checks. |
| Auto-off and temporary-access services | Not adopted; nothing here depends on them. The auto-off manager is loaded because vendored platforms read it. |

---

## Setup and teardown lifecycle

### `async_setup_entry` sequence

`async_setup_entry` (in `__init__.py`) runs the following, in order. The
vendored package is imported inside the function, not at module level, so this
project's own modules stay importable without it. The import is one executor
job that also imports and fences every vendored platform module
(`upstream_platform.preload`): a platform's setup runs in the event loop, and
an import left for it to do there stalls the loop and is reported by Home
Assistant as a blocking call.

1. **Clip-link secret.** If the entry has no `clip_link_secret`, generate a
   32-byte hex secret and persist it into `config_entry.data`. This secret signs
   the clip-redirect links served by `clip_view.py`. It is generated once and
   **never rotated**: the signatures live inside already-delivered phone
   notifications, so a new secret would break every older clip link. It is
   written before the hub is initialised, because the hub registers an update
   listener that reloads the entry on *any* entry update.
2. **Clip-redirect view.** Register `TelusClipRedirectView` on HA's HTTP server,
   guarded by a per-HA-run sentinel (`clip_view_registered`). Views cannot be
   unregistered and aiohttp raises on duplicate routes, so this happens once per
   HA run, not once per entry setup.
3. **Auto-off store.** Load the vendored auto-off manager's stored state, before
   signing in, so that nothing between a successful sign-in and the platform
   forward can fail on local storage.
4. **Hub.** Construct `TelusHub` and `await hub.initialize()`: sign in, load
   every device, start the websocket, start the periodic refresh, register the
   update listener. The vendored hub maps the library's errors itself (bad
   credentials or a required verification code → `ConfigEntryAuthFailed`, which
   starts a reauth; anything else → `ConfigEntryNotReady`, which HA retries with
   backoff). Setup repeats the mapping for a raw library exception, so a sign-in
   failure can never surface as a generic setup error, which Home Assistant
   neither retries nor offers reauth for.

   Everything from here to the platform forward runs in a block that, on any
   failure, removes the entry's `hass.data` and calls `hub.async_shutdown()`:
   the session, the websocket, the refresh timer and the update listener are
   released, or each failed setup would leave a live set behind.
5. **Runtime data.** Set `config_entry.runtime_data` to the vendored
   `AlarmEntryData` the vendored platforms read: the hub, the auto-off manager,
   `camera_session=None`, and the unstarted activity tracker.
6. **Camera coordinator.** Construct the shared `CameraBridgeCoordinator` and
   `async_refresh()` it. It is created here (not in `camera.py`) so both
   `camera.py` and `event.py` share one instance regardless of platform setup
   order. `async_refresh()` is used deliberately instead of
   `async_config_entry_first_refresh()`: the latter would fail the *entire*
   config entry (alarm panel, locks, everything) just because the
   independently-deployed bridge is briefly unreachable at startup. Here a bridge
   failure simply leaves the coordinator data empty; camera/event entities appear
   on a later poll.
7. **Activity coordinator.** Construct the shared `ActivityHistoryCoordinator`
   and `async_refresh()` it, same reasoning: shared so `sensor.py`'s activity
   feed reads the same data `event.py` polls.
8. **Store in `hass.data`.** Under `hass.data[DOMAIN][entry_id]` with keys
   `DATA_HUB`, `DATA_CAMERA_COORDINATOR`, `DATA_ACTIVITY_COORDINATOR`.
9. **Anchor devices, then platforms.** Register every partition's device and
   the "TELUS Smart Home Integration" service device (see [Device pruning and
   virtual devices](#device-pruning-and-virtual-devices)), then
   `async_forward_entry_setups(config_entry, PLATFORMS)` sets up all 14 entity
   platforms.
10. **Speak services.** Register the `telus_smarthome_alarmdotcom.speak` talkdown service
    (and its companion `telus_smarthome_alarmdotcom.stop_speaking`, which ends whatever is
    currently playing; stopping when nothing is playing is a no-op, so it is
    safe to call unconditionally from an automation)
    (see [talkdown-DEPLOY.md](talkdown-DEPLOY.md)), guarded so reloads are a
    no-op.

    Besides the target/source fields (`entity_id`, `message` /
    `media_content_id`, `engine`, `language`), `speak` takes two **optional**
    audio-shaping fields forwarded verbatim to the bridge's talk route:
    `conditioning` (boolean; `false` disables the bridge's default ffmpeg
    conditioning chain for that one clip) and `audio_filter` (an explicit
    ffmpeg `-af` chain that overrides both; `""` disables conditioning).
    A field the caller did not set is **absent from the POST body**, never
    defaulted: the bridge's own defaults are the contract (see
    [control-api.md](control-api.md#post-controlcamerascamera_idtalk)).
    The talk route's `codec` field is deliberately **not** exposed: only
    mu-law works on the reference doorbell, and a one-option selector would
    only invite a broken value. The passthrough is pinned by
    `tests/test_speak_service.py`; it has not been fired against a live
    doorbell.
11. **Bypass service.** Register `telus_smarthome_alarmdotcom.bypass_sensors`, which bypasses
    or un-bypasses named sensors on the alarm partition. **A bypassed zone does
    not trigger the alarm until it is put back**, which is why this is a service
    rather than a switch on every sensor row: a stray tap should not be able to
    stop a zone protecting the house. It is deliberately separate from the
    `force_bypass` arming option and does not touch the arm path: `force_bypass`
    is automatic at arm time, this is manual, and only one of them being
    automatic is what keeps them from disagreeing.

    Two live-verified details it accounts for: the partition itself is re-read
    before every write and refuses when it says no (notably when armed, on a
    panel reporting `canBypassSensorWhenArmed` false), and the change takes about
    **ten seconds** to reach the sensor, so the post-write re-read (one coalesced device-state fetch, asked of the
    library) is delayed past that window rather than firing immediately and
    reading the old state.

12. **Unpair service.** Register `telus_smarthome_alarmdotcom.unpair_arming_device`, which
    removes one phone from the panel's Bluetooth disarming so it can no longer
    disarm on approach. **It cannot be undone from Home Assistant**: re-pairing
    needs physical access to both the phone and the panel, which is the whole
    reason it is a service and not a button: a button sits on a dashboard beside
    controls that are all trivially reversible and gets pressed by accident, a
    service call has to be written deliberately.

    It takes exactly one entity, the "Disarm alarm on arrival" switch belonging
    to the phone to remove, never a list, because a list invites "unpair these
    three" written once and re-run later against a household that has changed.
    The entity is resolved through the entity registry and anything uncertain is
    refused: an unknown entity, one belonging to another integration, or one that
    is not an arming-device switch. The vendor's own unpair-all is not exposed at
    any level.

13. **Debug event listener.** Register a listener for the vendored
    `DEBUG_REQ_EVENT`, fired by a device's Debug button. A resource's JSON can
    carry account details, so the listener logs only that the resource is
    present, at warning level. Wrapped in `async_on_unload`.

### Hub initialization

`TelusHub.initialize()` runs the vendored `AlarmHub.initialize()` and records a
success as the first healthy auth reading. The vendored hub builds the library's
bridge object with a **session of its own from Home Assistant's factory** (the
sign-in needs an isolated cookie jar), the stored trusted-device token, and
`telus=True` when the entry's data carries `provider: telus`. Signing in and the
first full device load share one bound of 300 s.

### Device pruning and virtual devices

Nothing sweeps the device registry at setup. Two things remove a device:

- **The hub, when Alarm.com stops listing it.** The library publishes a
  deleted-resource event only after several refreshes in a row without the
  device. The hub then removes the registry device, and its entities with it,
  unless the device is a service device or is bridge-owned (see [The
  fences](#the-fences)).
- **The owner, from the device page** (next section).

There are no virtual devices: every registered device is a library resource, a
bridge camera, a paired phone, or one of this project's two own devices (the
Activity device and the service device).

Setup registers, before it forwards the platforms, every **partition's
device** (identifier and name only; the vendored platform fills in the rest)
and the **"TELUS Smart Home Integration" service device**. Other devices link
to a parent by registry id (`via_device_id`: Alarm.com devices through the
vendored entity base, paired phones to the service device), the id is looked up
when the entity is built, and the platforms are set up concurrently -- so the
anchors have to exist first or the first platform's devices would come up
unlinked. Each platform's own `DeviceInfo` for the same identifier lands on the
same device and merges its details.

### Deleting a device from its page

A bridge-served camera the bridge stops listing (a doorbell moved to another
platform, say) stays in the registry with every entity unavailable, and so
does a retired Alarm.com device whose removal the hub did not see. Home
Assistant only shows the device page's Delete button when the integration
implements `async_remove_config_entry_device`; `__init__.py` does, and
answers yes only when **nothing in the loaded entry still reports the
device**: not the library (any resource it holds, the system itself), not the
bridge camera coordinator, not the paired-phone coordinator, and never this
project's own service and activity devices. Any device still reported
answers no, because its platform would recreate it on the next update. A device
with no identifier of this domain is not ours to keep, and an entry that is
not loaded protects nothing (the button is never offered in that state; the
hook still must not raise).

What a wrongly removed device costs, for the record: its platform re-registers
it on the next update and Home Assistant restores the device's registry id, area,
labels, user-given name, creation time and disabled state from the
deleted-device record, and restores each entity on it (entity id, registry
id, area, name, icon, labels, enabled/hidden state, options) from the entity
registry's deleted-entity record. Nothing user-set is lost. What happens is a
registry save, a remove-then-create of the device and of every
entity on it (their states leave and re-enter the state machine, with the
registry events that implies), and one misleading "no longer lists" INFO line.

The registry's deleted-device records are left alone: they are an internal
container of the registry with no public API, and Home Assistant restores a
deleted device's id, area, labels and name itself when a device with the same
identifiers is registered again (a sensor removed from Alarm.com and re-added
gets its customisations back), then expires records orphaned by a removed
config entry on its own schedule.

### `async_unload_entry`

1. Pop the entry's data from `hass.data` and unload the auto-off manager.
2. `await hub.close()`, the vendored close: cancel a reconnect in progress,
   stop the refresh timer and the update listener, close the library session,
   then `async_unload_platforms` for the platform list `hub.py` made this
   integration's. The library **releases** a session it got from Home
   Assistant's factory and never closes it: Home Assistant builds every session
   on one process-wide connector and warns when an integration closes one,
   because that would close the connector for every integration (backlog E108).
3. If no config entries remain (excluding the `clip_view_registered` sentinel),
   remove all three shared services: `speak`/`stop_speaking`, `bypass_sensors`,
   and `unpair_arming_device`.

`TelusHub.async_shutdown()` is the first half of that close without the
platform unload, for a setup that fails before any platform was forwarded.

### Config-entry migrations

`async_migrate_entry` brings an older entry to version **5.2** in two layers.
The major version is the vendored integration's and its steps are run as they
are; the minor version is this project's. An entry newer than 5 is refused and
left untouched.

| From → To | Layer | What changes |
| --- | --- | --- |
| v1 → v2 | vendored | Introduce `use_arm_code` boolean; normalize `arm_code` to a string |
| v2 → v3 | vendored | Expand the old single force-bypass/silent/no-entry-delay settings into per-mode `arm_home` / `arm_away` / `arm_night` lists; purge deprecated keys |
| v3 → v4 | vendored | Drop the deprecated keys entirely; rename list members to the explicit `force_bypass` / `silent_arming` / `no_entry_delay` constants |
| v4 → v5 | vendored | Drop the `update_interval` and `ws_reconnect_timeout` options, which configured a polling design the vendored hub does not have |
| 5.1 → 5.2 | this project | Stamp `provider: telus` into the entry's data; carry the registry over (below) |

Credentials, the trusted-device token, the clip-link secret, the arm code and
the doorbell call options are untouched by every step.

The 5.2 step exists for an entry made by a 1.x release of this integration,
whose Alarm.com entities were built on an older library:

- **`provider: telus`.** Without the key the vendored hub signs in to Alarm.com
  itself, with TELUS credentials.
- **Unique-id renames.** The vendored platforms build a sub-entity's unique id
  from its display name where 1.x used a key. `<id>_malfunction` becomes
  `<id>_Malfunction` (binary sensors) and `<id>_debug` becomes `<id>_Debug`
  (buttons), in the registry, so the entity keeps its entity id, history and
  place in dashboards. A rename is skipped, with a warning, if an entity with
  the new id already exists. Main entities (`<id>`) are spelled the same in
  both and need nothing.
- **Removals.** Entities with no successor in the same domain are removed:
  `<id>_battery` binary sensors (battery state is now two sensors per device,
  level and status), and the doorbell settings entities 1.x created from a
  library extension that no longer exists (`_led_brightness` numbers, the chime,
  motion-sensitivity and LED-colour selects, the `_outdoor_chime_onoff`
  switch). The patterns are anchored to the Alarm.com id shape, so this
  project's bridge-served settings entities in the same domains are untouched.
  Those doorbell settings (Skybell HD chime, motion sensitivity and LED) have
  no replacement: the vendored library has no such extension.

The registry step runs in the migration, which Home Assistant finishes before
it sets up any platform: an entity still carrying its old id when its platform
came up would be created a second time under the new one, and the original left
behind dead.

**There is no way back in place.** An entry at 5.2 cannot be loaded by a 1.x
release. Returning to one needs the copies of `core.config_entries`,
`core.entity_registry` and `core.device_registry` from Home Assistant's
`.storage` taken before the update.

---

## The update model

The integration is **push-first with a refresh as the safety net**. No
`DataUpdateCoordinator` polls Alarm.com.

- **Push.** A single websocket to Alarm.com receives real-time device events.
  The library applies each to its in-memory resources and publishes it on its
  event broker; every vendored entity subscribes to its own resource and writes
  its state when an event for it arrives, with no extra API calls.
- **Full refresh.** Every `full_state_poll_interval` minutes (default and
  minimum **5**) the hub re-reads every resource. Values below that risk
  Alarm.com rate-limiting a live account, and the options form does not accept
  them.
- **Reconcile.** The library also re-reads device state shortly after moments
  when an event may have been lost, coalescing a burst of such requests into
  one fetch.

All three matter because the Alarm.com server closes the push websocket roughly
every 5–6 minutes (a token lifetime, not an idle timeout a ping alone can
defeat), and websocket events are deltas with no replay.

### Websocket monitor and reconnect

The library owns the socket and reconnects it. The wait before an attempt is
`10 s × consecutive attempts × a random factor`, capped at five minutes, with
the two additions of the reconnect patch: a 2 s floor, and a separate backoff
(30 s, doubling, to five minutes) for connections that are closed within 30 s
of opening. The attempt count resets when a connection is established.

The hub reacts to the socket's state:

- **Reconnected after having been reported dead:** one full refresh. Anything
  Alarm.com pushed while the socket was down is gone, and this closes the blind
  window without waiting for the next periodic refresh.
- **Dead** (the library gave up on the connection): entities become
  unavailable, the Auth Health sensor reads `telus_error`, and the hub starts
  its own reconnect: up to 5 attempts, waiting `30 s × attempt number` before
  each, every attempt closing the session, signing in again and restarting the
  event monitor. A credential failure during one reloads the entry, which
  leads to reauth. If all five fail, the entry is reloaded.

The hub wraps the library's `ws_connect` to default `heartbeat=60` seconds.
aiohttp then sends a WS ping every 60 s and fails fast if the pong is missing,
which detects a silently dropped connection promptly.

The URL form the vendored library connects with (`/?f=1&auth=<token>`) is
accepted on a live TELUS account: a connection made with it stays up.

The library replaces the connection 4m30s after its token was issued, ahead of
the server's close at about five minutes. The replacement is opened before the
old connection is closed (patch 03 above), so a replacement that works leaves
no gap; the log line is `Replaced WebSocket connection`. While the reader is
between connections for any other reason, nothing is pushed: state follows the
full refresh (`full_state_poll_interval`), a change that begins and ends inside
the gap is not seen, and the Auth Health sensor keeps reading `ok`, because
only a reader that has stopped for good counts as down.

The library does not read `Retry-After`. A `429` at sign-in is reported as
service unavailable and Home Assistant retries setup on its own schedule; a
`429` during a refresh is logged and the next refresh runs at the configured
interval. The bridge's hold does not cover the integration's own session.

> A documented dead end: the live portal connects with extra query params
> (`?f=1&…&ver=A`). Mirroring them in full was **rejected** by the server on the
> reference account: the socket reached `RUNNING` and closed ~1 ms later, every
> time. The reconnect patch's short-lived-connection backoff is what bounds the
> cost if a URL form is refused that way.

### A refresh that fails

The periodic refresh distinguishes three outcomes, which `TelusHub` also
records for the Auth Health sensor:

| Refresh ends in | Hub | Auth Health |
| --- | --- | --- |
| success | entities available | `ok`, `last_success` updated |
| `NotAuthorized` (an endpoint this login may not use) | nothing; the session is fine | unchanged |
| any other authentication error | entities unavailable; reconnect (sign in again), at most once per ten minutes | `reauth_required` |
| anything else (timeout, server error) | logged; retried at the next interval | `telus_error` |

A dead event connection shows as `telus_error` only while the state is `ok`:
it never hides a `reauth_required`, and the connection coming back does not
clear one.

---

## TELUS SSO authentication

TELUS Smart Home is a white-labeled Alarm.com dealer portal. The REST/websocket
API is identical to Alarm.com's; only the login handshake differs. The vendored
library carries that handshake itself and uses it when the bridge object is
built with `telus=True`, which the hub does for an entry whose data has
`provider: telus`:

1. **GET** the portal's `web/Default.aspx`. Landing on the dashboard means the
   session is already signed in and nothing more is sent. Otherwise the request
   must land on the My TELUS login page, whose `goto` parameter carries the
   authorization URL; a different page, or an authorization URL whose callback
   is not the portal's `web/api/TokenSso.ashx`, is `UnexpectedResponse`.
2. **POST** the credentials to the My TELUS password flow.
3. **POST** the session check, with the `acr` value from the authorization URL
   and no body.
4. **GET** the authorization URL and follow the redirect chain, which must end
   on the portal dashboard.
5. Load the account's identity and profile information, as for Alarm.com.

How each failure is classified:

| Where | Status | Raised | Home Assistant |
| --- | --- | --- | --- |
| step 2 | `400`, `401`, `403`, `423` | `AuthenticationFailed` | reauth |
| steps 2–4 | `429`, `5xx` | `ServiceUnavailable` | retry |
| step 3 | `400`, `401`, `403` | `UnexpectedResponse` | retry |
| step 4 | not `200`, or not the dashboard | `UnexpectedResponse` | retry |
| any | other unexpected status | `UnexpectedResponse` | retry |

**Only step 2 is a verdict on the credentials.** Once TELUS has accepted the
password no later failure can mean the password is wrong, and reporting one as
bad credentials puts the entry in "reauthentication required", which Home
Assistant never retries on its own: every entity stays down until someone
re-enters credentials that were correct all along. The step 3 refusal and the
step 4 wrong landing are what the sign-in classification patch changes; the
parent raises `AuthenticationFailed` for both.

Verified against a live TELUS account: this sign-in sequence as a whole, the
bodiless session check included; that the library reports the panel, the zone
sensors and the lock under the unique ids an existing registry holds; a
running Home Assistant migrating an existing 1.x entry without losing an
entity; and lock, unlock, arm home and disarm, each confirmed by the pushed
state change (backlog E116).

> **Caveat:** a verification-code challenge at TELUS's own gateway is not
> handled. The library's verification-code steps are Alarm.com's; whether a
> TELUS account ever reaches them is unknown.

---

## Config flow

`config_flow.py` subclasses the vendored config flow (`TelusFlowHandler`) and
options flow (`TelusOptionsFlowHandler`). Signing in, the verification-code
steps and the arming options are the vendored code; the subclasses change what
a TELUS install with a camera bridge needs changed, and never edit the vendored
module. The vendored class registers itself for the domain when its module is
imported; the subclass, declared for the same domain afterwards, replaces that
registration.

### Initial setup (`async_step_user`)

Prompts for username and password. The override, before handing over to the
vendored step:

- closes the library bridge the previous attempt created, so retyped passwords
  do not leave sessions behind;
- trims both fields of whitespace (a pasted trailing newline is otherwise a
  silent "wrong password");
- forces `provider: telus`, and removes the provider field from the form the
  vendored step returns. The vendored form offers a provider choice that
  defaults to Alarm.com.

The vendored step builds a library bridge and signs in. Outcomes:

| Exception | Result |
| --- | --- |
| `OtpRequired` | → verification method selection step |
| `MustConfigureMfa` | abort `must_enable_2fa` |
| `TimeoutError` / `ClientError` / `ServiceUnavailable` / `UnexpectedResponse` / `NotAuthorized` | error `cannot_connect` |
| `AuthenticationFailed` | error `telus_invalid_auth` |
| anything else | error `unknown` |
| success | → final step |

### OTP steps

`async_step_otp_select_method`, `async_step_otp_app_submit` and
`async_step_otp_submit` handle a verification code when the sign-in asks for
one. If the authenticator app is the only enabled method, it is used without
prompting; choosing SMS or email requests a code, and the submit form can
request another. On success the trusted-device token is stored in the entry
data (key `2fa_cookie`). These steps are the vendored ones, unchanged.

### Final step (`async_step_final`)

The vendored step looks up the active system and either creates the entry or
updates the existing one. The overrides around it:

- **Unique ID is the account email.** The vendored step passes the system id to
  `async_set_unique_id`; the override substitutes the email the library signed
  in as. Every entry of this integration is keyed that way. It prevents
  onboarding the same account twice (abort `already_configured`).
- **An existing entry is merged into, not replaced.** The vendored step calls
  `async_update_and_abort(entry, data=<credentials>)`, and `data=` replaces
  entry data wholesale, dropping `clip_link_secret`. The override turns it into
  `data_updates=`, which merges, preserving the never-rotate invariant.
- **A different account is refused.** If the entry has a unique id and the
  sign-in was as another account, the flow aborts with `unique_id_mismatch` and
  changes nothing. An entry with no unique id gets the email stamped instead.
- **The bridge is told, and only on success.** After an abort with
  `reauth_successful` or `reconfigure_successful`, the new credentials are
  synced to the camera bridge (below). Not on a new entry, and not on a
  wrong-account abort: the bridge is never handed a password that did not work.
- **The flow's library bridge is closed** when the flow ends, including when it
  ends by the "already configured" abort. The bridge that serves the entry is a
  different one, created by entry setup.

### Reauth and reconfigure

- **Reauth** (`async_step_reauth` → `reauth_confirm` → `async_step_user`) is
  triggered by an API auth failure. The override signs in with the
  trusted-device token the entry already holds; the vendored flow starts every
  reauthentication without it, which asks an account with two-step verification
  for a new code although its device is still trusted.
- **Reconfigure** (`async_step_reconfigure`) is reachable from the integration
  card's three-dot menu and lets the user update username/password in place
  without deleting/recreating the entry (entities and devices are preserved).
  It is the same sign-in applied to the existing entry. Neither field is
  pre-filled.

For both, the provider is taken from the entry. The migration always writes it;
should an entry lack it all the same, the override writes `provider: telus`
into the entry *before* anything is sent, because the vendored step would
otherwise sign in to Alarm.com itself with TELUS credentials.

### Camera-bridge credential sync

On reauth/reconfigure, `_async_sync_bridge_credentials` best-effort pushes the
new credentials to the bridge and **unconditionally writes a fallback file** the
bridge also watches:

- `_sync_write_fallback_and_read_secret` (in an executor thread) writes
  `credentials.json` to the shared dir with mode `0o600` and chowns it to the
  share dir's owner (the bridge's non-root user must be able to read it; a
  root-owned file caused the bridge's watcher to log `PermissionError` every
  30 s). It writes to a temp file and `os.replace`s it atomically, then reads back
  the bridge's `control_secret`.
- If a secret is found, it does a live `POST` to the bridge control endpoint with
  a `Bearer` header (using the **shared** HA session, not a created one, to avoid
  leaking a session per sync).
- Any failure is non-fatal: HA's own successful login is the sole determinant of
  reconfigure/reauth success. If the live push fails, the fallback file lets the
  bridge self-heal on its next poll or restart.

See [camera-bridge.md](camera-bridge.md) for the bridge side of this handshake.

### Options flow

Four screens (`async_step_init` → `async_step_modes` → `async_step_polling` →
`async_step_call`). The first two are the vendored ones; the vendored third is
replaced, and the fourth is this project's.

| Screen | Option | Meaning | Default |
| --- | --- | --- | --- |
| `init` | `arm_code` | Optional code required to arm/disarm; a separate "remove saved code" toggle clears it | empty |
| `modes` | `arm_home_options` | Multi-select of Force Bypass / Arm Silently / No Entry Delay | `[]` |
| `modes` | `arm_away_options` | Same, for arm-away | `[]` |
| `modes` | `arm_night_options` | Same, for arm-night | `[]` |
| `polling` | `full_state_poll_interval` | Minutes between full refreshes, 5 to 60 | 5 |
| `call` | `call_enabled`, `call_sip_server`, `call_sip_account`, `call_sip_password`, `call_did`, `call_target` | The ring-to-phone feature | off / empty |

The vendored `polling` screen offers four settings, three of which configure
vendored features this integration does not run (the activity poll and the
browser-side cameras) and allows a refresh interval down to one minute. The
override shows the one setting that applies, with a floor of five.

The **Doorbell Call** screen configures the ring-to-phone feature: the enable
toggle, the VoIP.ms sub-account and the number to call. On save it writes the
camera bridge's `call_settings.json` and pushes `/control/call/settings`, the
same shared-dir + live-push channel the TELUS credentials use, so the bridge
needs no hand-edited env for it.

---

## Entity platforms

`PLATFORMS` (from `const.py`) lists all 14:

| Platform | Backed by | Devices / capabilities exposed |
| --- | --- | --- |
| `alarm_control_panel` | vendored; library partitions | Arm home/away/night, disarm, with the per-mode arming options and the optional arm code |
| `binary_sensor` | vendored; library sensors and water sensors. Plus the stream-health coordinator | Zone states; per-device **Malfunction** and **Bypassed** diagnostics, trouble conditions; plus the **Camera bridge** connectivity diagnostic on the integration service device (bridge-backed; see [Stream health and bridge connectivity](#stream-health-and-bridge-connectivity)) |
| `lock` | vendored; library locks | Lock/unlock. The lock does not ask for the arm code |
| `cover` | vendored; library garage doors + gates | Open/close |
| `light` | vendored; library lights | On/off, brightness where supported |
| `climate` | vendored; library thermostats | HVAC modes, setpoints, fan mode |
| `valve` | vendored; library water valves | Open/close |
| `button` | vendored; library devices and the system. Plus bridge cameras | One **Debug** button per device, system buttons (stop alarms, clear alarms in memory), smoke-sensor clear; **siren start/stop** buttons per camera that supports them (bridge-backed) |
| `sensor` | vendored; library devices. Plus the hub, the activity coordinator and bridge cameras | Per-device **Battery** level and **Battery Status**, battery summaries, water-meter readings; **Auth health** diagnostic sensor; **Recent Events** activity-feed sensor; talkdown status/failure sensors; per-camera **signal strength / battery / status** diagnostics and **solar panel** status; per-camera **Stream state**, **Dropped frames** and **Audio state** stream-health diagnostics (bridge-backed) |
| `event` | vendored; light switch paddles. Plus the camera bridge | A **scene** event per light paddle, also offered as device triggers (`device_trigger.py`); per-camera video-clip events, a system-wide activity event, and a per-doorbell **button press** event (device class `doorbell`), all bridge-backed |
| `number` | bridge cameras | Camera **speaker volume** and **status-LED brightness** (see [Camera settings, siren and diagnostics entities](#camera-settings-siren-and-diagnostics-entities)) |
| `switch` | bridge automation rules + bridge cameras + arming devices | **Video automation rule** pause/resume; camera **privacy mode**, **indoor chime**, **outdoor tone**, **status LED** and the three **TELUS-app notification** toggles (motion / button press / smart chime); per-phone **Disarm alarm on arrival**; **Panel Bluetooth pairing** |
| `select` | bridge cameras + arming devices | Camera **wired chime type**, **TELUS-app notification format** and **live video resolution**; per-phone **enrolled partition**; **Bluetooth disarm window** |
| `camera` | camera bridge | Live RTSP stream + on-demand snapshots |

Which Alarm.com device types an account actually gets entities for is decided
by the vendored platforms and the library, from what the account reports. The
vendored halves are not described further here: their source under `upstream/`
is the reference, and it changes with every sync.

### Vendored platforms

A platform file with a vendored half calls
`async_setup_upstream_platform("<platform>", hass, config_entry,
async_add_entities)`, which fences the vendored module (see [The
fences](#the-fences)) and runs its `async_setup_entry`. The vendored platforms
read the hub and the other shared objects from `config_entry.runtime_data`.

Vendored entities are built on `upstream/entity.py`. A device's main entity has
the bare Alarm.com resource id (`<unit>-<n>`) as its unique id; a sub-entity
has `<id>_<its display name>` (`<id>_Malfunction`, `<id>_Debug`, `<id>_Battery`,
`<id>_Battery Status`). Each device links to its parent by registry id
(`via_device_id`). An entity is available while the hub is: neither a failed
refresh's authentication error nor a dead event connection outstanding.

### Number / Select / Switch

These three platforms have no vendored half. Every entity in them is
bridge-served: see [Camera settings, siren and diagnostics
entities](#camera-settings-siren-and-diagnostics-entities).

### Button

`button.py` runs the vendored platform and adds the bridge-served camera siren
buttons. The vendored **Debug** button fires `DEBUG_REQ_EVENT` with the
resource id; the listener in `__init__.py` answers it (see the setup sequence).

### Sensor

`sensor.py` runs the vendored platform, then provides the **Auth Health** sensor
plus the two talkdown sensors (see [Talkdown diagnostics](#talkdown-diagnostics))
under a synthetic **"TELUS Smart Home Integration"** service device rather than
any Alarm.com device; the **Recent Events** activity-feed sensor on the
**Activity** device it shares with the activity event entity; the per-camera
diagnostic (signal strength / battery / device status) and solar-panel sensors
on the camera devices (see
[Camera settings, siren and diagnostics entities](#camera-settings-siren-and-diagnostics-entities));
and the per-camera **Stream state**, **Dropped frames** and **Audio state**
stream-health sensors, also on the camera devices (see
[Stream health and bridge connectivity](#stream-health-and-bridge-connectivity)).
The two covered here:

- **`AuthHealthSensor`**: an enum diagnostic sensor
  (`ok` / `reauth_required` / `telus_error`) reflecting `hub.auth_health`, with
  `detail` and `last_success` attributes. Lets the user see auth failing from
  inside HA (history graph) instead of only via the reauth notification or
  logs. It is not polled and has no coordinator: `TelusHub` records how each
  full refresh ended and whether the event connection is up (see [A refresh
  that fails](#a-refresh-that-fails)) and calls the entity back when either
  changes.
- **`ActivityFeedSensor`**: state is the count of events on the current activity
  page; the full page (with a durable `clip_link` per clip-bearing event) is in
  the `events` attribute for a dashboard card to render as a scrollable feed. The
  `events` attribute is marked `_unrecorded_attributes` because it is several KB
  and changes on every 30 s poll (TELUS re-signs URLs each time); recording it
  would write ~2,880 multi-KB rows/day of already-ephemeral data. It shares the
  same `ActivityHistoryCoordinator` as the activity event entity, so it adds no
  extra bridge polling.

---

## Camera and event platforms (bridge-dependent)

Cameras and video-clip events do **not** come from the vendored library's device
model. They are served entirely by the [camera bridge](camera-bridge.md), a
standalone container that owns the TELUS video session, WebRTC (Janus) → RTSP
transcoding, and its own TELUS camera-list poll. These HA platforms are thin
mirrors of the bridge's local control server, reached over loopback HTTP with a
`Bearer` secret read from the shared mount.

The shared helper `bridge_client.py` provides:

- `read_control_secret()`: blocking read of the bridge's `control_secret` off
  the shared dir (executor only); returns `None` if the bridge hasn't generated
  it yet (a normal, temporary state right after either container restarts).
- `bridge_get()`: read the secret, then make an authenticated `GET`; returns
  `None` when the secret isn't ready yet, and raises on other failures.

The philosophy throughout: **a bridge that is down or not yet up must never fail
the whole config entry or mark everything unavailable.** Coordinators return
their last data (or empty) on a missing secret and only surface `UpdateFailed` on
a real error.

### Coordinators and endpoints

| Coordinator | Endpoint | Interval | Consumers |
| --- | --- | --- | --- |
| `CameraBridgeCoordinator` (camera.py) | `/control/cameras` | 60 s | camera.py, event.py |
| `VideoEventsCoordinator` (event.py) | `/control/events` | 30 s | per-camera event entities |
| `ActivityHistoryCoordinator` (event.py) | `/control/history` | 30 s | activity event entity, doorbell-press event entities, activity-feed sensor |
| `AutomationRulesCoordinator` (switch.py) | `/control/automations` | 300 s | automation-rule switches |
| `CameraSettingsCoordinator` (camera_settings_coordinator.py) | `/control/cameras/{id}/settings` + `/diagnostics` | 600 s | volume number, privacy switch, siren buttons, camera diagnostic sensors, and *which cameras are doorbells* (creation gate only; the doorbell event entity itself rides the activity coordinator) |
| `StreamHealthCoordinator` (sensor.py) | `/control/status` | 30 s | per-camera stream-health sensors (stream state, dropped frames, audio state), camera-bridge connectivity binary sensor |
| `TalkMetricsCoordinator` (sensor.py) | `/control/metrics` | 120 s | talkdown status/failure sensors |

The camera-list interval (60 s) is kept below the bridge's own camera-discovery
interval so a camera the bridge just found appears in HA on the next cycle. The
camera and activity coordinators are created in `__init__.py` and shared via
`hass.data` so multiple platforms read the same instance. The stream-health
coordinator's 30 s interval is safe where other intervals are cautious:
`/control/status` answers from an in-memory dict the bridge's own camera loops
maintain, entirely over loopback with **zero Alarm.com requests behind it**, so
the short poll buys "the stream died" being visible within half a minute at no
rate-limit cost;
see [Stream health and bridge connectivity](#stream-health-and-bridge-connectivity)
for how it is shared between `sensor.py` and `binary_sensor.py`.

Every TELUS-backed coordinator in the table (events, activity history,
automation rules, camera settings, and the two arming-device coordinators in
`arming_devices_coordinator.py`) mixes in `RateLimitHoldMixin` from
`bridge_client.py`: a bridge `429 rate_limited` keeps the last page and
**pauses that coordinator's polling for the bridge's `Retry-After`** -- the
edge's own wait, or the remaining time on the bridge's cloud hold -- instead of
failing the update and coming straight back on the next interval, which for the
two 30 s pollers was ~120 knocks an hour into a 30 min block (backlog E105).
The page is stale rather than wrong and the bridge is reachable, so the entities
stay available on what they last knew. The settings sweep stops at the first
camera to answer 429 and keeps every camera's last page. The two loopback-only
coordinators (`CameraBridgeCoordinator`, `StreamHealthCoordinator`) are not
held.

### Camera platform

`TelusCamera` is a `CoordinatorEntity` + `Camera` created **per bridge-reported
camera**, dynamically: `_add_new_cameras` runs as a coordinator listener on every
poll and adds entities for any newly-discovered camera id, so cameras added to
the TELUS account later appear with no restart. `available` follows the
coordinator health plus whether the bridge still reports that specific camera.

- `stream_source()` returns the RTSP URL the bridge publishes.
- `async_camera_image()` prefers a **warm live-stream frame** (the common case;
  streams stay up 24/7), then falls back to TELUS's **on-demand snapshot** via the
  bridge (`/control/cameras/<id>/snapshot`), then to a **cold-stream keyframe**.
  The snapshot call is bounded at 8 s to stay inside core's 10 s image budget (a
  larger budget previously caused dashboard thumbnails to 500 before any fallback
  could run). It validates the JPEG magic bytes because the bridge forwards
  whatever TELUS returns with a hardcoded `image/jpeg` content type, even an HTML
  error page.

### Event platform

Three entity kinds. The `CameraSettingsCoordinator` also appears here, but only
to decide *which* cameras get a doorbell entity; see below.

- **`TelusCameraEvent`**: one `EventEntity` per camera (sharing the camera's
  device via identical identifiers, so it appears as a second entity on the
  camera device). Fires `person` / `vehicle` / `animal` / `other` (classified
  from TELUS's free-text description, matching French and English) for any clip
  newer than the baseline. The baseline is re-derived on every entity creation so
  a **restart never replays old clips as new events**, and it adopts the first
  non-empty page as its baseline when the event coordinator is still empty at
  creation (otherwise the first successful poll would replay up to 20 historical
  clips and trigger every attached automation). State is written **once per
  event** so a multi-event poll produces one `state_changed` each.
- **`TelusActivityEvent`**: one entity for the whole account, covering the
  system-wide Activity feed (arm/disarm, door/lock, camera/doorbell triggers).
  Baseline is tracked as a **set of ids** rather than a timestamp high-water mark
  (activity ids are opaque strings; duplicate/formatting hazards make timestamps
  unsound). It also re-fires an event **exactly once more** if an entry gains a
  clip it lacked when first seen (`_fired_with_clip`): TELUS attaches the media
  relationship a poll or two after the entry first appears, so this avoids
  permanently losing a doorbell clip notification. Both sets are re-based onto the
  current (bounded, 20-entry) page each poll so they can't grow unbounded. Its
  attributes carry `event_type_name` (TELUS's untranslated server-side enum for
  what the entry *is*) so a template or condition on this catch-all entity can
  key off something the account's language does not change.
- **`TelusDoorbellEvent`**: one `EventEntity` per doorbell, device class
  **`doorbell`**, attached to that camera's existing device. Fires the single
  event type `ring` (`DoorbellEventType.RING`, the standard type every
  doorbell-class entity must declare; TELUS reports no long/double press, so
  there is no second type). This is what a ring-triggered automation should
  trigger on; see [Triggering on a doorbell press](#triggering-on-a-doorbell-press)
  below for the mechanics and the rationale.
- All three entity kinds attach a durable, signed **`clip_link`** (via
  `_clip_link_for` → `clip_view.py`) alongside the raw `download_url`. The raw
  URL expires within minutes; the `clip_link` re-mints a fresh URL at click time
  and is what notifications should put behind their tap action.

### Triggering on a doorbell press

A press is also visible in `TelusActivityEvent`'s feed, but only as a generic
`other` event whose `description` is free text, so before this entity existed,
every ring automation had to pattern-match that text.

**Matching is on `event_type_name == "DoorbellButtonPress"`, never on the
description.** This account's activity descriptions have been observed in both
French (`Déclenché par caméra (Une personne)`, `Mouvement détecté`) and English
(`Button Push`, `Locked (Manually locked)`). The language is a server-side
account property, so a text match is a latent failure that would surface as the
doorbell simply never firing again: no error, no log line. `event_type_name` is
a server-side enum and is not translated. The bridge already carries it through
`/control/history` (see [control-api.md](control-api.md#get-controlhistory)); the
entity reads it straight off the coordinator.
`camera-bridge/tests/test_history_events.py` pins the rename it depends on, and
`tests/test_event_entities.py` pins the matcher itself from both sides: a
French-described press fires, and an entry whose description says `Button Push`
while its enum says otherwise does not.

**Which cameras get one.** `_is_doorbell()` gates on the chime capability flags
in the camera's `/settings` `audio` section: `supports_indoor_chime`,
`supports_outdoor_tone` or `supports_chime_type` (any one of the three; they are
independent). A chime is what a camera with no bell to ring does not have. Two
plausible-looking alternatives are deliberately rejected:

- **`notifications.supports_button_press`** resolves from
  `panelNotificationEnableDisableFeatureSupport`, the *same* upstream enum behind
  the motion-notification toggle, so it reads true for any camera that can push a
  notification at all, doorbell or not.
- **"has a press ever been seen for this camera"** is a direct signal but an
  unstable one: the feed is a bounded 20-entry page, so it answers "no" for a
  doorbell nobody has rung lately. The entity would appear and vanish across
  restarts, taking its history and breaking any automation referencing it, and
  the press that created the entity could not fire it.

Creation therefore goes through `async_add_camera_entities` (the same
capability-gated path the siren buttons and chime switches use), so a doorbell
added to the account later gets its entity with no restart, while *firing* is
driven by the activity coordinator, the only feed carrying presses.

**Attribution to a camera** is by `device_id`, which the history feed reports as
the alarm.com device id (`<unit>-<did>`), the same id shape `/control/cameras`
uses, and therefore expected to be the same id the entity was constructed with.
Never by `device_description`, which is a user-editable label.

**Unverified:** a press and its camera's `/control/cameras` entry have not been
observed side by side, so the two ids being byte-identical is inferred from the
shared id scheme rather than confirmed against a capture. If a doorbell entity
exists but never fires on a real press, check that equality first.

**Firing exactly once.** Dedup reuses `TelusActivityEvent`'s mechanism rather
than inventing a second one: a set of the press ids present on the current page,
re-based each poll. Activity ids are opaque strings so they cannot be compared
for recency, and a timestamp high-water mark is worse: a strict `>` permanently
discards anything sharing the newest timestamp, and one press reliably produces
several feed entries inside the same second. The set is bounded by the page size
because anything that scrolls off is older than everything still on the page and
can never legitimately return.

**A restart cannot re-fire an old press.** The baseline is re-derived at entity
creation and nothing is persisted, so every press already in the feed when the
integration loads is history. The empty-page case is handled the same way
`TelusCameraEvent` handles it: an empty first page means "the bridge isn't up
yet", not "no presses exist", so the first *non-empty* page is adopted as the
baseline instead of firing everything on it.

**Attributes:** `event_id`, `timestamp`, `camera_id`, `device_description`,
`description` (display only), `event_type_name`, plus the same
`thumbnail_url` / `download_url` / `clip_duration_ms` / `video_event_id` /
`clip_link` clip shape as the other two event entities. Expect the clip fields to
be `null` more often here: TELUS attaches the media relationship a poll or two
*after* the history entry appears, and this entity deliberately does **not**
re-fire when it does. A doorbell that rings an automation twice for one press is
worse than one whose first notification carries no thumbnail; use
`TelusActivityEvent`, which does re-fire exactly once on clip arrival, for a
clip-carrying notification.

---

## Camera settings, siren and diagnostics entities

A second family of bridge-dependent entities sits on top of the bridge's
camera-settings routes (see
[control-api.md](control-api.md#camera-settings-diagnostics-siren-and-privacy)):
a speaker-volume **Number**, a privacy-mode **Switch**, two siren **Buttons**, the
chime, LED and notification controls, and up to four diagnostic **Sensors**. They
exist because the useful half of the camera's own configuration (how loud
talkdown is heard, whether the chime rings, whether the Wi-Fi is degrading) was
previously reachable only through TELUS's own app or portal.

The camera entities attach to the **camera device** the
[camera platform](#camera-platform) already creates (identical `DeviceInfo`
identifiers), so they appear as extra entities on "Front Door" rather than under
the synthetic integration device that holds Auth Health and the talkdown sensors.
A camera the bridge no longer reports takes its settings entities with it.

The table below also covers the **alarm-side** entities that share this family's
machinery but no camera: the per-phone Bluetooth disarming controls, which live on
a device per paired phone, and the panel-wide Bluetooth settings, which live on
the integration's own service device. Those have their own coordinators and
routes; see [The Bluetooth disarming entities](#the-bluetooth-disarming-entities).

### The settings coordinator

One `CameraSettingsCoordinator`, shared by all four platforms, polls
`/control/cameras/{id}/settings` and `/control/cameras/{id}/diagnostics` per
bridge-reported camera every **600 s**.

That interval is deliberately slow. Each cycle is two bridge requests per camera
and nine upstream TELUS reads behind them: four website settings documents
(audio, image, video, and the `generalSettings` document that carries the LED,
notification and solar sections together), two mobile reads for the siren and
privacy records, and three more for signal, battery and status. These values only change when a person changes them, and Alarm.com's rate limits are undocumented
and can lock an account, so there is nothing to win by polling faster and a real
account-level risk in trying. Nothing in this path touches the always-warm video
pipeline.

Unlike the camera and activity coordinators it is **not** created in
`__init__.py`. `camera_settings_coordinator.async_get_camera_settings_coordinator()`
builds it on first use and stashes it under `DATA_CAMERA_SETTINGS_COORDINATOR`, so
whichever of the four platforms sets up first wins and the others attach to the
same instance, and an account with no bridge cameras never creates it at all.
Teardown is free: `__init__.py` pops the whole per-entry `hass.data` dict on
unload.

Its first refresh is a plain `async_refresh()`, never
`async_config_entry_first_refresh()`, for the same reason as the camera and
activity coordinators: the bridge is deployed and updated **separately** from the
integration, so it may be down, restarting, or simply an older build that does not
serve these routes yet. Any of those must leave these entities unavailable and
nothing else; aborting the config entry would take the alarm panel, the locks and
every sensor down with it.

That first refresh is also **not awaited**. It runs as a config-entry background
task (`async_create_background_task`), and `async_get_camera_settings_coordinator`
returns as soon as the instance is stashed. Swallowing the exception is only half
the protection: one poll cycle is two bridge requests per camera: the
`/settings` request bounded by the shared client's 10 s timeout and the
`/diagnostics` request by its own 45 s timeout
(`CAMERA_DIAGNOSTICS_TIMEOUT_SECONDS`; the signal read alone can legitimately
take ~25 s on some models), so a bridge that is *slow* rather than *down*
costs up to ~55 s per camera and can outlast Home Assistant's 60 s
platform-setup budget with two cameras, which aborts whichever of
`button`/`number`/`switch`/`sensor` set up first, taking the Debug buttons, the
vendored battery sensors and the integration diagnostics with it. Not waiting
turns that into "entities appear a moment later".

The cost of not waiting is that capability-gated entities are **late, not
missing**: with no data at setup time the siren Buttons cannot be created yet
(they exist only for a camera reporting the permission), so they arrive on the
first successful poll via the coordinator listener described below. Anything
referencing them must tolerate their absence for one poll interval after a
restart, the same tolerance a camera added to the account later already
requires.

### The entities

| Entity | Platform | Created when | Behaviour |
| --- | --- | --- | --- |
| **Speaker volume** | `number` | The camera reports `supports_call_volume` | Slider over the device's own `call_volume_min`–`call_volume_max` (0–10 on the doorbell), step 1, entity category *config*. Setting it POSTs `/settings/volume` and refreshes the coordinator from the response |
| **Privacy mode** | `switch` | One per bridge-reported camera | On/off via `/privacy`. Reports **unavailable** when the camera reports no privacy support |
| **Siren start**, **Siren stop** | `button` | Only when the bridge reports the camera has a siren **this account may manually trigger** | Each press POSTs `/siren` with `start` / `stop` |
| **Indoor chime** | `switch` | The camera reports `supports_indoor_chime` | On/off via `/settings/chime` (`indoor_on`), entity category *config*. Also reports **unavailable** while the selected wired chime type is one the bridge flags `disables_indoor_chime`; see below |
| **Outdoor tone** | `switch` | The camera reports `supports_outdoor_tone` | The tone the doorbell itself plays, on/off via `/settings/chime` (`outdoor_on`), entity category *config*. Its **volume** is a separate capability and has no entity: `supports_outdoor_tone_volume` is false on the reference doorbell |
| **Wired chime type** | `select` | The camera reports `supports_chime_type` | Which kind of physical chime the doorbell is wired to, *not* a ringtone. Options come from the bridge's `chime_type_choices` (e.g. None / Mechanical / Digital); selecting one POSTs `/settings/chime` with `chime_type` |
| **Status LED** | `switch` | The camera reports `led.supports_enabled` | The indicator light on the device, on/off via `/settings/led`, entity category *config*. **Not** the infrared illuminator: that is `ir_led_enabled` on the image route |
| **Status LED brightness** | `number` | The camera reports `led.supports_brightness` | Both cameras on the reference account report this **false**, so neither gets one; the entity exists for models that can dim and has never run against real hardware |
| **TELUS app motion notifications**, **TELUS app button press notifications**, **TELUS app smart chime notifications** | `switch` | Each gated on its own `notifications.supports_*` | What TELUS pushes to its **own app**: nothing to do with Home Assistant's notifications. Via `/settings/notifications`, entity category *config*. A camera that is not a doorbell reports every flag false and gets none |
| **TELUS app notification format** | `select` | The camera reports `notifications.supports_format` | Whether TELUS's push carries just text or a thumbnail. Two options only: the upstream enum has four members and the other two are a null state and a legacy value alarm.com rewrites away |
| **Live video resolution** | `select` | The camera reports `video.supports_live_resolution` | The **live** stream's resolution, labelled the way TELUS labels it. Changing it changes what the bridge restreams, verified live, despite the bridge asking TELUS for the "highest resolution" source. Takes effect on the next stream renegotiation, not immediately |
| **Disarm alarm on arrival** | `switch` | One per paired phone reporting `supports_disarming_toggle` | Whether that phone disarms the panel when it comes within range. Each phone is its own device in the registry, named as TELUS names it, so it is clear *whose* phone opens the house. Polled every 15 minutes; nothing but a person changes it |
| **Disarms partition** | `select` | One per paired phone reporting `supports_enrolled_partition`, **and only on an account with two or more partitions** | Which partition that phone disarms. Options come from the record's `enrolled_partition_choices`; selecting one POSTs `/arming-devices/{id}/enrolled-partition` with the partition **number**. See below for why a single-partition account gets no entity |
| **Panel Bluetooth pairing** | `switch` | The panel reports `supports_pairing_enabled` | Whether the panel accepts Bluetooth pairing at all, i.e. whether a phone that is not already enrolled can be added. On the integration's **service device**, not a camera and not a phone. **Not a master switch** over the per-phone toggles; see below |
| **Bluetooth disarm window** | `select` | The panel reports `supports_timeout` | How long the panel stays disarmable after a paired phone is seen. Also on the service device. A select rather than a number: the vendor offers exactly five windows (1, 5, 10, 20 and 30 minutes) and the bridge reports both the unit and the set, so the options are labelled "5 minutes" rather than a bare `5` |
| **Solar panel** | `sensor` | The camera reports `solar.supports_connected` | Whether a solar panel is attached, as an enum sensor reading *Connected* / *Not connected*, entity category *diagnostic*. **Both cameras on the reference account report the feature unsupported, so neither gets one** |
| **Signal strength** | `sensor` | The camera reports a signal strength | Diagnostic, graphable, but **no device class and no unit**: the bridge reports alarm.com's normalized 0–100 score, which is not dBm, and the fallback keys other models use have an unverified unit |
| **Battery** | `sensor` | The camera reports a battery level | Diagnostic, device class *battery*, % |
| **Camera status** | `sensor` | The camera reports a device status | Diagnostic, the upstream status string |

### Where each capability flag is read from

The volume Number and the diagnostic Sensors gate on fields the settings and
diagnostics responses document directly (`supports_call_volume`; a non-null
`signal_strength` / `battery` / `device_status`).

### Two small behaviours worth knowing

**Signal strength is labelled per camera, not globally.** The bridge says which
upstream key a reading came from, and the sensor declares a percentage only for
`normalizedSignalStrength`, alarm.com's 0-100 score. Other key spellings (kept
for camera models this was never tested against, and possibly real dBm) stay
unlabelled. Home Assistant records long-term statistics against the declared
unit, so a wrong label is not something a later fix undoes.

**Changing the wired chime type to "none" raises a notification.** That setting
turns the indoor chime off at TELUS and choosing a real type again does not turn
it back on. The integration does not silently re-enable it (re-arming something
someone may have wanted off is the worse failure) so instead it says what
happened, naming the camera, once per camera rather than once per change.

### The notification switches are TELUS's notifications, not yours

The three notification switches control what **alarm.com pushes to its own mobile
app**. Turning one off does not affect any automation, event or notification on
the Home Assistant side, and turning one on does not create one. The reason to
want them is the opposite of subtle: a doorbell press that notifies you twice,
once from the TELUS app and once from your own automation, and only one of those
is under your control from here.

They are gated independently and by three different upstream rules, which the
bridge has already collapsed into three booleans; see
[control-api.md](control-api.md). The visible consequence is that a camera which
is not a doorbell gets none of these switches, which is correct rather than
missing.

The notification **format** (text-only versus with a thumbnail) is a select.
Its two options are the only two alarm.com offers: the upstream enum has four
members, but one is a null state and one is a legacy value the portal rewrites
away when it reads it. The numbers behind them were read out of the portal's own
JavaScript, which is a public static asset, rather than guessed; see
[control-api.md](control-api.md).

### The chime entities, and why the indoor switch can go unavailable

The three chime entities are gated by **three separate** capability flags, which
is easy to get wrong because they sound like one feature: `supports_indoor_chime`
(the wired chime's on/off), `supports_chime_type` (which kind of chime it is), and
`supports_outdoor_tone` (the speaker the doorbell has of its own). A fourth,
`supports_outdoor_tone_volume`, is false on the reference doorbell (it can mute
the outdoor tone but not level it) so no volume control is offered for it.

The **wired chime type** is not a ringtone. It tells the doorbell what kind of
physical chime is on the other end of its wires, and its option names come from
the mobile API rather than being hardcoded: the website API publishes only bare
integers. If that secondary read fails the select still works, showing the
numbers. See [control-api.md](control-api.md#chime_type_choices-names-for-the-chime-types).

Each option carries a `disables_indoor_chime` flag, and the **Indoor chime switch
reports unavailable** when the selected type sets it: picking "no wired chime"
leaves the toggle nothing to ring, and the alarm.com portal greys its own control
out in the same state. Nothing in the integration hardcodes which number that is;
the flag exists so clients do not have to know. When the labelled options are
missing, or the current type is not among them, the switch stays available rather
than guessing itself into unavailability.

One upstream behaviour to know about, verified live: **picking the "none" chime
type turns the indoor chime off at TELUS, and picking a real type again does not
turn it back on.** The Indoor chime switch will therefore read *off* (not merely
unavailable) after a round trip through "none", and has to be switched on again
by hand. The integration does not paper over this: silently re-enabling a chime
the user may have wanted off is a worse failure than leaving it where TELUS put
it.

The siren and privacy capabilities come from somewhere else entirely: the
**mobile** API's `GetAllSirenDevices` and `GetAllCameraPrivacyModeInfo`, which
the bridge reads anyway before it will act on a write. It normalizes each into a
fixed shape and hands them back as two optional sections of the settings
response; the
[siren/privacy contract](control-api.md#the-siren-and-privacy-sections-a-fixed-contract)
in control-api.md is the authority on those key names, and this integration
depends on them exactly:

| Section | Field | Used for |
| --- | --- | --- |
| `settings.siren` | `can_manually_trigger` (bool) | Whether the siren Buttons exist at all |
| `settings.siren` | `active` (bool), `timestamp_end` | Not consumed today: the Buttons hold no state, deliberately (see below) |
| `settings.privacy` | `supported` (bool) | Whether the privacy Switch is available |
| `settings.privacy` | `active` (bool) | The Switch's on/off state |

Either section can be **`null`**, which the integration treats as *not reported*
and never as *unsupported*: a `null` siren section means no siren Buttons this
cycle, and a `null` privacy section leaves the Switch unavailable. Both are the
right outcome for a capability nothing has reported, and both mean neither
control can be pressed into a `422`. The most common cause is a bridge running
with `TALKDOWN_ENABLED=false`, which has no mobile session to read either record
through; it is a bridge-configuration state, not a device one.

Note that the siren Buttons hold no state even though `active` / `timestamp_end`
are available: the siren's duration is chosen server-side, so there is no on/off
the integration could honestly represent, hence two Buttons rather than one
Switch.

**Nothing here writes on its own.** Setup, polling and reloads only ever `GET`;
the volume, the switch and the buttons issue their `POST` solely from a user (or
automation) acting on the entity. That matters most for the siren, which is
audible hardware in a home; see the caution in
[control-api.md](control-api.md#post-controlcamerascamera_idsiren) before pressing
it the first time on a new device.

### The Bluetooth disarming entities

Three settings, all the same class of thing (who may walk up to a house and have
the alarm turn itself off) spread across two coordinators, both polling every
**15 minutes** because these are configuration records that only move when a
person moves them, and every cycle is a live Alarm.com round trip on an account
whose rate limits are undocumented. Neither poll is the feedback path for a change
made here: every write adopts the record the bridge answers with.

- **Per phone** (`ArmingDevicesCoordinator`, `GET /control/arming-devices`): the
  "Disarm alarm on arrival" switch and the "Enrolled partition" select. Each phone
  is its own device in the registry, named as TELUS names it, so it is clear
  *whose* phone opens the house.
- **Per system** (`PanelBluetoothCoordinator`, `GET /control/bluetooth-disarming`):
  the "Panel Bluetooth pairing" switch and the "Bluetooth disarm window" select.
  Both sit on the integration's **service device**, alongside Auth Health and the
  talkdown sensors: they belong to no phone and no camera, and the alarm panel's
  own device comes from the vendored library's device model, which these
  bridge-served entities have no handle on and which is not guaranteed to exist.

Three things about them are load-bearing:

**The panel pairing switch is not a master switch.** Whatever it looks like
sitting beside the per-phone toggles, turning it off is not established to stop an
already-paired phone from disarming. The TELUS portal's per-device page never
consults that document, and what the panel *firmware* does with the flag is
unresolved: "the portal does not read it" is evidence about the portal. What it
is definitely for is taking the panel out of pairing mode, so a phone that is not
already enrolled cannot be added. A user who wants to be sure a particular phone
cannot disarm must turn that phone's own switch off.

**The disarm window is a select, not a number.** The panel does not take a free
range: the vendor offers exactly five windows (1, 5, 10, 20 and 30 minutes) and
the bridge reports both the unit and the set, because the upstream document
publishes neither and no client could derive them. The options are labelled from
the unit the bridge reports rather than from a hardcoded word, and read "5
minutes" rather than a bare "5". A panel reporting a window the vendor no longer
offers reads as unknown rather than being snapped to the nearest option, which
would misreport it and make the next write look like a no-op.

**The enrolled-partition select is only created on an account with two or more
partitions.** That is a judgement about what to put in front of a user, not a
technical limit: the bridge accepts the write on a single-partition account
either way. An entity offering exactly one option, already selected, cannot
express anything: the only interaction it permits is re-selecting what is already
true, which is a whole-record `PUT` to a live alarm panel that changes nothing and
carries every risk such a write carries. It would also appear on the majority of
installs, since most homes have one partition, as a permanently inert control. The
information is not lost (the disarming switch publishes `enrolled_partition_id`
as an attribute either way) and the select appears by itself if a second
partition is ever added, because the builder is re-offered on every poll until it
yields something. An empty choices list (the bridge failing to read the partition
list) lands on the same "no entity" answer, and is likewise retried next poll.

One caveat applies to both panel-level entities: **the bridge's write shape for
`/control/bluetooth-disarming` is inferred from the sibling per-device endpoint
rather than captured.** If one of these writes fails, suspect the reconstruction
at least as readily as the panel.

The pairing switch also publishes the paired phones as `enrolled_device_ids`:
opaque ids and not descriptions, because those are household members' names and an
entity attribute is recorded, shown in the UI, and included in diagnostics
downloads. The switch entities are already named after the phones for anyone who
needs to tell which is which.

### The solar-panel sensor is a sensor, not a binary sensor

The underlying field is a plain boolean, so `binary_sensor` is the reflexive
choice, and the wrong one. Home Assistant renders a binary sensor's two states
through its device class, and there is no device class for "is a solar accessory
attached"; without one it reads as a bare On/Off, which for a wiring fact says the
wrong thing, since *On* suggests something is powered up or generating when all
the camera has said is that an accessory is present. An enum sensor reading
*Connected* / *Not connected* says exactly and only what the flag means. The
device classes that come closest (`plug`, `power`, `connectivity`) all describe a
live electrical or network condition rather than an installation.

There is no state class and no statistics: this does not change unless someone
physically installs or removes a panel. And it produces **no entity at all on
hardware that reports no solar support**, which is the case on both cameras this
was built against: a camera with no solar hardware reporting a permanent "not
connected" is noise dressed up as diagnostics. The gate is the support flag, never
the value: a camera that cannot answer the question sends the same
`connected: false` as one that answered "no".

### Absent versus unavailable

The two are used deliberately and differently:

- **A capability the device does not have gets no entity at all.** A camera with
  no adjustable speaker gets no volume Number; a camera this account may not
  sound gets no siren Buttons; a mains-powered camera gets no Battery sensor.
  Creating them anyway would put permanently-broken controls on the dashboard,
  and every press or slide would be a `422 unsupported` from the bridge.
- **Privacy mode is the exception: the Switch is always created and goes
  unavailable** when support is missing. Privacy support is read per poll, so
  "unsupported" and "the bridge did not answer this cycle" arrive the same way,
  and an entity that disappears takes its history and any automation referencing
  it with it, which is a much worse outcome than one that reads unavailable for a
  poll or two.

A write the device refuses (`422`) surfaces as a `HomeAssistantError` on the
service call rather than being swallowed, so a control that has stopped being
supported is visible instead of appearing to work. A rate-limited write (`429`)
surfaces the same way, worded "Alarm.com is rate-limiting this account; the
change was not applied -- try again in {N}s"; `async_bridge_post` takes the
wait from the bridge's `Retry-After` header, falls back to the response body's
`retry_after`, and ends "try again later" when neither is readable. The
integration only reports the server's wait; it never retries the write, so a
retry cannot walk straight back into the limiter.

The bridge's image and video/clip settings routes have **no entities yet**: the
URL templates are in `const.py` so the control surface is described in one place,
but brightness, HDR, clip resolution and retention are still curl-only. That is a
gap to fill, not a deliberate omission.


---

## Diagnostics

`diagnostics.py` implements `async_get_config_entry_diagnostics` and
`async_get_device_diagnostics` by calling the vendored ones and adding to the
result. The vendored dump holds the entry's data and options, the hub's
connection health (availability, the active system, the last websocket events
reduced to four fields each), and the raw resource of every device the library
holds; the per-device dump is the same, narrowed to the resources behind one
device. Its `cameras` section reports that there is no camera session, since
this integration does not open the vendored one. This project adds a `telus`
section: `auth_health`, `auth_health_detail` and `last_auth_success` from the
hub.

Redaction is security-critical: `config_entry.data` stores a **plaintext
username and password**, and `async_redact_data` only redacts by dict key. It
happens twice. The vendored list covers the credentials, the trusted-device
token, the arm code, emails and a set of network and camera-token keys found
in raw resources. It knows nothing of the keys this project adds to the entry,
so the whole result is redacted again with `FORK_TO_REDACT`: the clip-link
signing secret (anyone holding it can mint links that open recorded clips) and
the SIP server, account, password and both phone numbers of the doorbell call
feature. A diagnostics dump attached to a bug report must never leak these.

---

## Key constants reference

From `const.py` (timing and identity):

| Constant | Value | Meaning |
| --- | --- | --- |
| `DEFAULT_FULL_STATE_POLL_INTERVAL_MINUTES` | 5 | Default, and the options form's minimum, for the full refresh behind push |
| `CAMERA_DISCOVERY_POLL_INTERVAL_SECONDS` | 60 | Camera-list poll |
| `VIDEO_EVENTS_POLL_INTERVAL_SECONDS` | 30 | Video-clip / activity poll |
| `AUTOMATION_RULES_POLL_INTERVAL_SECONDS` | 300 | Automation-rule poll |
| `CAMERA_SETTINGS_POLL_INTERVAL_SECONDS` | 600 | Camera settings + diagnostics poll; seven website reads per camera per cycle, the account's largest consumer at any shorter interval |
| `CAMERA_DIAGNOSTICS_TIMEOUT_SECONDS` | 45 | Per-request timeout for the `/diagnostics` bridge read (the signal read alone can take ~25 s on some models); the `/settings` read keeps the shared 10 s default |
| `ARMING_DEVICES_POLL_INTERVAL_SECONDS` | 900 | Bluetooth arming devices **and** the panel-wide Bluetooth settings poll |
| `TALK_METRICS_POLL_INTERVAL_SECONDS` | 120 | Talkdown-counter poll (`/control/metrics`) |
| `STREAM_HEALTH_POLL_INTERVAL_SECONDS` | 30 | Stream-health poll (`/control/status`): loopback-only, answered from bridge memory, zero Alarm.com cost |
| `CLIP_LINK_TTL_SECONDS` | 90 days | Signed clip-link lifetime |

Bridge control endpoints all live on `http://127.0.0.1:8199/control/…` (both
containers run `--network host`, so loopback reaches the bridge). The shared
directory is HA's `/share/telus_cam_bridge` (mounted into the bridge at
`/shared`). `hass.data` keys: `DATA_HUB`, `DATA_CAMERA_COORDINATOR`,
`DATA_ACTIVITY_COORDINATOR`, `DATA_CAMERA_SETTINGS_COORDINATOR`,
`DATA_ARMING_DEVICES_COORDINATOR`, `DATA_PANEL_BLUETOOTH_COORDINATOR`,
`DATA_STREAM_HEALTH_COORDINATOR`.

The timing of the Alarm.com connection itself is not in `const.py`. It lives in
the vendored code: the hub's websocket heartbeat (60 s), its reconnect schedule
after a dead connection (5 attempts, `30 s × attempt`), the ten-minute floor
between sign-ins caused by a refresh's authentication error, and the 300 s bound
on signing in plus the first device load are constants in `upstream/hub.py`;
the library's own reconnect waits are in its `websocket/client.py`, where the
reconnect patch adds its floor and short-lived-connection backoff.

## Talkdown diagnostics

Two diagnostic sensors surface the bridge's talkdown counters (see
[control-api.md](control-api.md#get-controlmetrics)), so a talk that starts
failing is visible in Home Assistant instead of only as an HTTP error to whoever
triggered it. Both sit under the synthetic "TELUS Smart Home Integration" device
alongside Auth Health, and are polled slowly: the counters only move when
someone triggers a talk.

| Entity | State | Useful attributes |
| --- | --- | --- |
| `sensor.…_talkdown_status` | `idle`, `ok`, `stopped`, `rejected`, `failed` | `last_failure_reason`, `last_played_seconds`, `last_camera_id`, `by_path` (talks per transport: `full_duplex` / `webrtc` / `srtp`; which audio path is actually being used is otherwise invisible from HA), `recent` (last 5) |
| `sensor.…_talkdown_failures` | failed count since the bridge started (`total_increasing`) | `attempts`, `succeeded`, `stopped`, `rejected_in_progress`, `failures_by_reason`, `by_endpoint`, `by_codec`, `renegotiations`, `audio_seconds_played` |

The state is deliberately coarse (`failed`, not `failed:media_error`) so it is
easy to automate on; the reason rides along as an attribute. The failure count
resets to 0 when the bridge restarts, which `total_increasing` treats as a
counter reset rather than a spike.

### Getting told when talkdown breaks

```yaml
automation:
  - alias: Doorbell talkdown failed
    trigger:
      - trigger: state
        entity_id: sensor.telus_smart_home_integration_talkdown_status
        to: failed
    action:
      - action: notify.mobile_app_phone
        data:
          title: Doorbell talkdown failed
          message: >-
            {{ state_attr('sensor.telus_smart_home_integration_talkdown_status',
                          'last_failure_reason') }}
            (failures since bridge start:
            {{ states('sensor.telus_smart_home_integration_talkdown_failures') }})
```

`no_upstream_audio` suggests the device stopped advertising a talk path;
`transport_error` / `network_error` point at the doorbell or the LAN;
`media_error` means the audio you supplied could not be fetched or decoded.

## Stream health and bridge connectivity

Four entities surface the bridge's own pipeline diagnostics (the
[`GET /control/status`](control-api.md#get-controlstatus) payload), so a stream
stuck reconnecting, a camera publishing silence, or a bridge container that is
down altogether is visible in Home Assistant instead of only in the bridge's
container logs.

| Entity | Platform | Device | State |
| --- | --- | --- | --- |
| **Stream state** | `sensor` (enum, diagnostic) | the camera device | `connecting`, `streaming`, `reconnecting`, `no_media`, or `restart_deferred` |
| **Dropped frames** | `sensor` (`total_increasing`, diagnostic) | the camera device | lifetime count of frames the bridge dropped for that camera |
| **Audio state** | `sensor` (enum, diagnostic) | the camera device | `not_consuming`, `no_audio_yet`, `flowing`, or `stalled` |
| **Camera bridge** | `binary_sensor` (connectivity, diagnostic) | the integration service device | **on** while the last `/control/status` poll got an answer out of the bridge |

All four ride one `StreamHealthCoordinator` polling `/control/status` every
`STREAM_HEALTH_POLL_INTERVAL_SECONDS` (30 s). That interval is short where the
TELUS-backed coordinators are deliberately slow, and safely so: the route
answers from an in-memory dict the bridge's camera loops maintain themselves,
entirely over loopback: zero Alarm.com requests per cycle. The coordinator is
shared between `sensor.py` and `binary_sensor.py` through the same lazy
`hass.data` getter pattern as the settings and arming-device coordinators
(`async_get_stream_health_coordinator`, stashed under
`DATA_STREAM_HEALTH_COORDINATOR`): whichever platform sets up first creates it,
and the whole per-entry dict is popped on unload. Per-camera sensors are added
from a coordinator listener (the same pattern as the camera platform), so a
camera the bridge starts reporting later (or a bridge that comes up after HA)
gets its sensors with no restart.

**Stream state** pins the five states the bridge's `run_camera_forever` loop
can report. `no_media` is the one to build an automation on: the camera keeps
negotiating sessions and delivering no frames while another camera streams
through the same bridge, which places the fault at the device (backlog E103;
the bridge's own, opt-in, response is described in
[camera-bridge.md](camera-bridge.md#device-side-escalation-device_kickpy)).
`restart_deferred` means the camera hit the bridge's escape hatch, but
`restart_guard` is holding the process before it exits. The vocabulary is
owned by a separately-deployed bridge, so a state this
build does not know degrades to **unknown** rather than erroring on every
update, with the verbatim value still readable in the `raw_state` attribute.
The supporting numbers ride along as attributes rather than more entities:
`fps` and `hardware_encode` (encoder properties that only ever change on a
publisher rebuild: `fps` is the rate the publisher is currently *declared*
with, which the bridge keeps under review while the stream runs but applies
stepwise, not live measurements worth a recorder series), `measured_fps` (the
rate the camera is actually *delivering*, the bridge's last settled
measurement; a material gap against `fps` is padding or dropping before
ffmpeg complains), `rate_pending` (a confirmed rate change waiting for the
rotation that applies it), `duplicated_frame_warnings` (ffmpeg's own count of
`frames duplicated` stderr warnings, the encoder-side corroboration of a
too-high declaration), `consecutive_failures`, `last_error`, `last_frame_at`,
the device-side escalation's record -- `device_kicks`, `last_device_kick_at`
and `last_device_kick` (`ok: ...`, `failed: ...` or `not sent: ...`, the
bridge's `/control/status` fields of the same names; an automation that
triggers on `last_device_kick` changing is how a kick's outcome reaches a
phone) -- and `raw_state`.

**Dropped frames** counts frames discarded because the consumer fell behind the
decoder: a sustained climb is a quietly-degrading stream that otherwise only
shows as throttled bridge log lines, and `total_increasing` lets an automation
trigger on it. It resets to 0 when the bridge restarts, which the state class
treats as a counter reset rather than a spike. The bridge folds each ~165 s
session's counter into the total as the session **ends**, so the value can lag
the live session's drops by up to one rotation.

**Audio state** answers "is this camera's audio flowing right now, or is it
dead?": the one question the rest of `/control/status` cannot answer, because
the bridge's frame-silence watchdog is video-only: a camera whose audio decoder
has died still reports `state: streaming` with a fresh `last_frame_at` while it
publishes pure silence. Its state is **derived here**, not read from a field:
the integration remembers `decoded_audio_frames` between polls and reports

| State | Meaning |
| --- | --- |
| `not_consuming` | the bridge is not consuming this camera's audio at all (`audio_consumed: false`; both `JANUS_REQUEST_AUDIO` and `JANUS_CONSUME_AUDIO` must name the camera) |
| `no_audio_yet` | audio is being consumed and the counter is still at zero: not one frame has ever decoded |
| `flowing` | the counter moved since the previous poll |
| `stalled` | it did not: audio was flowing and has stopped |
| unknown | no comparison is possible yet: the first poll of a camera that already has frames on the clock, or a bridge too old to report the audio fields |

Why a derived enum rather than a plain `decoded_audio_frames` counter: Home
Assistant has no "this number stopped changing" trigger, so a counter makes the
failure something a human has to notice on a graph, and the failure being
caught is exactly a counter that quietly stops. Comparing across polls turns
*stopped* into a state, which an automation can trigger on. The raw numbers are
not lost; they ride along as attributes: `audio_consumed`,
`decoded_audio_frames`, `decoded_audio_frames_last_poll` (the delta),
`audio_format` (`null` until a frame has genuinely decoded; a value here is
proof audio decoded at least once), `audio_codec` (which decoder those frames
came from, `pcmu` or `opus`, the bridge's per-session verdict on the codec the
camera really sends; `null` until a frame has decoded, and `null` on a bridge
too old to report it, never a fabricated value), `dropped_audio_frames`,
`last_audio_at` (when this poller last saw the counter move; empty until it
does, and reset by a Home Assistant restart), and `audio_dropped` /
`audio_dropped_reason`.

Those last two say **why** audio stopped. The bridge drops a wedged audio pipe
deliberately and keeps publishing video rather than restarting the encoder, so
losing audio never costs the picture, but from the counter's point of view that
is indistinguishable from audio simply going quiet, and both read `stalled`.
`audio_dropped_reason` carries the bridge's own explanation, so the cause does
not require a trip to the container log. Both are `null` on a bridge too old to
report them, which is not the same as `false` and is not rendered as `false`.

Deliberately attributes rather than a fifth enum state: `stalled` is what an
automation should act on either way, and splitting it would break any automation
already keyed on it.

**Every camera gets an Audio state entity, consuming or not.** A camera whose
audio the bridge is not configured to consume (the per-camera
`JANUS_CONSUME_AUDIO` knob, off by default) reads `not_consuming`: a real
answer ("audio is switched off for this camera"), which is what someone asking
"why is there no sound?" needs, and it becomes `flowing` with no Home Assistant
restart when the knobs are turned on for that camera. The
conditional creation the per-camera diagnostics and solar-panel sensors use does
not apply: entity creation is sticky, so an entity that appears and vanishes
with a bridge env var breaks any automation naming it, and a camera with no
audio entity at all reads as "fine", the very gap this closes.

What `flowing` cannot tell you is whether the timeline is **whole**. It compares
a counter against itself, so a stream decoding a few frames a second reads
`flowing` exactly like one decoding the ~50/s that 20 ms audio frames imply.
That difference is audible (fragments of speech separated by silence fill) and
was real on this account, where the audio track advertised as Opus turned out to
carry G.711 mu-law. The `audio_codec` attribute carries the bridge's verdict on
which codec is really arriving; for the discard fraction behind it, read the
process-wide `audio_decoder` counters on
[`/control/status`](control-api.md#get-controlstatus) (which the integration
does not surface), or watch `decoded_audio_frames` move by ~1500 across a 30 s
poll rather than by tens.

Nor whether the audio is on the **published stream** yet. `decoded_audio_frames`
counts what the bridge decodes, and a publisher that came up video-only (which
is what a camera gets until one of its audio frames has actually been decoded)
gains its audio input at the next session rotation, so for up to one rotation
this sensor reads `flowing` while the RTSP stream still carries no audio track.
The bridge's `publisher_audio_format` is the field that distinguishes them; the
integration does not surface it (backlog E82).

Reading the state honestly: `stalled` reflects **one poll window** (30 s).
Session rotation and a reconnect can each span one, so trigger on the state
*persisting*, not on the first sample:

```yaml
automation:
  - alias: Doorbell audio went silent
    trigger:
      - platform: state
        entity_id: sensor.<camera>_audio_state
        to: stalled
        for: "00:05:00"
    action:
      - service: notify.mobile_app_<device>
        data:
          title: Doorbell audio is dead
          message: >-
            Audio stopped at
            {{ state_attr('sensor.<camera>_audio_state', 'last_audio_at') }}
            after
            {{ state_attr('sensor.<camera>_audio_state', 'decoded_audio_frames') }}
            frames (format
            {{ state_attr('sensor.<camera>_audio_state', 'audio_format') }}).
            Video is {{ states('sensor.<camera>_stream_state') }}.
```

Add `no_audio_yet` as a second `to:` (with a longer `for:`) to catch a camera
that comes up consuming audio and never decodes a single frame, the same
condition as `audio_consumed: true` with `audio_format: null` on the raw
endpoint.

A stall is deliberately **not** reported when the coordinator could not reach
the bridge: an unanswered poll leaves the coordinator holding the previous
payload, and comparing that identical data against itself would read as "the
counter did not move". The comparison also treats a counter that went *down* as
a bridge restart (every number in `/control/status` resets with the process),
not a stall. All four ways a false `stalled` could be produced (an unanswered
poll, a failed poll, a counter reset, and the first poll of the entity's life)
are pinned by `tests/test_stream_health_sensors.py`.

**Camera bridge** reports whether the local bridge container is answering its
control API at all: **off** means the container is down, mid-restart, or its
control secret is not on the shared mount yet (that last case reads as
disconnected too). It deliberately breaks the plain coordinator-availability
contract: a coordinator whose poll fails marks its entities unavailable, and
for a connectivity sensor "the bridge is down" **is** the reportable state: an
entity that goes unavailable exactly when it should say "off" can never say
"off" at all. So it stays available once any poll attempt has completed,
successful or not, and is unknown only before the first attempt finishes.
