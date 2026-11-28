"""The TV's own app: what it browses, as the person chosen on it, under ``/api/tv/device/app``.

Each route takes the person from `mediaman.web.auth.tv_viewer.device_viewer` and is the twin of a
route on the viewer allowlist, named in ``tv_viewer.VIEWER_TWINS``.
"""

from __future__ import annotations

from fastapi import APIRouter

from mediaman.web.routes.watch.stream_api import _StreamRoute

router = APIRouter(route_class=_StreamRoute)
