# Vendored from pyalarmdotcom/alarmdotcom v2026.12.16 and modified by tools/sync_upstream.py (see VENDORED.md). Do not edit by hand.
"""Alarm.com controller for trouble conditions."""

from _telus_pyalarmdotcomajax.controllers.base import BaseController
from _telus_pyalarmdotcomajax.models.base import ResourceType
from _telus_pyalarmdotcomajax.models.trouble_condition import TroubleCondition

from .base import device_controller


@device_controller(ResourceType.TROUBLE_CONDITION, TroubleCondition)
class TroubleConditionController(BaseController[TroubleCondition]):
    """Controller for trouble conditions."""

    # Trouble records describe the current conditions, rather than permanent devices.
    # IDs can change between successful responses. Keeping an absent record for three
    # polls leaves cleared conditions active and counts replacements more than once.
    # Failed requests never reach reconciliation, so they still preserve known state.
    _missing_refreshes_before_removal = 1
