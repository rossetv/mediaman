"""``mediaman-migrate-arr``: copy a Sonarr and Radarr library into mediaman's own.

Run it as a dry run first: it reads the apps, tries the whole move on a copy of
the database held in memory, and prints what would happen. ``--apply`` does it
for real, committing in short steps so mediaman keeps working meanwhile: the
configuration, then the titles a few at a time, then the blocklist. Each title
goes in whole, and a title already adopted is skipped, so a run that stops
part-way can simply be run again. Both apps are only ever read with GET.

The API keys come from ``MEDIAMAN_MIGRATE_SONARR_KEY`` and
``MEDIAMAN_MIGRATE_RADARR_KEY``, or from the files named by ``--sonarr-key-file``
and ``--radarr-key-file``. They are never stored or printed.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn

from mediaman.config import ConfigError, load_config
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.engine.metadata.tmdb import TmdbMetadataClient
from mediaman.domain.engine.metadata.tvmaze import TvmazeClient
from mediaman.domain.engine.migrate.adopt_titles import (
    adopt_titles,
    find_tmdb_ids,
    missing_root_folders,
)
from mediaman.domain.engine.migrate.arr_read import ArrReader, ArrReadError, movie_file_ids
from mediaman.domain.engine.migrate.config import adopt_blocklist, adopt_config
from mediaman.domain.engine.migrate.numbering_check import compare_numbering
from mediaman.domain.engine.migrate.report import MigrationReport
from mediaman.platform.db import init_db, write_transaction
from mediaman.platform.db.connection import SchemaTooOldError, check_schema_version
from mediaman.platform.db.engine_schema import EngineSchemaChangedError
from mediaman.shared.audit import security_event_or_raise
from mediaman.shared.settings_reader import get_string_setting
from mediaman.shared.time import now_iso

_KEY_ENV = {"Sonarr": "MEDIAMAN_MIGRATE_SONARR_KEY", "Radarr": "MEDIAMAN_MIGRATE_RADARR_KEY"}
# A batch of titles holds the write lock for at most this many titles or seconds; the
# pause after it is longer than SQLite's longest wait between tries for the lock, so
# mediaman's own writers get in.
BATCH_TITLES = 25
BATCH_SECONDS = 1.0
BATCH_PAUSE_SECONDS = 0.15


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


def _empty_data() -> dict[str, Any]:
    data: dict[str, Any] = {}
    for app in ("sonarr", "radarr"):
        for name in ("series", "movies", "moviefiles", "blocklist", "profiles", "rootfolders"):
            data[f"{app}_{name}"] = []
    data["sonarr_episodes"] = {}
    data["sonarr_episodefiles"] = {}
    return data


def read_arrs(
    sonarr: ArrReader | None, radarr: ArrReader | None, report: MigrationReport
) -> dict[str, Any]:
    """Everything the adopters need, read from whichever apps were given."""
    data = _empty_data()
    for app, reader in (("sonarr", sonarr), ("radarr", radarr)):
        if reader is None:
            continue
        data[f"{app}_blocklist"] = reader.blocklist()
        data[f"{app}_profiles"] = reader.quality_profiles()
        data[f"{app}_rootfolders"] = reader.root_folders()
    if sonarr is not None:
        data["sonarr_series"] = sonarr.series()
        for series in data["sonarr_series"]:
            series_id = series["id"]
            data["sonarr_episodes"][series_id] = sonarr.episodes(series_id)
            data["sonarr_episodefiles"][series_id] = sonarr.episode_files(series_id)
    if radarr is not None:
        data["radarr_movies"] = radarr.movies()
        data["radarr_moviefiles"] = radarr.movie_files(list(movie_file_ids(data["radarr_movies"])))
    for reader in (sonarr, radarr):
        for line in reader.notes if reader is not None else []:
            report.note(line)
    return data


class MissingRootsError(Exception):
    """Root folders that titles would go in are not folders this process can see."""


class _Batches:
    """Called before each title: once the open write holds ``BATCH_TITLES`` titles or has
    held the lock ``BATCH_SECONDS``, commits it, pauses so other writers get in, and opens
    the next."""

    def __init__(self, conn: sqlite3.Connection, pause: Callable[[float], None]) -> None:
        self._conn = conn
        self._pause = pause
        self._held = 0
        self._started = 0.0

    def begin(self) -> None:
        self._conn.execute("BEGIN IMMEDIATE")
        self._held, self._started = 0, time.monotonic()

    def __call__(self) -> None:
        if self._held >= BATCH_TITLES or time.monotonic() - self._started >= BATCH_SECONDS:
            self._conn.commit()
            self._pause(BATCH_PAUSE_SECONDS)
            self.begin()
        self._held += 1


def _no_pause(seconds: float) -> None:
    return None


def run_adopters(
    conn: sqlite3.Connection,
    data: dict[str, Any],
    report: MigrationReport,
    tmdb: TmdbMetadataClient | None = None,
    *,
    refuse_missing_roots: bool = False,
    pause: Callable[[float], None] = _no_pause,
) -> None:
    """Run each adopter in order on ``conn``, committing as it goes: the configuration in
    one transaction, the titles in batches, then the blocklist. TMDB is only asked with no
    write open. On an error the open transaction is rolled back and what was committed
    before it stays, each title whole.

    The blocklist goes last because its entries name titles the engine must already have.

    Raises:
        MissingRootsError: *refuse_missing_roots* is set and a root folder titles would go
            in is missing; nothing was written.
    """
    now = now_iso()
    try:
        conn.execute("BEGIN IMMEDIATE")
        profiles = adopt_config(conn, data, report, now)
        missing = missing_root_folders(conn, data)
        used = [path for path, count in missing.items() if count]
        if used and refuse_missing_roots:
            raise MissingRootsError(", ".join(used))
        conn.commit()
        for path, count in missing.items():
            report.note(
                f"Root folder {path}, which {count} titles go in, is not a folder mediaman"
                " can see; --apply refuses to start until it is."
                if count
                else f"Root folder {path} is not a folder mediaman can see; no title goes in it."
            )
        tmdb_ids = find_tmdb_ids(conn, data, tmdb) if tmdb is not None else None
        batches = _Batches(conn, pause)
        batches.begin()
        adopt_titles(
            conn, data, report, now, tmdb_ids=tmdb_ids, profiles=profiles, checkpoint=batches
        )
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        adopt_blocklist(conn, data, report, now)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    if tmdb is None and data.get("sonarr_series"):
        report.note(
            "Series without a TMDB id were skipped: no TMDB key is set. Add the TMDB Read"
            " Token in mediaman's Settings and run again to adopt them."
        )


def _tmdb_client(conn: sqlite3.Connection, secret_key: str) -> TmdbMetadataClient | None:
    token = get_string_setting(conn, "tmdb_read_token", secret_key=secret_key, default="")
    return TmdbMetadataClient(token.strip()) if token.strip() else None


def _compare_numbering(
    conn: sqlite3.Connection,
    data: dict[str, Any],
    report: MigrationReport,
    tmdb: TmdbMetadataClient | None,
) -> None:
    try:
        compare_numbering(conn, data, report, tmdb, TvmazeClient() if tmdb else None)
    except Exception as exc:  # rationale: the comparison only informs; it must not stop the run
        report.note(f"Numbering could not be compared ({type(exc).__name__}).")


def _memory_copy(conn: sqlite3.Connection) -> sqlite3.Connection:
    copy = sqlite3.connect(":memory:")
    copy.row_factory = sqlite3.Row
    copy.execute("PRAGMA foreign_keys=ON")
    conn.backup(copy)
    return copy


def _dry_run_copy(db_path: Path) -> sqlite3.Connection:
    """The database copied into memory, its schema brought up to date on the copy only."""
    check_schema_version(str(db_path))
    source = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    with tempfile.TemporaryDirectory() as scratch:
        # init_db takes a path, so the schema is brought up to date on a scratch file.
        work = os.path.join(scratch, "mediaman.db")
        copy = sqlite3.connect(work)
        try:
            source.backup(copy)
        finally:
            copy.close()
            source.close()
        conn = init_db(work)
        try:
            return _memory_copy(conn)
        finally:
            conn.close()


def _open(db_path: Path, *, apply: bool) -> sqlite3.Connection:
    try:
        return init_db(str(db_path)) if apply else _dry_run_copy(db_path)
    except (SchemaTooOldError, EngineSchemaChangedError) as exc:
        _fail(str(exc))
    except sqlite3.Error as exc:
        _fail(f"the database at {db_path} could not be opened ({exc}).")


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


_KEPT = "What was adopted before this is kept, each title whole; run it again to adopt the rest."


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

    conn = _open(db_path, apply=args.apply)
    try:
        try:
            tmdb = _tmdb_client(conn, config.secret_key)
        except sqlite3.Error as exc:
            _fail(f"the database could not be read ({exc}). Nothing was changed.")
        try:
            run_adopters(
                conn,
                data,
                report,
                tmdb,
                refuse_missing_roots=args.apply,
                pause=time.sleep if args.apply else _no_pause,
            )
        except MissingRootsError as exc:
            _fail(
                f"these root folders are not folders mediaman can see: {exc}. Check the paths"
                " and the container's mounts. Nothing was changed."
            )
        except Exception as exc:  # rationale: any failure must say what was kept, then stop
            _write_report(report, report_path)
            _fail(f"{type(exc).__name__}: {exc}. {_KEPT if args.apply else 'Nothing was changed.'}")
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
            _compare_numbering(conn, data, report, tmdb)
    finally:
        conn.close()

    print(report.render())
    _write_report(report, report_path)
    print("Applied." if args.apply else "Dry run: nothing was changed. Run again with --apply.")
