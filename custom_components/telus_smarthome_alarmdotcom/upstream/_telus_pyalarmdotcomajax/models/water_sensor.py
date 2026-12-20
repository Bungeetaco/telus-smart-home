# Vendored from pyalarmdotcom/alarmdotcom v2026.12.16 and modified by tools/sync_upstream.py (see VENDORED.md). Do not edit by hand.
"""Alarm.com model for water sensors."""

from dataclasses import dataclass

from _telus_pyalarmdotcomajax.models.base import (
    AdcDeviceResource,
    ResourceType,
)
from _telus_pyalarmdotcomajax.models.sensor import SensorAttributes


@dataclass
class WaterSensor(AdcDeviceResource[SensorAttributes]):
    """Water sensor resource."""

    # Can be active / idle / wet / dry

    resource_type = ResourceType.WATER_SENSOR
    attributes_type = SensorAttributes
