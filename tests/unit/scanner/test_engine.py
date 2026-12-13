"""Scan engine tests — split into per-phase modules.

The tests live in:
  - test_engine_fetch.py    (Plex fetch / run_scan / show-level keep / per-library orphan guard)
  - test_engine_decision.py (the deletion executor's pass over due deletions)
  - test_engine_cleanup.py  (orphan guard / concurrent scan guard)
  - test_engine_write.py    (what a scan writes / mid-scan failures)
"""

from __future__ import annotations
