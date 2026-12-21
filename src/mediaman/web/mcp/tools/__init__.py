"""The tools Claude can call; importing a module registers its tools."""

from __future__ import annotations

import importlib

_MODULES = ("discover", "downloads", "library", "tv")


def load_all() -> None:
    """Import every tool module so its ``@tool`` functions are registered."""
    for name in _MODULES:
        importlib.import_module(f"{__name__}.{name}")
