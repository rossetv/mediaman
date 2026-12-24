"""Database package — schema and connection management.

Owns the sqlite3 connection lifecycle, WAL configuration, and full
schema DDL (applied idempotently via ``CREATE … IF NOT EXISTS`` in
mediaman.platform.db.schema_definition).  This package holds the exclusive
``sqlite3.connect`` monopoly — no other package opens raw connections.

Allowed dependencies: stdlib sqlite3, mediaman.shared (time and
audit helpers).  Forbidden: no business logic, no domain-table queries beyond
job-run bookkeeping, and mediaman.platform.db must never import from
mediaman.platform.crypto (crypto depends on db, not the reverse).
"""

from __future__ import annotations

from .connection import (
    close_db,
    close_open_scan_runs,
    finish_scan_run,
    get_db,
    init_db,
    is_scan_running,
    note_in_passing,
    open_thread_connection,
    release_scan_run,
    reset_connection,
    set_connection,
    start_scan_run,
    write_transaction,
)

__all__ = [
    "close_db",
    "close_open_scan_runs",
    "finish_scan_run",
    "get_db",
    "init_db",
    "is_scan_running",
    "note_in_passing",
    "open_thread_connection",
    "release_scan_run",
    "reset_connection",
    "set_connection",
    "start_scan_run",
    "write_transaction",
]
