"""Search routes package: the search page, download and TMDB lookups.

A thin aggregator over .page, .download and ._enrichment (shared TMDB
normalisation, download-state annotation and the parallel OMDb ratings fan-out).
"""

from __future__ import annotations

from fastapi import APIRouter

from .download import router as _download_router
from .page import router as _page_router

router = APIRouter()
router.include_router(_page_router)
router.include_router(_download_router)
