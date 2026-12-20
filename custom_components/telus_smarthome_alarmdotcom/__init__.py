"""The TELUS Smart Home integration.

Two halves share one config entry:

- The Alarm.com half (alarm panel, zones, locks, lights, covers, thermostats,
  valves, and the sign-in and websocket behind them) is the parent project's
  integration, vendored unmodified in `upstream/` and driven through
  `hub.TelusHub`.
- The camera-bridge half (cameras, activity and doorbell events, camera
  settings, arming devices, talkdown, clip links, stream health) is this
  fork's own code and talks only to the bridge on loopback.

This module is the entry setup for both. It does NOT call the vendored
`async_setup_entry`: that one also starts things this integration deliberately
leaves off (see `_UPSTREAM_FEATURES_LEFT_OFF`).
"""

from __future__ import annotations

import logging
import re
import secrets
from typing import Any

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .bypass_service import async_register_bypass_service, async_remove_bypass_service
from .camera import CameraBridgeCoordinator
from .clip_view import TelusClipRedirectView
from .const import (
    CONF_CLIP_LINK_SECRET,
    CONF_PROVIDER,
    DATA_ACTIVITY_COORDINATOR,
    DATA_ARMING_DEVICES_COORDINATOR,
    DATA_CAMERA_COORDINATOR,
    DATA_HUB,
    DOMAIN,
    PLATFORMS,
    PROVIDER_TELUS,
    STARTUP_MESSAGE,
)
from .event import ActivityHistoryCoordinator
from .speak_service import async_register_speak_service, async_remove_speak_service
from .unpair_service import async_register_unpair_service, async_remove_unpair_service

LOGGER = logging.getLogger(__name__)

# The config entry schema this integration writes. The major version is the
# vendored integration's own (its migration steps are reused as they are); the
# minor version is this fork's, for what a TELUS entry needs beyond them.
ENTRY_VERSION = 5
ENTRY_MINOR_VERSION = 2

# What the vendored entry setup starts and this one does not, and why. Each is
# code that exists in `upstream/` and is simply never run.
_UPSTREAM_FEATURES_LEFT_OFF = {
    "activity feed poll": (
        "polls the website's activity feed every 15 s; this integration reads the same feed "
        "through the camera bridge, which holds off when TELUS rate-limits"
    ),
    "browser-side cameras": (
        "opens a second live-video consumer on the cameras the bridge already streams, "
        "and registers a dashboard card"
    ),
    "bypass_sensor / unbypass_sensor services": (
        "a second bypass path beside bypass_sensors, without its safety checks"
    ),
    "auto-off and temporary-access services": "not adopted; nothing here depends on them",
}

# Unique ids the previous, library-0.5 generation of this integration wrote and
# the vendored platforms write differently. The vendored code builds a
# sub-entity's id from its display name, the old code from its key.
_UNIQUE_ID_RENAMES = {
    "binary_sensor": (re.compile(r"^(\d+-\d+)_malfunction$"), r"\1_Malfunction"),
    "button": (re.compile(r"^(\d+-\d+)_debug$"), r"\1_Debug"),
}
# Entities of that generation with no successor in the same entity domain: the
# battery state moved to the sensor domain, and the Skybell HD settings were an
# extension of the old library that the vendored one does not have.
_UNIQUE_IDS_WITHOUT_SUCCESSOR = {
    "binary_sensor": re.compile(r"^\d+-\d+_battery$"),
    "number": re.compile(r"^\d+-\d+_led_brightness$"),
    "select": re.compile(r"^\d+-\d+_(indoor_chime|outdoor_chime|motion_sensitivity|led_color)$"),
    "switch": re.compile(r"^\d+-\d+_outdoor_chime_onoff$"),
}


def _import_vendored() -> tuple[Any, Any, Any, Any, Any]:
    """Import the vendored package and everything entry setup takes from it.

    Blocking. Also imports and fences every vendored platform, so that no
    platform's setup has an import left to do in the event loop.
    """
    from . import upstream, upstream_platform
    from .hub import TelusHub
    from .upstream.activity_history import ActivityFeedTracker
    from .upstream.auto_off import AutoOffManager

    import _telus_pyalarmdotcomajax as pyadc

    upstream_platform.preload()
    return upstream, TelusHub, ActivityFeedTracker, AutoOffManager, pyadc


async def async_setup_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """Set up TELUS Smart Home from a config entry."""

    # Imported here, not at module level: the vendored package pulls in the
    # embedded library and most of Home Assistant's platform modules, and the
    # fork's own modules (and their tests) must stay importable without it.
    # In an executor: these imports read about a hundred files, and this
    # coroutine runs in the event loop.
    upstream, TelusHub, ActivityFeedTracker, AutoOffManager, pyadc = await hass.async_add_import_executor_job(
        _import_vendored
    )

    if DOMAIN not in hass.data:
        LOGGER.info(STARTUP_MESSAGE)
    hass.data.setdefault(DOMAIN, {})

    # Per-install secret signing the clip-redirect links (see clip_view.py).
    # Generated once and then persisted in the entry forever -- the
    # signatures live inside already-delivered phone notifications, so a
    # fresh secret would break every clip link older than itself. Done
    # before the hub is initialised: the hub registers an update listener
    # that reloads the entry on ANY entry update, and this write must not
    # be the thing that triggers it.
    if CONF_CLIP_LINK_SECRET not in config_entry.data:
        hass.config_entries.async_update_entry(
            config_entry,
            data={**config_entry.data, CONF_CLIP_LINK_SECRET: secrets.token_hex(32)},
        )

    # Views can't be unregistered, so this is once per HA run (not per entry
    # setup -- reloads land here again). The view looks its secrets up from
    # the live config entries on every request, so re-registration would add
    # nothing and aiohttp raises on duplicate routes.
    if not hass.data[DOMAIN].get("clip_view_registered"):
        hass.http.register_view(TelusClipRedirectView(hass))
        hass.data[DOMAIN]["clip_view_registered"] = True

    # Loaded before the hub signs in so that nothing between a successful
    # sign-in and the platform forward below can fail on local storage.
    auto_off_manager = AutoOffManager(hass, config_entry.entry_id)
    await auto_off_manager.async_load()

    hub = TelusHub(hass, config_entry)

    # hub.initialize() already maps the library's errors to Home Assistant's
    # (bad credentials -> reauth, anything else -> retry). The two clauses here
    # catch what could only reach this far if a vendored release stopped doing
    # so: a login failure must never surface as a generic setup error, which
    # Home Assistant neither retries nor offers reauth for.
    try:
        await hub.initialize()
    except (ConfigEntryAuthFailed, ConfigEntryNotReady):
        raise
    except pyadc.AuthenticationException as ex:
        raise ConfigEntryAuthFailed from ex
    except (TimeoutError, pyadc.AlarmdotcomException, aiohttp.ClientError) as ex:
        raise ConfigEntryNotReady from ex

    try:
        # Constructed and never started: the vendored lock and sensor platforms
        # take the tracker as an argument, and an unstarted one makes no request.
        activity_feed_tracker = ActivityFeedTracker(hub)

        config_entry.runtime_data = upstream.AlarmEntryData(
            hub=hub,
            auto_off_manager=auto_off_manager,
            camera_session=None,
            activity_feed_tracker=activity_feed_tracker,
        )

        # Camera list coordinator: created here (not inside camera.py) and
        # refreshed before platforms are forwarded, so it exists in hass.data
        # for both camera.py and event.py regardless of which one HA's
        # concurrent platform forwarding happens to set up first.
        camera_coordinator = CameraBridgeCoordinator(hass, config_entry)
        # Deliberately async_refresh(), not async_config_entry_first_refresh():
        # the latter raises ConfigEntryNotReady on failure, which would fail
        # the *entire* config entry (alarm panel, lock, every other platform)
        # just because the independently-deployed camera-bridge container
        # happens to be briefly unreachable at HA startup. async_refresh()
        # instead logs and leaves coordinator.data empty; camera/event entities
        # simply appear on a later poll once the bridge responds.
        await camera_coordinator.async_refresh()

        # Same reasoning as camera_coordinator above -- created here (not inside
        # event.py) and shared via hass.data so sensor.py's activity-feed sensor
        # can read the exact same data event.py's TelusActivityEvent already
        # polls, instead of each platform hitting the bridge independently.
        activity_coordinator = ActivityHistoryCoordinator(hass, config_entry)
        await activity_coordinator.async_refresh()

        hass.data[DOMAIN][config_entry.entry_id] = {
            DATA_HUB: hub,
            DATA_CAMERA_COORDINATOR: camera_coordinator,
            DATA_ACTIVITY_COORDINATOR: activity_coordinator,
        }

        # Register the devices other devices link to BEFORE the platforms are
        # set up. Links are by registry id (`via_device_id`), looked up scoped
        # to this entry when an entity is built; the platforms are set up
        # concurrently, so without this the first platform's entities would
        # find no partition device and come up unlinked. Only the identifier
        # and the name are given: the vendored platforms fill in the rest from
        # the resource, and a value set here would be overwritten or fight them.
        device_registry = dr.async_get(hass)
        for partition in hub.api.partitions:
            device_registry.async_get_or_create(
                config_entry_id=config_entry.entry_id,
                identifiers={(DOMAIN, partition.id)},
                name=partition.name,
            )
        device_registry.async_get_or_create(
            config_entry_id=config_entry.entry_id,
            identifiers={(DOMAIN, f"{config_entry.entry_id}_integration")},
            name="TELUS Smart Home Integration",
            manufacturer="TELUS",
            entry_type=dr.DeviceEntryType.SERVICE,
        )

        await hass.config_entries.async_forward_entry_setups(config_entry, PLATFORMS)
    except BaseException:
        # Nothing was forwarded, or forwarding itself failed: release the
        # session, the websocket, the refresh timer and the update listener the
        # hub holds, or each failed setup would leave a live one behind.
        hass.data[DOMAIN].pop(config_entry.entry_id, None)
        await hub.async_shutdown()
        raise

    # The fork's own services. Once per HA run and guarded by has_service inside
    # each -- reloads land here again but re-registration is a no-op. The bypass
    # service is a MANUAL action only and is deliberately not wired into the arm
    # path (see bypass_service.py).
    async_register_speak_service(hass)
    async_register_bypass_service(hass)
    async_register_unpair_service(hass)

    @callback
    def handle_debug_request_event(event: Event) -> None:
        """Answer a press of a device's Debug button.

        The vendored button fires this event with the resource id. The
        resource's JSON can carry account details, so only its presence is
        logged, as in the vendored handler this replaces.
        """
        resource_id = str(event.data.get("resource_id"))
        resource = hub.api.resources.get(resource_id)
        if resource is None:
            LOGGER.warning("ALARM.COM DEBUG DATA FOR %s: No such device.", resource_id.upper())
            return
        LOGGER.warning(
            "ALARM.COM DEBUG DATA FOR %s: resource present (payload omitted for security)",
            str(getattr(resource, "name", resource_id)).upper(),
        )

    config_entry.async_on_unload(
        hass.bus.async_listen(upstream.DEBUG_REQ_EVENT, handle_debug_request_event)
    )

    LOGGER.debug(
        "Vendored features not started: %s",
        "; ".join(f"{name} ({why})" for name, why in _UPSTREAM_FEATURES_LEFT_OFF.items()),
    )
    return True


async def async_migrate_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """Bring an older entry to the schema this version writes.

    Two layers. The vendored integration's own steps take the entry to its
    current major version; they are the same steps this fork carried up to
    version 4, plus the parent's later ones. On top of that, one fork step
    (minor version 2) does what an entry made by the library-0.5 generation of
    this integration needs and the parent has no reason to do.
    """
    if config_entry.version > ENTRY_VERSION:
        # Written by a newer release. Refuse, so the entry is not loaded with
        # a schema this code does not know; Home Assistant keeps it untouched.
        LOGGER.error(
            "Config entry is version %s.%s, newer than this release understands (%s.%s).",
            config_entry.version, config_entry.minor_version, ENTRY_VERSION, ENTRY_MINOR_VERSION,
        )
        return False

    upstream = (await hass.async_add_import_executor_job(_import_vendored))[0]

    if config_entry.version < ENTRY_VERSION:
        if not await upstream.async_migrate_entry(hass, config_entry):
            return False
        if config_entry.version != ENTRY_VERSION:
            LOGGER.error(
                "The vendored migration stopped at version %s, expected %s.",
                config_entry.version, ENTRY_VERSION,
            )
            return False

    if config_entry.minor_version < ENTRY_MINOR_VERSION:
        _async_migrate_registry(hass, config_entry)
        hass.config_entries.async_update_entry(
            config_entry,
            # Every entry of this integration is a TELUS account. Without the
            # key the vendored hub signs in to Alarm.com itself, with TELUS
            # credentials.
            data={**config_entry.data, CONF_PROVIDER: PROVIDER_TELUS},
            minor_version=ENTRY_MINOR_VERSION,
        )
        LOGGER.info("Migration to version %s.%s successful", ENTRY_VERSION, ENTRY_MINOR_VERSION)

    return True


@callback
def _async_migrate_registry(hass: HomeAssistant, config_entry: ConfigEntry) -> None:
    """Carry the old generation's entities over to the ids the vendored code uses.

    Runs in the entry migration, which Home Assistant finishes before it sets up
    any platform: an entity whose id still had the old spelling when its
    platform came up would be created a second time under the new one, and the
    original, with its history and its place in dashboards, left behind dead.
    """
    registry = er.async_get(hass)
    for entry in er.async_entries_for_config_entry(registry, config_entry.entry_id):
        if entry.platform != DOMAIN:
            continue

        if (rename := _UNIQUE_ID_RENAMES.get(entry.domain)) is not None:
            pattern, replacement = rename
            new_unique_id = pattern.sub(replacement, entry.unique_id)
            if new_unique_id != entry.unique_id:
                if registry.async_get_entity_id(entry.domain, DOMAIN, new_unique_id) is not None:
                    LOGGER.warning(
                        "Not renaming %s: an entity with the new unique id already exists.", entry.entity_id
                    )
                else:
                    registry.async_update_entity(entry.entity_id, new_unique_id=new_unique_id)
                continue

        pattern = _UNIQUE_IDS_WITHOUT_SUCCESSOR.get(entry.domain)
        if pattern is not None and pattern.match(entry.unique_id):
            LOGGER.info("Removing %s: this release has no entity that replaces it.", entry.entity_id)
            registry.async_remove(entry.entity_id)


async def async_remove_config_entry_device(
    hass: HomeAssistant, config_entry: ConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Whether the device page's Delete button may remove this device.

    Home Assistant only offers the button when the integration implements this
    hook; without it the UI answers "Config entry does not support device
    removal", which is what left a retired bridge-served doorbell -- every
    entity unavailable, nothing reporting it any more -- undeletable.

    The answer is yes only when NOTHING in the loaded entry still reports the
    device: not the library (any resource, the system itself), not the
    bridge's camera list, not the paired-phone coordinator, and never this
    fork's own service and activity devices. Any device still reported would be
    recreated by its platform on the next update, so the delete would only
    churn the registry. A device none of whose identifiers are ours is not ours
    to keep, and an entry that is not loaded protects nothing (the UI never
    asks in that state; the hook must still not raise).
    """
    data = (hass.data.get(DOMAIN) or {}).get(config_entry.entry_id)
    if not data:
        return True

    present: set[str] = {
        f"{config_entry.entry_id}_integration",
        f"{config_entry.entry_id}_activity",
    }
    api = getattr(data.get(DATA_HUB), "api", None)
    if api is not None:
        present.update(str(key) for key in api.resources)
        try:
            present.add(str(api.active_system.id))
        except Exception:  # no active system: nothing more to protect
            pass
    for coordinator_key in (DATA_CAMERA_COORDINATOR, DATA_ARMING_DEVICES_COORDINATOR):
        coordinator = data.get(coordinator_key)
        present.update(str(key) for key in (getattr(coordinator, "data", None) or {}))

    return not any(
        identifier_domain == DOMAIN and identifier_id is not None and str(identifier_id) in present
        for identifier_domain, identifier_id in device_entry.identifiers
    )


async def async_unload_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """Unload a config entry."""

    data = hass.data[DOMAIN].pop(config_entry.entry_id)
    hub = data[DATA_HUB]

    await config_entry.runtime_data.auto_off_manager.async_unload()

    # The vendored close(): stops the reconnect task, the refresh timer and the
    # update listener, closes the session, then unloads every platform in the
    # list hub.py made this integration's own.
    unload_ok: bool = await hub.close()
    if unload_ok:
        LOGGER.debug("%s: Unloaded TELUS Smart Home config entry.", __name__)

    # Remove the shared services once no config entries remain.
    # "clip_view_registered" is a per-HA-run sentinel, not an entry, so exclude it
    # when deciding whether this was the last entry.
    remaining_entries = [key for key in hass.data.get(DOMAIN, {}) if key != "clip_view_registered"]
    if not remaining_entries:
        async_remove_speak_service(hass)
        async_remove_bypass_service(hass)
        async_remove_unpair_service(hass)

    return unload_ok
