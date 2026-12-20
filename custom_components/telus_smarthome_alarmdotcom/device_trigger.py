"""Device triggers: the vendored integration's, re-exported.

Home Assistant looks for an integration's device triggers in
`custom_components/<domain>/device_trigger.py`, so the vendored module has to
be reachable under that name. It offers the scene (paddle press) triggers of
Alarm.com light switches.
"""

from __future__ import annotations

from .upstream.device_trigger import (  # noqa: F401
    TRIGGER_SCHEMA,
    async_attach_trigger,
    async_get_trigger_capabilities,
    async_get_triggers,
)
