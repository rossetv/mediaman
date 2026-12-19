"""Metadata clients for Plex, TMDB, and OMDb — library data enrichment and external lookups.

Sub-modules: ``plex`` (PlexClient, library and watch-history fetching),
``_plex_session`` (per-request session helpers), ``tmdb`` (TmdbClient, poster
and movie lookups), ``omdb`` (OmdbClient, additional movie metadata).

Allowed dependencies: ``mediaman.platform.http`` for outbound HTTP;
``mediaman.platform.crypto`` for stored-token decryption; ``mediaman.platform.db`` for settings
reads.

Forbidden patterns: do not import from ``mediaman.web`` or ``mediaman.domain.library.scanner``
— metadata clients are shared across the scanner pipeline and web routes.
"""

from __future__ import annotations
