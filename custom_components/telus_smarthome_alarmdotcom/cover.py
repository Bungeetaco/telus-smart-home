"""Alarm.com garage doors and gates: the vendored platform, run by this integration.

This integration adds nothing of its own on this platform. The entities, their
state handling and their commands are `upstream/cover.py`.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .upstream_platform import async_setup_upstream_platform


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the platform from the vendored integration."""
    await async_setup_upstream_platform("cover", hass, config_entry, async_add_entities)
