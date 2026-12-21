"""``mediaman-migrate-arr``: copy a Sonarr and Radarr library into mediaman's own.

Run it as a dry run first: it reads the apps, tries the whole move on a temporary copy of
the database, and prints what would happen. ``--apply`` does it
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
import contextlib
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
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
from mediaman.domain.engine.migrate.arr_read import (
    ArrReader,
    ArrReadError,
    MovieFilesByMovie,
    PerSeries,
    slim_blocklist_entry,
    slim_movie,
    slim_series,
)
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
_COPY_PREFIX = ".migrate-dry-run-"
# A dry run's copy left by a run that was killed is removed once it is this old.
_STALE_COPY_SECONDS = 3600
# Free space a dry run leaves on the data volume beyond the copy itself.
_COPY_MARGIN_BYTES = 64 * 1024 * 1024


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
    """Everything the adopters need, read from whichever apps were given.

    The title lists, the blocklists, the profiles and the root folders are read now, the
    titles and blocklists cut down to the fields the adopters read. A series' episodes and
    files, and a page of movies' files, are read when the adopters reach them and dropped
    after, so a large library never sits in memory whole.
    """
    data = _empty_data()
    for app, reader in (("sonarr", sonarr), ("radarr", radarr)):
        if reader is None:
            continue
        data[f"{app}_blocklist"] = [slim_blocklist_entry(e) for e in reader.blocklist()]
        data[f"{app}_profiles"] = reader.quality_profiles()
        data[f"{app}_rootfolders"] = reader.root_folders()
    if sonarr is not None:
        data["sonarr_series"] = [slim_series(s) for s in sonarr.series()]
        data["sonarr_episodes"] = PerSeries(sonarr.episodes)
        data["sonarr_episodefiles"] = PerSeries(sonarr.episode_files)
    if radarr is not None:
        data["radarr_movies"] = [slim_movie(m) for m in radarr.movies()]
        data["radarr_moviefiles"] = MovieFilesByMovie(radarr, data["radarr_movies"])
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

    @contextlib.contextmanager
    def idle(self) -> Iterator[None]:
        """Commits the open write, if any, and pauses so other writers get in; opens the next
        when the block ends. Anything slow, such as a read from an arr, belongs in the block."""
        if self._conn.in_transaction:
            self._conn.commit()
            if self._held:
                self._pause(BATCH_PAUSE_SECONDS)
        yield
        self.begin()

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
            conn,
            data,
            report,
            now,
            tmdb_ids=tmdb_ids,
            profiles=profiles,
            checkpoint=batches,
            idle=batches.idle,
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


def _remove_copy(path: str) -> None:
    for name in (path, f"{path}-wal", f"{path}-shm", f"{path}-journal"):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(name)


def _remove_stale_copies(directory: Path) -> None:
    """Remove the copies a killed dry run left: those, with their -wal and -shm, that nothing
    has written to for an hour."""
    newest: dict[str, float] = {}
    for entry in directory.glob(f"{_COPY_PREFIX}*"):
        base = entry.name.removesuffix("-journal").removesuffix("-wal").removesuffix("-shm")
        with contextlib.suppress(OSError):
            newest[base] = max(newest.get(base, 0.0), entry.stat().st_mtime)
    for base, modified in newest.items():
        if time.time() - modified >= _STALE_COPY_SECONDS:
            _remove_copy(str(directory / base))


def _refuse_without_room_for_copy(db_path: Path) -> None:
    size = sum(p.stat().st_size for p in (db_path, Path(f"{db_path}-wal")) if p.exists())
    free = shutil.disk_usage(db_path.parent).free
    if free < size + _COPY_MARGIN_BYTES:
        _fail(
            f"there is not enough free space beside the database for a dry run's copy of it "
            f"({free // 2**20} MiB free, {(size + _COPY_MARGIN_BYTES) // 2**20} MiB needed)."
        )


def _dry_run_copy(db_path: Path) -> tuple[sqlite3.Connection, str]:
    """The database copied to a temporary file beside it, its schema brought up to date on
    the copy only, and the copy's path. The copy is a file, not memory: a large database
    would otherwise sit in the process's heap, and it sits on the data's own volume: the
    system's temporary folder can be a small memory disk."""
    check_schema_version(str(db_path))
    _remove_stale_copies(db_path.parent)
    _refuse_without_room_for_copy(db_path)
    source = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    with tempfile.NamedTemporaryFile(
        dir=db_path.parent, prefix=_COPY_PREFIX, suffix=".db", delete=False
    ) as scratch:
        work = scratch.name
    try:
        copy = sqlite3.connect(work)
        try:
            source.backup(copy)
        finally:
            copy.close()
            source.close()
        return init_db(work), work
    except BaseException:
        _remove_copy(work)
        raise


@contextlib.contextmanager
def _open(db_path: Path, *, apply: bool) -> Iterator[sqlite3.Connection]:
    """The database to work on: the real one to apply to, else a temporary copy that is
    deleted afterwards, whatever happens, and the real file is never written."""
    work = None
    try:
        if apply:
            conn = init_db(str(db_path))
        else:
            conn, work = _dry_run_copy(db_path)
    except (SchemaTooOldError, EngineSchemaChangedError) as exc:
        _fail(str(exc))
    except sqlite3.Error as exc:
        _fail(f"the database at {db_path} could not be opened ({exc}).")
    try:
        yield conn
    finally:
        conn.close()
        if work is not None:
            _remove_copy(work)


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

    with _open(db_path, apply=args.apply) as conn:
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

    print(report.render())
    _write_report(report, report_path)
    print("Applied." if args.apply else "Dry run: nothing was changed. Run again with --apply.")
