"""Run a vendored platform inside this integration.

Home Assistant loads a platform from `custom_components/<domain>/<platform>.py`,
so each platform file here is the fork's. Those that have an Alarm.com half
hand it to the vendored platform of the same name through this module, then
add the fork's own entities themselves.

Two things are done to a vendored platform before it runs, both without
editing it.

**Its orphan cleanup is turned off.** Every vendored platform ends by removing
each registry entity of the config entry, in its entity domain, that it did
not itself just create. It has no way to know about entities another module
registered under the same entry: on an install with the camera bridge that is
the bridge connectivity sensor, the auth-health, activity and talkdown
sensors, every stream-health and camera diagnostic sensor, and the siren
buttons, each of which would be deleted at every setup and reload and
re-created moments later (or, for the ones discovered after setup, deleted and
left gone until the next discovery). The cleanup is replaced by one that does
nothing. Removing a device Alarm.com no longer lists is not lost: the vendored
hub does that as it happens, from the library's own delete event, and each
vendored entity removes itself when its resource disappears.

**Some of its entities are not added.** A few vendored entities report on a
vendored feature this integration does not run (see `__init__.py`), and would
sit permanently empty.

Both are guarded: a vendored release that renames the cleanup function or one
of the skipped classes makes setup raise, instead of quietly restoring the
behaviour this module exists to prevent.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Iterable
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

LOGGER = logging.getLogger(__name__)

_CLEANUP_NAME = "cleanup_orphaned_entities_and_devices"

# Vendored platforms known to call the cleanup. Listed so that a platform that
# starts calling it under another name is noticed (its module would no longer
# have the attribute, and the check below would raise for it).
PLATFORMS_WITH_CLEANUP = frozenset(
    {"alarm_control_panel", "binary_sensor", "button", "climate", "cover", "light", "lock", "sensor", "valve"}
)

# Every platform with a vendored half. Entry setup imports and fences all of
# them in one executor job before any platform is set up (`preload`): importing
# a module is blocking work, and a platform's setup runs in the event loop.
VENDORED_PLATFORMS = (
    "alarm_control_panel",
    "binary_sensor",
    "button",
    "climate",
    "cover",
    "event",
    "light",
    "lock",
    "sensor",
    "valve",
)

# Vendored entity classes that are not added, by platform. Each reports on a
# vendored feature that is constructed here but never started.
SKIPPED_ENTITY_CLASSES: dict[str, frozenset[str]] = {
    "sensor": frozenset(
        {
            "AdcRecentActivitySensor",  # fed by the vendored activity poll
            "AdcActiveAutoOffTimersSensor",  # fed by the vendored auto-off services
        }
    ),
}


async def _cleanup_disabled(*args: Any, **kwargs: Any) -> None:
    """Stand in for the vendored orphan cleanup. Removes nothing."""


def prepare(platform: str) -> Any:
    """Import a vendored platform module and fence it. Idempotent."""
    # The absolute name, so that Home Assistant's check for imports made in the
    # event loop recognises a module `preload` has already imported.
    module = importlib.import_module(f"{__package__}.upstream.{platform}")

    if platform in PLATFORMS_WITH_CLEANUP:
        if not hasattr(module, _CLEANUP_NAME):
            raise RuntimeError(
                f"upstream.{platform} no longer has {_CLEANUP_NAME}; find what replaced it before "
                "running this platform, or it will delete the fork's own entities."
            )
        setattr(module, _CLEANUP_NAME, _cleanup_disabled)

    for class_name in SKIPPED_ENTITY_CLASSES.get(platform, ()):
        if not hasattr(module, class_name):
            raise RuntimeError(f"upstream.{platform} no longer has {class_name}; update SKIPPED_ENTITY_CLASSES.")

    return module


def preload() -> None:
    """Import and fence every vendored platform. Blocking: run in an executor."""
    for platform in VENDORED_PLATFORMS:
        prepare(platform)


async def async_setup_upstream_platform(
    platform: str,
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the vendored half of ``platform`` for this entry."""
    module = prepare(platform)
    skipped = SKIPPED_ENTITY_CLASSES.get(platform, frozenset())

    if not skipped:
        await module.async_setup_entry(hass, config_entry, async_add_entities)
        return

    def _add_kept(new_entities: Iterable[Any], *args: Any, **kwargs: Any) -> None:
        async_add_entities(
            [entity for entity in new_entities if type(entity).__name__ not in skipped], *args, **kwargs
        )

    await module.async_setup_entry(hass, config_entry, _add_kept)
