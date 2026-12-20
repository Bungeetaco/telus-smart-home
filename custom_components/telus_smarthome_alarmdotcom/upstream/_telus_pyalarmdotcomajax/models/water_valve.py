# Vendored from pyalarmdotcom/alarmdotcom v2026.12.16 and modified by tools/sync_upstream.py (see VENDORED.md). Do not edit by hand.
"""Alarm.com model for WaterValves."""

from dataclasses import dataclass
from enum import Enum

from _telus_pyalarmdotcomajax.models.base import (
    AdcDeviceResource,
    BaseManagedDeviceAttributes,
    ResourceType,
)


class WaterValveState(Enum):
    """Enum of water valve states."""

    UNKNOWN = 0
    CLOSED = 1
    OPEN = 2


@dataclass(kw_only=True)
class WaterValveAttributes(BaseManagedDeviceAttributes[WaterValveState]):
    """Attributes of a water valve."""


@dataclass
class WaterValve(AdcDeviceResource[WaterValveAttributes]):
    """WaterValve resource."""

    resource_type = ResourceType.WATER_VALVE
    attributes_type = WaterValveAttributes
