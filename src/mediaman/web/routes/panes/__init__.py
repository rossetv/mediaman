"""The panel's panes: each page of the panel is one fragment, at /pane/<name>."""

from __future__ import annotations

from fastapi import APIRouter

from mediaman.web.routes.panes import (
    activity,
    ai,
    connections,
    disk,
    downloads,
    email,
    libraries,
    people,
    profile,
    setup,
    tiles,
    tvs,
)

__all__ = ["router"]

router = APIRouter()
for _pane in (
    activity,
    ai,
    connections,
    disk,
    downloads,
    email,
    libraries,
    people,
    profile,
    setup,
    tiles,
    tvs,
):
    router.include_router(_pane.router)
