"""Search routes package: TMDB-backed search, discover and download.

A thin aggregator over .page, .detail, .download and ._enrichment (shared TMDB
normalisation, download-state annotation and the parallel OMDb ratings fan-out).
"""

from __future__ import annotations

from fastapi import APIRouter

from .detail import router as _detail_router
from .download import router as _download_router
from .page import router as _page_router

router = APIRouter()
router.include_router(_page_router)
router.include_router(_detail_router)
router.include_router(_download_router)
