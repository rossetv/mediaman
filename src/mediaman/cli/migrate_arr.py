"""``mediaman-migrate-arr``: copy a Sonarr and Radarr library into mediaman's own.

Run it as a dry run first: it reads the apps, tries the whole move on a copy of
the database held in memory, and prints what would happen. ``--apply`` does it
for real, in one transaction. Both apps are only ever read with GET.

The API keys come from ``MEDIAMAN_MIGRATE_SONARR_KEY`` and
``MEDIAMAN_MIGRATE_RADARR_KEY``, or from the files named by ``--sonarr-key-file``
and ``--radarr-key-file``. They are never stored or printed.
"""

from __future__ import annotations

import argparse
import importlib
import os
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, NoReturn

from mediaman.config import ConfigError, load_config
from mediaman.domain.engine.migrate.arr_read import ArrReader, ArrReadError, movie_file_ids
from mediaman.domain.engine.migrate.report import MigrationReport
from mediaman.platform.db import init_db
from mediaman.platform.db.connection import SchemaTooOldError
from mediaman.platform.db.engine_schema import EngineSchemaChangedError
from mediaman.shared.audit import security_event
from mediaman.shared.time import now_iso

_KEY_ENV = {"Sonarr": "MEDIAMAN_MIGRATE_SONARR_KEY", "Radarr": "MEDIAMAN_MIGRATE_RADARR_KEY"}

# Run in this order; each adopter is (module, function, what the report calls it).
_STEPS = (
    ("mediaman.domain.engine.migrate.config", "adopt_config", "settings, profiles and blocklist"),
    ("mediaman.domain.engine.migrate.adopt_titles", "adopt_titles", "series, movies and files"),
)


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
        data[f"{app}_history"] = []
        data[f"{app}_tags"] = []
        data[f"{app}_naming"] = {}
    data["sonarr_episodes"] = {}
    data["sonarr_episodefiles"] = {}
    return data


def read_arrs(sonarr: ArrReader | None, radarr: ArrReader | None) -> dict[str, Any]:
    """Everything the adopters need, read from whichever apps were given."""
    data = _empty_data()
    for app, reader in (("sonarr", sonarr), ("radarr", radarr)):
        if reader is None:
            continue
        data[f"{app}_blocklist"] = reader.blocklist()
        data[f"{app}_history"] = reader.history()
        data[f"{app}_profiles"] = reader.quality_profiles()
        data[f"{app}_rootfolders"] = reader.root_folders()
        data[f"{app}_naming"] = reader.naming()
        data[f"{app}_tags"] = reader.tags()
    if sonarr is not None:
        data["sonarr_series"] = sonarr.series()
        for series in data["sonarr_series"]:
            series_id = series["id"]
            data["sonarr_episodes"][series_id] = sonarr.episodes(series_id)
            data["sonarr_episodefiles"][series_id] = sonarr.episode_files(series_id)
    if radarr is not None:
        data["radarr_movies"] = radarr.movies()
        data["radarr_moviefiles"] = radarr.movie_files(list(movie_file_ids(data["radarr_movies"])))
    return data


def _adopter(module: str, function: str) -> Callable[..., None] | None:
    """The adopter, or ``None`` while its module is not there. A broken module still raises."""
    try:
        return getattr(importlib.import_module(module), function)  # type: ignore[no-any-return]
    except ModuleNotFoundError as exc:
        if exc.name == module:
            return None
        raise


def run_adopters(conn: sqlite3.Connection, data: dict[str, Any], report: MigrationReport) -> None:
    """Run each adopter in order on ``conn``; the caller commits or rolls back."""
    now = now_iso()
    for module, function, what in _STEPS:
        adopter = _adopter(module, function)
        if adopter is None:
            report.note(f"Adopting {what}: not available in this version.")
        else:
            adopter(conn, data, report, now)


def _memory_copy(conn: sqlite3.Connection) -> sqlite3.Connection:
    copy = sqlite3.connect(":memory:")
    copy.row_factory = sqlite3.Row
    copy.execute("PRAGMA foreign_keys=ON")
    conn.backup(copy)
    return copy


def migrate_arr_cli() -> None:
    """CLI entry point. Exits 1, having changed nothing, on bad input or any failure."""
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
    args = parser.parse_args()

    if not args.sonarr_url and not args.radarr_url:
        _fail("give --sonarr-url, --radarr-url or both.")
    try:
        config = load_config()
    except ConfigError as exc:
        _fail(f"configuration is invalid: {exc}")

    db_path = Path(config.data_dir) / "mediaman.db"
    if not db_path.is_file():
        _fail(f"no database at {db_path}. Check MEDIAMAN_DATA_DIR.")

    sonarr = _reader("Sonarr", args.sonarr_url, args.sonarr_key_file)
    radarr = _reader("Radarr", args.radarr_url, args.radarr_key_file)
    try:
        data = read_arrs(sonarr, radarr)
    except ArrReadError as exc:
        _fail(f"{exc}. Nothing was changed.")

    try:
        conn = init_db(str(db_path))
    except (SchemaTooOldError, EngineSchemaChangedError) as exc:
        _fail(str(exc))
    except sqlite3.Error as exc:
        _fail(f"the database at {db_path} could not be opened ({exc}).")

    report = MigrationReport()
    target = conn
    try:
        if args.apply:
            conn.execute("BEGIN IMMEDIATE")
        else:
            target = _memory_copy(conn)
        try:
            run_adopters(target, data, report)
        except Exception as exc:  # rationale: any adopter failure must leave the database as it was
            target.rollback()
            _fail(f"{type(exc).__name__}: {exc}. Nothing was changed.")
        if args.apply:
            conn.commit()
            security_event(
                conn, event="migrate.arr_applied", actor="cli", detail=dict(report.totals())
            )
        else:
            target.rollback()
    except sqlite3.Error as exc:
        _fail(f"the database could not be written ({exc}). Nothing was changed.")
    finally:
        if target is not conn:
            target.close()
        conn.close()

    print(report.render())
    print("Applied." if args.apply else "Dry run: nothing was changed. Run again with --apply.")
