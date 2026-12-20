# Vendored from pyalarmdotcom/alarmdotcom v2026.12.16 and modified by tools/sync_upstream.py (see VENDORED.md). Do not edit by hand.
"""Alarm.com controller for WaterMeters."""

from _telus_pyalarmdotcomajax.controllers.base import BaseController, device_controller
from _telus_pyalarmdotcomajax.models.base import ResourceType
from _telus_pyalarmdotcomajax.models.water_meter import WaterMeter
from _telus_pyalarmdotcomajax.websocket.client import WebSocketState


@device_controller(ResourceType.WATER_METER, WaterMeter)
class WaterMeterController(BaseController[WaterMeter]):
    """Controller for water meters."""

    _refresh_connection_states = frozenset({WebSocketState.CONNECTED, WebSocketState.RECONNECTED})
