"""Every registered tool has a web twin, and the tool's role matches who may reach that route."""

from __future__ import annotations

import importlib
import pkgutil
import sys

import pytest

import tests.unit.web.mcp as here
from mediaman.web.mcp import registry, tools
from mediaman.web.middleware.viewer_guard import _viewer_may_reach
from tests.unit.web.mcp import twins


def _all_twins() -> dict[str, str]:
    """Merge every ``twins_*.py`` found on disk, so a module added later is covered at once."""
    merged: dict[str, str] = {}
    for info in pkgutil.iter_modules(here.__path__):
        if info.name.startswith("twins_"):
            module = importlib.import_module(f"{here.__name__}.{info.name}")
            overlap = merged.keys() & module.TWINS.keys()
            assert not overlap, f"{info.name} repeats {sorted(overlap)}"
            merged.update(module.TWINS)
    return merged


@pytest.fixture
def registered():
    """The tools every module under ``tools/`` registers, on a fresh registry."""
    for info in pkgutil.iter_modules(tools.__path__):
        name = f"{tools.__name__}.{info.name}"
        # A module already imported by an earlier test registers only when run again.
        if name in sys.modules:
            importlib.reload(sys.modules[name])
        else:
            importlib.import_module(name)
    return registry.TOOLS


def test_the_twins_package_gathers_every_module():
    assert set(twins.TWINS) == set(_all_twins())


def test_every_tool_has_a_twin_row_and_every_row_a_tool(registered):
    twins = _all_twins()
    assert registered
    assert set(registered) == set(twins)
    for name, spec in registered.items():
        assert spec.twin == twins[name], name


def test_a_tool_open_to_any_role_has_a_twin_a_viewer_reaches(registered):
    for name, spec in registered.items():
        if spec.role == "any":
            method, _, path = spec.twin.partition(" ")
            assert _viewer_may_reach(method, path), name


def test_an_admin_tool_has_a_twin_a_viewer_cannot_reach(registered):
    for name, spec in registered.items():
        if spec.role == "admin":
            method, _, path = spec.twin.partition(" ")
            assert not _viewer_may_reach(method, path), name
