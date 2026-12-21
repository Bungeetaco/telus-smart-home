# Vendored code: do not edit by hand

Everything in this directory is a copy of the Home Assistant integration
[pyalarmdotcom/alarmdotcom](https://github.com/pyalarmdotcom/alarmdotcom) at `v2026.12.16`
(commit `da82f77c486f18486b8dee3cca1bef6064bda5db`), including its embedded `pyalarmdotcomajax` library. It is
produced by `tools/sync_upstream.py` and checked by `tools/sync_upstream.py --check`.

To change anything here, change the script or add a patch under
`tools/upstream_patches/`, then run the script again.

## Licenses

This directory is third-party code and keeps its own terms, which are not the
terms of the rest of this repository:

- `LICENSE-MIT`: the original integration and library (MIT).
- `LICENSE-HA-ADC`: the current maintainer's notice for the integration (MIT).
- `_telus_pyalarmdotcomajax/LICENSE-upstream`: the library's original notice (MIT).
- `LICENSE-APACHE-2.0`: the parent project distributes its maintained
  contributions under Apache-2.0, subject to the MIT notices above.

## What differs from the parent

The script renames the embedded library from `_pyalarmdotcomajax` to
`_telus_pyalarmdotcomajax`, sets `DOMAIN` in `const.py` to `telus_smarthome_alarmdotcom`, leaves out
`brand/` and `www/`, and applies these patches:

- `tools/upstream_patches/01-telus-signin-classification.patch`
- `tools/upstream_patches/02-websocket-reconnect-floor.patch`
- `tools/upstream_patches/03-websocket-replace-before-close.patch`

Files that differ from the parent's (each Python file among them starts with a
one-line notice saying so):

- `__init__.py`
- `_telus_pyalarmdotcomajax/__init__.py`
- `_telus_pyalarmdotcomajax/access.py`
- `_telus_pyalarmdotcomajax/adc/adc.py`
- `_telus_pyalarmdotcomajax/adc/common.py`
- `_telus_pyalarmdotcomajax/controllers/__init__.py`
- `_telus_pyalarmdotcomajax/controllers/auth.py`
- `_telus_pyalarmdotcomajax/controllers/base.py`
- `_telus_pyalarmdotcomajax/controllers/cameras.py`
- `_telus_pyalarmdotcomajax/controllers/device_catalogs.py`
- `_telus_pyalarmdotcomajax/controllers/garage_doors.py`
- `_telus_pyalarmdotcomajax/controllers/gates.py`
- `_telus_pyalarmdotcomajax/controllers/image_sensors.py`
- `_telus_pyalarmdotcomajax/controllers/lights.py`
- `_telus_pyalarmdotcomajax/controllers/locks.py`
- `_telus_pyalarmdotcomajax/controllers/partitions.py`
- `_telus_pyalarmdotcomajax/controllers/sensors.py`
- `_telus_pyalarmdotcomajax/controllers/systems.py`
- `_telus_pyalarmdotcomajax/controllers/thermostats.py`
- `_telus_pyalarmdotcomajax/controllers/trouble_conditions.py`
- `_telus_pyalarmdotcomajax/controllers/users.py`
- `_telus_pyalarmdotcomajax/controllers/water_meter.py`
- `_telus_pyalarmdotcomajax/controllers/water_sensors.py`
- `_telus_pyalarmdotcomajax/controllers/water_valve.py`
- `_telus_pyalarmdotcomajax/events.py`
- `_telus_pyalarmdotcomajax/exceptions.py`
- `_telus_pyalarmdotcomajax/light_discovery.py`
- `_telus_pyalarmdotcomajax/models/__init__.py`
- `_telus_pyalarmdotcomajax/models/auth.py`
- `_telus_pyalarmdotcomajax/models/base.py`
- `_telus_pyalarmdotcomajax/models/camera.py`
- `_telus_pyalarmdotcomajax/models/device_catalog.py`
- `_telus_pyalarmdotcomajax/models/garage_door.py`
- `_telus_pyalarmdotcomajax/models/gate.py`
- `_telus_pyalarmdotcomajax/models/history_event.py`
- `_telus_pyalarmdotcomajax/models/image_sensor.py`
- `_telus_pyalarmdotcomajax/models/jsonapi/__init__.py`
- `_telus_pyalarmdotcomajax/models/jsonapi/utils.py`
- `_telus_pyalarmdotcomajax/models/light.py`
- `_telus_pyalarmdotcomajax/models/lock.py`
- `_telus_pyalarmdotcomajax/models/partition.py`
- `_telus_pyalarmdotcomajax/models/sensor.py`
- `_telus_pyalarmdotcomajax/models/system.py`
- `_telus_pyalarmdotcomajax/models/thermostat.py`
- `_telus_pyalarmdotcomajax/models/trouble_condition.py`
- `_telus_pyalarmdotcomajax/models/user.py`
- `_telus_pyalarmdotcomajax/models/water_meter.py`
- `_telus_pyalarmdotcomajax/models/water_sensor.py`
- `_telus_pyalarmdotcomajax/models/water_valve.py`
- `_telus_pyalarmdotcomajax/util.py`
- `_telus_pyalarmdotcomajax/websocket/__init__.py`
- `_telus_pyalarmdotcomajax/websocket/client.py`
- `_telus_pyalarmdotcomajax/websocket/messages.py`
- `access_service.py`
- `activity_history.py`
- `alarm_control_panel.py`
- `binary_sensor.py`
- `button.py`
- `camera_api.py`
- `camera_detection.py`
- `climate.py`
- `config_flow.py`
- `const.py`
- `cover.py`
- `entity.py`
- `event.py`
- `hub.py`
- `light.py`
- `lock.py`
- `sensor.py`
- `valve.py`
