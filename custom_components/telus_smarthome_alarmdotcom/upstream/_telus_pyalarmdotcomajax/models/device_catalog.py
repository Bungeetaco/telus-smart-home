# Vendored from pyalarmdotcom/alarmdotcom v2026.12.16 and modified by tools/sync_upstream.py (see VENDORED.md). Do not edit by hand.
"""Alarm.com model for device catalogs."""

from dataclasses import dataclass

from _telus_pyalarmdotcomajax.models.base import (
    AdcResource,
    AdcResourceAttributes,
    ResourceType,
)


@dataclass
class DeviceCatalogAttributes(AdcResourceAttributes):
    """Attributes of alarm system."""


@dataclass
class DeviceCatalog(AdcResource[DeviceCatalogAttributes]):
    """System resource."""

    resource_type = ResourceType.DEVICE_CATALOG
    attributes_type = DeviceCatalogAttributes
