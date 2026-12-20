"""How the vendored platforms are run: with their orphan cleanup disabled.

Why this exists: every vendored device platform ends its setup by deleting each
registry entity of this config entry, in its domain, whose unique id the
library does not report. In this integration the same entry also owns the
camera bridge's entities, which the library has never heard of. Run unfenced,
the cleanup deletes them on every start.
"""

from __future__ import annotations

import pathlib
import re
import types
from unittest.mock import AsyncMock

import pytest

from custom_components.telus_smarthome_alarmdotcom import upstream_platform
from custom_components.telus_smarthome_alarmdotcom.const import PLATFORMS

UPSTREAM = pathlib.Path(upstream_platform.__file__).parent / "upstream"
CLEANUP = "cleanup_orphaned_entities_and_devices"

# Platforms that are this fork's alone; there is no vendored half to run.
FORK_ONLY = {"camera", "number", "select", "switch"}


def test_every_vendored_module_that_runs_the_cleanup_is_fenced() -> None:
    callers = {
        path.stem
        for path in UPSTREAM.glob("*.py")
        if re.search(rf"await\s+{CLEANUP}\(", path.read_text())
    }
    assert callers, "the vendored cleanup was renamed; find what replaced it"
    assert callers == set(upstream_platform.PLATFORMS_WITH_CLEANUP)


def test_every_platform_runs_its_vendored_half_or_is_known_not_to() -> None:
    integration = UPSTREAM.parent
    for platform in PLATFORMS:
        source = (integration / f"{platform}.py").read_text()
        runs_vendored = f'async_setup_upstream_platform("{platform}"' in source
        assert runs_vendored != (platform in FORK_ONLY), platform
    # What entry setup imports ahead of the platforms is exactly that set.
    assert set(upstream_platform.VENDORED_PLATFORMS) == {str(p) for p in PLATFORMS} - FORK_ONLY


def test_vendored_modules_are_imported_by_their_absolute_name(monkeypatch) -> None:
    """Home Assistant only recognises an already-imported module by its full
    name; a relative one is reported as a blocking import in the event loop."""
    names: list[tuple] = []

    def record(name, package=None):
        names.append((name, package))
        return types.SimpleNamespace(**{CLEANUP: AsyncMock()})

    monkeypatch.setattr(upstream_platform.importlib, "import_module", record)

    upstream_platform.prepare("lock")

    assert names == [("custom_components.telus_smarthome_alarmdotcom.upstream.lock", None)]


@pytest.mark.parametrize("platform", sorted(upstream_platform.PLATFORMS_WITH_CLEANUP))
def test_prepare_replaces_the_cleanup_with_one_that_removes_nothing(platform: str) -> None:
    module = upstream_platform.prepare(platform)

    assert getattr(module, CLEANUP) is upstream_platform._cleanup_disabled


async def test_the_replacement_touches_nothing() -> None:
    hass = object()  # any attribute access on it would raise
    assert await upstream_platform._cleanup_disabled(hass, "entry", "lock", {"1"}, {"1"}) is None


def test_prepare_refuses_a_platform_whose_cleanup_went_missing(monkeypatch) -> None:
    bare = types.ModuleType("bare")
    monkeypatch.setattr(upstream_platform.importlib, "import_module", lambda name, package=None: bare)

    with pytest.raises(RuntimeError, match=CLEANUP):
        upstream_platform.prepare("lock")


def test_prepare_refuses_a_platform_whose_skipped_class_went_missing(monkeypatch) -> None:
    bare = types.ModuleType("bare")
    setattr(bare, CLEANUP, AsyncMock())
    monkeypatch.setattr(upstream_platform.importlib, "import_module", lambda name, package=None: bare)

    with pytest.raises(RuntimeError, match="SKIPPED_ENTITY_CLASSES"):
        upstream_platform.prepare("sensor")


async def test_entities_of_features_left_off_are_not_added(monkeypatch) -> None:
    class AdcRecentActivitySensor:
        pass

    class AdcActiveAutoOffTimersSensor:
        pass

    class AdcBatterySensor:
        pass

    kept = AdcBatterySensor()

    async def vendored_setup(hass, config_entry, async_add_entities):
        async_add_entities([AdcRecentActivitySensor(), kept, AdcActiveAutoOffTimersSensor()])
        async_add_entities([AdcRecentActivitySensor()], True)

    module = types.SimpleNamespace(async_setup_entry=vendored_setup)
    monkeypatch.setattr(upstream_platform, "prepare", lambda platform: module)
    added: list = []

    await upstream_platform.async_setup_upstream_platform(
        "sensor", None, None, lambda entities, *args: added.append((list(entities), args))
    )

    assert added == [([kept], ()), ([], (True,))]


async def test_a_platform_with_nothing_to_skip_gets_the_real_callback(monkeypatch) -> None:
    received = []

    async def vendored_setup(hass, config_entry, async_add_entities):
        received.append(async_add_entities)

    monkeypatch.setattr(upstream_platform, "prepare", lambda platform: types.SimpleNamespace(async_setup_entry=vendored_setup))
    add = lambda entities: None  # noqa: E731

    await upstream_platform.async_setup_upstream_platform("lock", None, None, add)

    assert received == [add]
