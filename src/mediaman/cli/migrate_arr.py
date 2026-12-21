"""``mediaman-migrate-arr``: copy a Sonarr and Radarr library into mediaman's own.

Run it as a dry run first: it reads the apps, tries the whole move on a temporary copy of
the database, and prints what would happen. ``--apply`` does it
for real, committing in short steps so mediaman keeps working meanwhile: the
configuration, then the titles a few at a time. Each title goes in whole, with
its blocklist entries, and a title already adopted is skipped, so a run that stops
part-way can simply be run again. Both apps are only ever read with GET.

The API keys come from ``MEDIAMAN_MIGRATE_SONARR_KEY`` and
``MEDIAMAN_MIGRATE_RADARR_KEY``, or from the files named by ``--sonarr-key-file``
and ``--radarr-key-file``. They are never stored or printed.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import sqlite3
import sys
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import NoReturn

from mediaman.config import ConfigError, load_config
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.engine.migrate.arr_read import ArrReader, ArrReadError
from mediaman.domain.engine.migrate.report import MigrationReport
from mediaman.domain.engine.migrate.service import (
    KEPT,
    MissingRootsError,
    NoRoomForCopy,
    SchemaTooOld,
    compare_numbering_safely,
    dry_run_copy,
    no_pause,
    read_arrs,
    run_adopters,
    tmdb_client,
)
from mediaman.platform.db import init_db, write_transaction
from mediaman.platform.db.connection import SchemaTooOldError
from mediaman.platform.db.engine_schema import EngineSchemaChangedError
from mediaman.shared.audit import security_event_or_raise

_KEY_ENV = {"Sonarr": "MEDIAMAN_MIGRATE_SONARR_KEY", "Radarr": "MEDIAMAN_MIGRATE_RADARR_KEY"}


def _fail(message: str) -> NoReturn:
    print(f"Error: {message}", file=sys.stderr)
    sys.exit(1)


def _read_key(label: str, key_file: str | None) -> str:
    if key_file:
        try:
            key = Path(key_file).read_text().strip()
        except OSError as exc:
            _fail(f"the {label} key file could not be read ({type(exc).__name__}).")
    else:
        key = os.environ.get(_KEY_ENV[label], "").strip()
    if not key:
        _fail(f"no {label} API key. Set {_KEY_ENV[label]} or give --{label.lower()}-key-file.")
    return key


def _reader(label: str, url: str | None, key_file: str | None) -> ArrReader | None:
    if not url:
        return None
    try:
        return ArrReader(label, url, _read_key(label, key_file))
    except ArrReadError as exc:
        _fail(str(exc))


@contextlib.contextmanager
def _open(db_path: Path, *, apply: bool) -> Iterator[sqlite3.Connection]:
    """The database to work on: the real one to apply to, else a temporary copy that is
    deleted afterwards, whatever happens, and the real file is never written."""
    with contextlib.ExitStack() as stack:
        try:
            if apply:
                conn = stack.enter_context(contextlib.closing(init_db(str(db_path))))
            else:
                conn = stack.enter_context(dry_run_copy(db_path, upgrade=True))
        except (SchemaTooOld, SchemaTooOldError, EngineSchemaChangedError) as exc:
            _fail(str(exc))
        except NoRoomForCopy as exc:
            _fail(
                "there is not enough free space beside the database for a dry run's copy of it "
                f"({exc.free_mib} MiB free, {exc.needed_mib} MiB needed)."
            )
        except sqlite3.Error as exc:
            _fail(f"the database at {db_path} could not be opened ({exc}).")
        yield conn


def _report_path(given: str | None, data_dir: str) -> Path:
    if given:
        return Path(given)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return Path(data_dir) / f"migrate-arr-report-{stamp}.txt"


def _write_report(report: MigrationReport, path: Path) -> None:
    try:
        path.write_text(report.render(full=True) + "\n")
    except OSError as exc:
        print(f"The full report could not be written to {path} ({exc}).", file=sys.stderr)
        return
    print(f"Full report: {path}")


def migrate_arr_cli() -> None:
    """CLI entry point. Exits 1 on bad input or any failure, saying what was kept."""
    parser = argparse.ArgumentParser(
        description=(
            "Copy a Sonarr and Radarr library into mediaman. Without --apply it only "
            "reports what would be done and changes nothing."
        )
    )
    parser.add_argument("--sonarr-url", help="Sonarr's address, e.g. http://sonarr:8989")
    parser.add_argument("--radarr-url", help="Radarr's address, e.g. http://radarr:7878")
    parser.add_argument("--sonarr-key-file", help="a file holding Sonarr's API key")
    parser.add_argument("--radarr-key-file", help="a file holding Radarr's API key")
    parser.add_argument("--apply", action="store_true", help="make the changes (default: dry run)")
    parser.add_argument(
        "--report-file",
        help="where to write the full report (default: a dated file in mediaman's data folder)",
    )
    args = parser.parse_args()

    if not args.sonarr_url and not args.radarr_url:
        _fail("give --sonarr-url, --radarr-url or both.")
    try:
        config = load_config()
    except ConfigError as exc:
        _fail(f"configuration is invalid: {exc}")

    if args.apply and engine_mode() == "on":
        _fail(
            "the engine is on, so a title committed now could be searched before the blocklist "
            "is adopted. Set MEDIAMAN_ENGINE to off or shadow while migrating. Nothing was changed."
        )

    db_path = Path(config.data_dir) / "mediaman.db"
    if not db_path.is_file():
        _fail(f"no database at {db_path}. Check MEDIAMAN_DATA_DIR.")
    report = MigrationReport()
    report_path = _report_path(args.report_file, config.data_dir)

    sonarr = _reader("Sonarr", args.sonarr_url, args.sonarr_key_file)
    radarr = _reader("Radarr", args.radarr_url, args.radarr_key_file)
    try:
        data = read_arrs(sonarr, radarr, report)
    except ArrReadError as exc:
        _fail(f"{exc}. Nothing was changed.")

    with _open(db_path, apply=args.apply) as conn:
        try:
            tmdb = tmdb_client(conn, config.secret_key)
        except sqlite3.Error as exc:
            _fail(f"the database could not be read ({exc}). Nothing was changed.")
        try:
            run_adopters(
                conn,
                data,
                report,
                tmdb,
                refuse_missing_roots=args.apply,
                pause=time.sleep if args.apply else no_pause,
            )
        except MissingRootsError as exc:
            _fail(
                "these root folders are not folders mediaman can see:"
                f" {', '.join(exc.paths)}. Check the paths"
                " and the container's mounts. Nothing was changed."
            )
        except Exception as exc:  # rationale: any failure must say what was kept, then stop
            _write_report(report, report_path)
            _fail(f"{type(exc).__name__}: {exc}. {KEPT if args.apply else 'Nothing was changed.'}")
        if args.apply:
            try:
                with write_transaction(conn):
                    security_event_or_raise(
                        conn, event="migrate.arr_applied", actor="cli", detail=dict(report.totals())
                    )
            except sqlite3.Error as exc:
                _write_report(report, report_path)
                _fail(f"the library was copied, but its audit entry could not be written ({exc}).")
        else:
            compare_numbering_safely(conn, data, report, tmdb)

    print(report.render())
    _write_report(report, report_path)
    print("Applied." if args.apply else "Dry run: nothing was changed. Run again with --apply.")
