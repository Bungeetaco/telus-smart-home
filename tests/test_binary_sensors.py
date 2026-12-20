"""Tests for `binary_sensor.py`'s own entity: the bridge-connectivity sensor
and its deliberate availability contract.

Run from the repository root:

    python3 tests/test_binary_sensors.py

No Home Assistant, no network, no panel: `tests/ha_stubs.py` supplies the
`homeassistant.*` names and the REAL entity code runs.

Why this file exists: CameraBridgeConnectivitySensor deliberately BREAKS the
coordinator availability contract. An entity that goes unavailable exactly when
it should say "off" can never say "off" at all, so it stays available while the
bridge is down and only reads unavailable before the first completed poll
attempt. Restoring the usual contract would make the sensor useless while
looking perfectly healthy.

Pinned here: the connectivity sensor's three-state contract plus its
service-device identity.

Deliberately NOT covered: the alarm zone sensors and their sub-entities. Those
are the vendored platform's (`upstream/binary_sensor.py`); `tests/ha/` covers
how this integration runs that platform.
"""
import asyncio
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import ha_stubs  # noqa: E402

ha_stubs.install()


from custom_components.telus_smarthome_alarmdotcom import binary_sensor  # noqa: E402
from fakes import FakeConfigEntry  # noqa: E402


class FakeStreamHealthCoordinator(ha_stubs.DataUpdateCoordinator):
    """Only the two fields the connectivity sensor reads: the coordinator
    contract fields plus sensor.py's last_poll_ok flag."""

    def __init__(self, last_poll_ok):
        super().__init__(None)
        self.last_poll_ok = last_poll_ok


async def test_connectivity_sensor_reports_a_down_bridge_instead_of_vanishing():
    entry = FakeConfigEntry(entry_id="entryC")

    # Before any poll attempt has completed: nothing to report yet.
    entity = binary_sensor.CameraBridgeConnectivitySensor(
        FakeStreamHealthCoordinator(None), entry)
    assert not entity.available

    # A completed but FAILED poll: the bridge being down IS the reportable
    # state. The plain coordinator contract would mark this unavailable, and
    # an entity that is unavailable exactly when it should say "off" can never
    # say "off" at all.
    coordinator = FakeStreamHealthCoordinator(False)
    coordinator.last_update_success = False
    entity = binary_sensor.CameraBridgeConnectivitySensor(coordinator, entry)
    assert entity.available, (
        "the connectivity sensor went unavailable while the bridge is down -- "
        "the one moment it exists to report")
    assert entity.is_on is False

    entity = binary_sensor.CameraBridgeConnectivitySensor(
        FakeStreamHealthCoordinator(True), entry)
    assert entity.available and entity.is_on is True

    assert entity._attr_unique_id == "entryC_camera_bridge"
    identifiers = entity._attr_device_info["identifiers"]
    assert identifiers == {("telus_smarthome_alarmdotcom", "entryC_integration")}, (
        f"device {identifiers!r}: this reports on the integration's own "
        "plumbing and must join the synthetic Integration service device, not "
        "any TELUS device")


TESTS = (
    test_connectivity_sensor_reports_a_down_bridge_instead_of_vanishing,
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
