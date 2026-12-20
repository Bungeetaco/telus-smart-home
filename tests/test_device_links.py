"""Tests for the device-registry link a paired phone's device carries
(`arming_devices_coordinator.py`'s service-device link).

Run from the repository root:

    python3 tests/test_device_links.py

No Home Assistant, no network, no account: `tests/ha_stubs.py` supplies the
`homeassistant.*` names, `tests/fakes.py` the hass and device-registry fakes,
and the REAL code builds its `DeviceInfo`.

Why this file exists: a device's link to the device "behind" it (every paired
phone behind the integration service device) is `via_device_id`, a registry id
resolved when the entity is built. Upstream deprecated the identifier-tuple
form (`via_device`) because identifiers are only unique per config entry, and
refuses it from Home Assistant 2027.8. Nothing about a wrong link errors: a
device that resolves no id simply shows no "connected via" on its page, and a
lookup that raises takes the whole platform down at setup.

Pinned here: that a paired phone's `DeviceInfo` carries `via_device_id` (the
service device's registry id) and never the deprecated identifier form, and
that a phone whose service device has no registry entry comes up UNLINKED
rather than failing to build.

The link from a sensor or lock to its partition is the vendored entity base's
(`upstream/entity.py`), which resolves it the same way.
"""
import asyncio
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import ha_stubs  # noqa: E402

ha_stubs.install()

from fakes import FakeConfigEntry, FakeDeviceEntry, FakeDeviceRegistry, FakeHass  # noqa: E402

from custom_components.telus_smarthome_alarmdotcom import arming_devices_coordinator as adc  # noqa: E402
from custom_components.telus_smarthome_alarmdotcom.const import DOMAIN  # noqa: E402


async def test_arming_device_links_to_the_service_device_by_registry_id():
    entry = FakeConfigEntry(entry_id="entryA")
    hass = FakeHass()
    service = FakeDeviceEntry("service-dev", {(DOMAIN, "entryA_integration")}, {"entryA"})
    hass.data["device_registry"] = FakeDeviceRegistry([service])
    coordinator = adc.ArmingDevicesCoordinator(hass, entry)
    coordinator.data = {"ad42": {"id": "ad42", "description": "Dad's iPhone"}}

    info = adc.arming_device_device_info(entry, coordinator, "ad42")
    assert info.get("via_device_id") == "service-dev", f"device_info {dict(info)!r}"
    assert "via_device" not in info
    assert info["identifiers"] == {(DOMAIN, "ad42")}
    assert info["name"] == "Dad's iPhone"

    # Service device not registered (it always is -- setup registers it before
    # the platforms -- but the defensive path is an unlinked phone, not a
    # select/switch platform that fails to set up).
    hass.data["device_registry"] = FakeDeviceRegistry([])
    info = adc.arming_device_device_info(entry, coordinator, "ad42")
    assert "via_device_id" not in info and "via_device" not in info, f"device_info {dict(info)!r}"
    assert info["name"] == "Dad's iPhone"


TESTS = (
    test_arming_device_links_to_the_service_device_by_registry_id,
)


async def main():
    failures = 0
    for test in TESTS:
        try:
            await test()
            print(f"  ok   {test.__name__}")
        except AssertionError as exc:
            print(f"  FAIL {test.__name__}: {exc}")
            failures += 1
        except Exception as exc:  # noqa: BLE001
            print(f"  ERROR {test.__name__}: {exc!r}")
            failures += 1
    print("\nRESULT:", "PASS" if not failures else f"FAIL ({failures})")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
