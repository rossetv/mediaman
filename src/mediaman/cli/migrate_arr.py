"""``mediaman-import``: copy another app's library into mediaman's own.

Run it as a dry run first: it reads the apps, tries the whole move on a temporary copy of
the database, and prints what would happen. ``--apply`` does it
for real, committing in short steps so mediaman keeps working meanwhile: the
configuration, then the titles a few at a time. Each title goes in whole, with
its blocklist entries, and a title already adopted is skipped, so a run that stops
part-way can simply be run again. It may run with the engine on: the engine never
sees half a title, nor one whose refused releases are not yet blocked. The apps are
only ever read with GET.

``--url`` is given once for each app, and each is asked what it is. The API keys come from
``MEDIAMAN_IMPORT_KEY`` and ``MEDIAMAN_IMPORT_KEY_2``, or from the files named by
``--key-file``, in the order of the addresses. They are never stored or printed.

``--root-map THEIRS=MEDIAMAN``, given once per folder, is for apps that see the library
under other folders than mediaman does: their folders are renamed as they are adopted, and
the engine's root folders already adopted are renamed too, which is all it does when no
app is given. ``--refresh`` makes each title already adopted what the apps hold now (its
files, episodes and what is wanted), until the engine is first switched on.
The map is remembered, and a later run that reads the apps must give the same.
``--undo-rekey`` turns the rows the engine carried over to its own ids at its first start
switched on back to the apps' ids, for a rollback to the apps without restoring the
database, and lets ``--refresh`` run again before the next switch; ``--apply`` needs the
engine not switched on. Each is a dry run without ``--apply``.

Exit status: 0 when done, or for a dry run; 1 on bad input or a failure, an applied run
included when a title could not be adopted or refreshed for a reason that can be fixed;
2 for a command line argparse cannot read; 3 when applied and the only titles left out are
ones that can never be adopted, such as one with no TMDB id: the rest is in.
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
from mediaman.domain.engine.library import on_disk
from mediaman.domain.engine.migrate.arr_read import ArrReader, ArrReadError
from mediaman.domain.engine.migrate.rekey import ENGINE_ON, RekeyRefused, undo_rekey
from mediaman.domain.engine.migrate.report import MigrationReport
from mediaman.domain.engine.migrate.reroot import (
    RootMap,
    RootMapRefused,
    apply_root_map,
    folders_to_look_at,
    parse_root_map,
    rename_kept_root_map,
)
from mediaman.domain.engine.migrate.service import (
    KEPT,
    ArrTarget,
    FilesMissing,
    MigrationError,
    MissingRootsError,
    NoRoomForCopy,
    NotIdentified,
    SchemaTooOld,
    apps_moved,
    compare_numbering_safely,
    dry_run_copy,
    identify,
    no_pause,
    note_move_start,
    read_arrs,
    run_adopters,
    tmdb_client,
)
from mediaman.platform.db import init_db, write_transaction
from mediaman.platform.db.connection import SchemaTooOldError
from mediaman.platform.db.engine_schema import EngineSchemaChangedError
from mediaman.shared.arr_move import MOVE_APPLIED
from mediaman.shared.audit import security_event_or_raise

_KEY_ENVS = ("MEDIAMAN_IMPORT_KEY", "MEDIAMAN_IMPORT_KEY_2")
_TITLE_KINDS = ("series", "movie", "series refreshed", "movie refreshed")
# Distinct from argparse's 2, so a script can tell it from a command line nothing ran for.
_EXIT_LEFT_OUT = 3
_EXIT_STATUS = (
    "exit status: 0 done, or a dry run; 1 bad input or a failure, an applied run included"
    " when a title could not be adopted or refreshed for a reason that can be fixed; 2 a"
    " command line that cannot be read; 3 applied, and the only titles left out can never"
    " be adopted (no TMDB id, or another title the apps list holds it): the rest is in"
)


def _fail(message: str) -> NoReturn:
    print(f"Error: {message}", file=sys.stderr)
    sys.exit(1)


def _read_key(at: int, key_files: list[str]) -> str:
    if at < len(key_files):
        try:
            key = Path(key_files[at]).read_text().strip()
        except OSError as exc:
            _fail(f"key file {at + 1} could not be read ({type(exc).__name__}).")
    else:
        key = os.environ.get(_KEY_ENVS[at], "").strip()
    if not key:
        _fail(f"no API key for address {at + 1}. Set {_KEY_ENVS[at]} or give --key-file.")
    return key


def _readers(urls: list[str], key_files: list[str]) -> tuple[ArrReader | None, ArrReader | None]:
    """A reader for the series app and one for the films app, as each address says it is."""
    targets = [ArrTarget(url, _read_key(at, key_files)) for at, url in enumerate(urls)]
    try:
        series, films = identify(targets, lambda: None)
    except NotIdentified as exc:
        _fail(f"address {exc.at + 1}: {exc} Nothing was changed.")
    readers = (
        None if target is None else ArrReader(label, target.url.strip(), target.key.strip())
        for label, target in (("The series app", series), ("The films app", films))
    )
    sonarr, radarr = readers
    return sonarr, radarr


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
    return Path(data_dir) / f"import-report-{stamp}.txt"


def _write_report(report: MigrationReport, path: Path) -> None:
    try:
        path.write_text(report.render(full=True) + "\n")
    except OSError as exc:
        print(f"The full report could not be written to {path} ({exc}).", file=sys.stderr)
        return
    print(f"Full report: {path}")


def _reroot_only(db_path: Path, pairs: RootMap, *, apply: bool) -> None:
    """Rename the engine's root folders already adopted, reading no app."""
    with _open(db_path, apply=apply) as conn:
        try:
            here, _ = on_disk.folders_and_silent(folders_to_look_at(conn, pairs))
            with write_transaction(conn):
                moved = apply_root_map(conn, pairs, here=here)
                rename_kept_root_map(conn, pairs)
                if apply:
                    security_event_or_raise(
                        conn, event="migrate.roots_mapped", actor="cli", detail=dict(moved)
                    )
        except RootMapRefused as exc:
            _fail(f"{exc} Nothing was changed.")
        except sqlite3.Error as exc:
            _fail(f"the root folders could not be renamed ({exc}). Nothing was changed.")
    for old, new in moved:
        print(f"Root folder {old} is now {new}.")
    print("Applied." if apply else "Dry run: nothing was changed. Run again with --apply.")


def _undo_rekey(db_path: Path, *, apply: bool) -> None:
    with _open(db_path, apply=apply) as conn:
        try:
            done = undo_rekey(conn, refuse_on=apply)
        except RekeyRefused as exc:
            _fail(f"{exc}. Nothing was changed.")
        except sqlite3.Error as exc:
            _fail(f"the rows could not be turned back ({exc}). Nothing was changed.")
        if apply and (done.rows or done.switch_cleared):
            try:
                with write_transaction(conn):
                    security_event_or_raise(
                        conn,
                        event="migrate.rekey_undone",
                        actor="cli",
                        detail={**done.rows, "switch_cleared": done.switch_cleared},
                    )
            except sqlite3.Error as exc:
                _fail(
                    f"the rows were turned back, but the audit entry could not be written ({exc})."
                )
    if done.not_rekeyed:
        print("The rows were never carried over to the engine's ids.")
    for table, count in done.rows.items():
        print(f"{table}: {count} rows keyed by the old apps' ids again")
    for line in done.unmatched:
        print(f"No old id for {line}; kept, naming nothing.")
    if done.retried:
        print(
            f"{len(done.retried)} swaps the engine was downloading for are tried again through"
            f" the other apps: {', '.join(done.retried)}."
        )
    if done.downloads:
        print(
            "The engine's own downloads for them are still going. Cancel each in NZBGet, or in"
            " the engine's downloads, before switching the engine on again, which would import"
            " it as well:"
        )
        for line in done.downloads:
            print(f"  {line}")
    if done.switch_cleared:
        print(
            "The engine no longer counts as switched on: --refresh may run before the next switch."
        )
    if not done.rows and not done.switch_cleared:
        print("Nothing was changed.")
    elif apply:
        print("Applied.")
    else:
        if engine_mode() == "on":
            print(f"--apply is refused while {ENGINE_ON}.")
        print("Dry run: nothing was changed. Run again with --apply.")


def migrate_arr_cli() -> None:
    """CLI entry point. Exits 1 on bad input or any failure, saying what was kept, and 3
    when applied with only titles left out that can never be adopted."""
    parser = argparse.ArgumentParser(
        prog="mediaman-import",
        description=(
            "Copy another app's library into mediaman. Without --apply it only "
            "reports what would be done and changes nothing. It may run with the engine on."
        ),
        epilog=_EXIT_STATUS,
    )
    parser.add_argument(
        "--url",
        action="append",
        default=[],
        help="the address of an app to read, e.g. http://192.168.1.20:8000; give it once per app",
    )
    parser.add_argument(
        "--key-file",
        action="append",
        default=[],
        help="a file holding an app's API key, in the order of the addresses",
    )
    parser.add_argument(
        "--root-map",
        action="append",
        default=[],
        metavar="THEIRS=MEDIAMAN",
        help="a folder as the apps see it, and as mediaman sees it, e.g. /tv=/media/tv;"
        " give it once per folder. Without an app it renames the adopted root folders only",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="make the titles already adopted what the apps hold now; only before the"
        " engine is first switched on",
    )
    parser.add_argument(
        "--undo-rekey",
        action="store_true",
        help="turn the rows carried over to the engine's ids back to the apps' ids, for a"
        " rollback; the engine must not be switched on",
    )
    parser.add_argument("--apply", action="store_true", help="make the changes (default: dry run)")
    parser.add_argument(
        "--report-file",
        help="where to write the full report (default: a dated file in mediaman's data folder)",
    )
    args = parser.parse_args()

    apps = bool(args.url)
    if len(args.url) > len(_KEY_ENVS):
        _fail("give --url twice at most.")
    if args.undo_rekey and (apps or args.root_map or args.refresh):
        _fail("--undo-rekey goes alone, with --apply or without.")
    if args.refresh and not apps:
        _fail("--refresh reads the apps: give --url.")
    if not apps and not args.root_map and not args.undo_rekey:
        _fail("give --url.")
    try:
        pairs = parse_root_map(args.root_map)
    except RootMapRefused as exc:
        _fail(f"--root-map: {exc}")
    try:
        config = load_config()
    except ConfigError as exc:
        _fail(f"configuration is invalid: {exc}")

    db_path = Path(config.data_dir) / "mediaman.db"
    if not db_path.is_file():
        _fail(f"no database at {db_path}. Check MEDIAMAN_DATA_DIR.")
    if args.undo_rekey:
        _undo_rekey(db_path, apply=args.apply)
        return
    if not apps:
        _reroot_only(db_path, pairs, apply=args.apply)
        return
    report = MigrationReport()
    report_path = _report_path(args.report_file, config.data_dir)

    sonarr, radarr = _readers(args.url, args.key_file)
    try:
        data = read_arrs(sonarr, radarr, report)
    except ArrReadError as exc:
        _fail(f"{exc}. Nothing was changed.")

    with _open(db_path, apply=args.apply) as conn:
        try:
            tmdb = tmdb_client(conn, config.secret_key)
        except sqlite3.Error as exc:
            _fail(f"the database could not be read ({exc}). Nothing was changed.")
        moving = [app for app, target in (("sonarr", sonarr), ("radarr", radarr)) if target]
        if args.apply:
            try:
                note_move_start(conn, "cli", moving)
            except sqlite3.Error as exc:
                _fail(f"the database could not be written ({exc}). Nothing was changed.")
        try:
            run_adopters(
                conn,
                data,
                report,
                tmdb,
                refuse_missing_roots=args.apply,
                pause=time.sleep if args.apply else no_pause,
                root_map=pairs,
                refresh=args.refresh,
            )
        except MissingRootsError as exc:
            _fail(
                "these root folders are not folders mediaman can see:"
                f" {', '.join(exc.paths)}. Check the paths"
                " and the container's mounts. Nothing was changed."
            )
        except RootMapRefused as exc:
            _fail(f"{exc} Nothing was changed.")
        except FilesMissing as exc:
            _write_report(report, report_path)
            _fail(str(exc))
        except MigrationError as exc:
            _fail(str(exc))
        except on_disk.DiskSilent as exc:
            _write_report(report, report_path)
            _fail(f"{exc}. Check that disk. {KEPT if args.apply else 'Nothing was changed.'}")
        except Exception as exc:  # rationale: any failure must say what was kept, then stop
            _write_report(report, report_path)
            _fail(f"{type(exc).__name__}: {exc}. {KEPT if args.apply else 'Nothing was changed.'}")
        if args.apply:
            try:
                with write_transaction(conn):
                    security_event_or_raise(
                        conn,
                        event=MOVE_APPLIED,
                        actor="cli",
                        detail={**report.totals(), "apps": apps_moved(conn, moving, data)},
                    )
            except sqlite3.Error as exc:
                _write_report(report, report_path)
                _fail(f"the library was copied, but its audit entry could not be written ({exc}).")
        else:
            compare_numbering_safely(conn, data, report, tmdb)

    print(report.render())
    if args.apply:
        print("Now switch the other apps off, or they download again what mediaman deletes.")
    _write_report(report, report_path)
    if not args.apply:
        print("Dry run: nothing was changed. Run again with --apply.")
        return
    left_out = sum(report.count(kind, "left out") for kind in _TITLE_KINDS)
    failed = sum(report.count(kind, "unresolved") for kind in _TITLE_KINDS) - left_out
    if failed:
        titles = "1 title" if failed == 1 else f"{failed} titles"
        _fail(
            f"applied, but {titles} could not be adopted or refreshed; each is listed above"
            " with why. The rest is in. Fix them and run it again."
        )
    if left_out:
        titles = "1 title" if left_out == 1 else f"{left_out} titles"
        print(
            f"Applied. {titles} left out can never be adopted, each listed above with why;"
            " nothing is needed from you. The rest is in."
        )
        sys.exit(_EXIT_LEFT_OUT)
    print("Applied.")
