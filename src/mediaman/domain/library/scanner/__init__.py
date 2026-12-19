"""Plex library scanner — detects new media, evaluates deletion eligibility, and schedules actions.

Orchestrates the full scan pipeline: ``engine`` drives per-library fetch →
upsert → evaluate → schedule; ``runner`` wraps that in a Plex-client cache and
library-sync helpers; ``scheduler`` registers the weekly APScheduler job.

Allowed dependencies: ``mediaman.platform.db``, ``mediaman.domain.library.metadata``,
``mediaman.domain.acquisition``, ``mediaman.platform.crypto``, ``mediaman.domain.library.scanner.repository``,
``mediaman.domain.mail``, and ``mediaman.domain.ai.picks``.

Forbidden patterns: do not import ``mediaman.web`` from within this package —
the scanner is a background service and must remain independent of the HTTP
layer.
"""

from __future__ import annotations
