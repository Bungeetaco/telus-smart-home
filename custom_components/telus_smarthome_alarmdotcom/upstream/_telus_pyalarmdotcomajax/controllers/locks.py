# Vendored from pyalarmdotcom/alarmdotcom v2026.12.16 and modified by tools/sync_upstream.py (see VENDORED.md). Do not edit by hand.
"""Alarm.com controller for locks."""

import logging
from enum import StrEnum
from types import MappingProxyType

from _telus_pyalarmdotcomajax.adc.util import Param_Id, cli_action
from _telus_pyalarmdotcomajax.controllers.base import BaseController, device_controller
from _telus_pyalarmdotcomajax.exceptions import UnsupportedOperation
from _telus_pyalarmdotcomajax.models.base import ResourceType
from _telus_pyalarmdotcomajax.models.lock import Lock, LockState
from _telus_pyalarmdotcomajax.websocket.client import SupportedResourceEvents
from _telus_pyalarmdotcomajax.websocket.messages import ResourceEventType

log = logging.getLogger(__name__)


class LockCommand(StrEnum):
    """Commands for ADC locks."""

    LOCK = "lock"
    UNLOCK = "unlock"


STATE_COMMAND_MAP = {
    LockState.LOCKED: LockCommand.LOCK,
    LockState.UNLOCKED: LockCommand.UNLOCK,
}


@device_controller(ResourceType.LOCK, Lock)
class LockController(BaseController[Lock]):
    """Controller for locks."""

    _event_state_map = MappingProxyType(
        {
            ResourceEventType.DoorLocked: LockState.LOCKED,
            ResourceEventType.DoorUnlocked: LockState.UNLOCKED,
        }
    )
    _supported_resource_events = SupportedResourceEvents(
        events=[*_event_state_map.keys()]
    )

    @cli_action()
    async def lock(self, id: Param_Id) -> None:
        """Lock a lock."""
        await self.set_state(id, state=LockState.LOCKED)

    @cli_action()
    async def unlock(self, id: Param_Id) -> None:
        """Unlock a lock."""
        await self.set_state(id, state=LockState.UNLOCKED)

    async def set_state(self, id: str, state: LockState) -> None:
        """Change lock state."""
        if not (command := STATE_COMMAND_MAP.get(state)):
            raise UnsupportedOperation(f"State {state} not implemented.")
        await self._send_command(id, command.value)
