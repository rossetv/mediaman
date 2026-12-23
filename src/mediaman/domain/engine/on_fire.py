"""When an admin is called: only when mediaman cannot go on alone. At once where something turns it
away, a login, an account or a folder it may not write in; after three hours without a break where
something is away, NZBGet, Plex, every indexer or a folder. Of several, the one that stops most is told.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.engine.health_check import kept_json
from mediaman.domain.engine.problems import Problem
from mediaman.domain.library.metadata.plex_watch import PlexError, PlexNotConfigured, PlexWatch
from mediaman.platform.db import note_in_passing
from mediaman.platform.http import SafeHTTPClient, allowed_outbound_hosts
from mediaman.shared.settings_reader import ConfigDecryptError, get_string_setting
from mediaman.shared.time import parse_iso_utc

AFTER = timedelta(hours=3)
_PLEX_TIMEOUT = (1.5, 2.5)
#: The key in engine_meta: since when plex, nzbget, the indexers and a folder have been away.
SILENT_KEY = "silent_since"

_LOGIN = {
    "wrong": "NZBGet refuses mediaman’s login, so nothing downloads. Enter its user name and"
    " password again.",
    "add_only": "NZBGet’s login may only add downloads, so nothing is filed. Enter its full login.",
}
_NZBGET_AWAY = frozenset({"nzbget_down", "nzbget_never", "nzbget_address"})
_INDEXER_AWAY = frozenset({"indexer_down", "indexer_never", "indexer_address", "indexer_fault"})
_INDEXER_REFUSES = frozenset({"indexer_key", "indexer_key_unreadable"})
_FOLDER = {
    "no_folder": "A folder that finished downloads go through can’t be used, so nothing gets into"
    " the library. Check NZBGet’s category folders and that the disk is connected.",
    "not_unpacked": "NZBGet doesn’t unpack what it downloads, so nothing gets into the library."
    " Switch Unpack on in NZBGet, under Settings, Unpack.",
    "not_filed": "Finished downloads can’t be put in the library. Check the library’s disk, and the"
    " folder NZBGet and mediaman share.",
    "not_writable": "mediaman can’t write to {path}, so finished downloads don’t get into the"
    " library there. Check the disk and the folder’s permissions.",
}
#: Where a folder is not there, which a disk that wakes or is put back mends by itself.
_FOLDER_AWAY = frozenset({"folder_unseen", "folder_missing"})
_PLEX_AT = "/settings/integrations/plex"
_NZBGET_AT = "/settings/downloading/nzbget"
_DOWNLOADING_AT = "/settings/downloading"


@dataclass(frozen=True, slots=True)
class Call:
    #: What is wrong and what to do about it, in one breath.
    text: str
    #: The page where it is put right.
    href: str


def call(conn: sqlite3.Connection, found: Iterable[Problem] | None, now: datetime) -> Call | None:
    """What an admin is called for now, by health's *found*, None where it could not be read; None
    while mediaman goes on alone. Nobody is asked: ``look`` and ``look_for_plex`` do that behind."""
    found = None if found is None else tuple(found)
    since = _note(conn, found, now)
    return worst(found or (), {what for what in since if _long(since, what, now)})


def look(
    conn: sqlite3.Connection, secret_key: str, found: Iterable[Problem] | None, now: datetime
) -> None:
    """Note who says nothing now, for the hours to count while no page is open too."""
    _note(conn, None if found is None else tuple(found), now)
    _note_plex(conn, secret_key, now)


def look_for_plex(conn: sqlite3.Connection, secret_key: str, now: datetime) -> None:
    """Ask Plex again where it was silent, so that what is told of it goes soon after it is back."""
    if "plex" in _keep(conn, {}, now):
        _note_plex(conn, secret_key, now)


def worst(found: Iterable[Problem], silent: set[str]) -> Call | None:
    """The one thing to tell, *silent* being who has said nothing for three hours: first what keeps
    people from watching, then what stops downloading, filing and finding."""
    found = tuple(found)
    first: dict[str, Problem] = {}
    for problem in found:
        first.setdefault(problem.code, problem)
    if "plex" in silent:
        return Call(
            "Plex has not answered for hours, so nothing can be watched. Check that it is running.",
            _PLEX_AT,
        )
    if login := first.get("nzbget_login"):
        return Call(_LOGIN.get(login.what or "", _LOGIN["wrong"]), _NZBGET_AT)
    if "nzbget_password_unreadable" in first:
        return Call(
            "mediaman can no longer read NZBGet’s password, so nothing downloads. Enter it again.",
            _NZBGET_AT,
        )
    if "nzbget" in silent:
        return Call(
            "NZBGet has not answered for hours, so nothing downloads. Check that it is running.",
            _NZBGET_AT,
        )
    # With `what` it is NZBGet refusing to be set up, not the health check's own, older finding.
    if any(p.code == "category_missing" and p.level == "stop" and p.what for p in found):
        return Call(
            "NZBGet doesn’t let mediaman set it up, so nothing downloads. Settings says how to"
            " mend it.",
            _DOWNLOADING_AT,
        )
    if "nzbget_news_server" in first:
        return Call(
            "NZBGet gets nothing from its news server, so nothing downloads. Check that the account"
            " has not run out, in NZBGet under News-Servers.",
            _NZBGET_AT,
        )
    gone = next((p for p in found if p.code in _FOLDER_AWAY), None) if "folders" in silent else None
    if folder := first.get("cannot_file") or first.get("not_writable") or gone:
        what = {"not_writable": "not_writable", "cannot_file": folder.what or ""}.get(
            folder.code, "no_folder"
        )
        kind = folder.kinds[0] if folder.kinds else ""
        return Call(
            _FOLDER.get(what, _FOLDER["not_filed"]).format(
                path=folder.path or "the library folder"
            ),
            f"{_DOWNLOADING_AT}/library-{kind}" if kind else _DOWNLOADING_AT,
        )
    if _indexers(found) == "refused":
        return Call(
            "Every indexer turns mediaman away, so nothing new can be found. Renew an account or"
            " enter its new key.",
            _DOWNLOADING_AT,
        )
    if "indexers" in silent:
        return Call(
            "No indexer has worked for hours, so nothing new can be found. Check the internet"
            " connection.",
            _DOWNLOADING_AT,
        )
    return None


def _indexers(found: tuple[Problem, ...]) -> str:
    """How the indexers stand: "refused" when every one turns mediaman away, "silent" when none can
    be asked and one of them says nothing, "" while one works or only needs a pause."""
    # Trouble with an indexer stops downloading only when no other one works.
    stops = [p for p in found if p.about == "indexer" and p.level == "stop" and p.id is not None]
    over = {p.id for p in found if p.code == "indexer_expired"}
    refused = [
        p for p in stops if p.code in _INDEXER_REFUSES or (p.id in over and p.code in _INDEXER_AWAY)
    ]
    if not stops or any(p not in refused and p.code not in _INDEXER_AWAY for p in stops):
        return ""
    return "refused" if len(refused) == len(stops) else "silent"


def _long(since: dict[str, datetime], what: str, now: datetime) -> bool:
    return what in since and now - since[what] >= AFTER


def _note(
    conn: sqlite3.Connection, found: tuple[Problem, ...] | None, now: datetime
) -> dict[str, datetime]:
    if found is None and engine_mode() == "on":
        return _keep(conn, {}, now)
    # With downloads switched off nobody is called about what they need.
    found = found or ()
    return _keep(
        conn,
        {
            "nzbget": any(p.code in _NZBGET_AWAY for p in found),
            "indexers": _indexers(found) == "silent",
            "folders": any(p.code in _FOLDER_AWAY for p in found),
        },
        now,
    )


def _note_plex(conn: sqlite3.Connection, secret_key: str, now: datetime) -> dict[str, datetime]:
    try:
        PlexWatch(
            get_string_setting(conn, "plex_url"),
            get_string_setting(conn, "plex_token", secret_key=secret_key),
            http=SafeHTTPClient(
                default_timeout=_PLEX_TIMEOUT, allowed_hosts=allowed_outbound_hosts(conn)
            ),
        ).ping()
    except PlexNotConfigured:
        silent = False
    except (PlexError, ConfigDecryptError):
        silent = True
    else:
        silent = False
    return _keep(conn, {"plex": silent}, now)


def _keep(conn: sqlite3.Connection, silent: dict[str, bool], now: datetime) -> dict[str, datetime]:
    """Since when each has said nothing, with what is seen of those in *silent* now. It is kept in
    the database, so a restart does not start the hours again."""
    since = {
        what: at
        for what, when in kept_json(conn, SILENT_KEY).items()
        if (at := parse_iso_utc(when))
    }
    for what, is_silent in silent.items():
        if is_silent:
            since.setdefault(what, now)
        else:
            since.pop(what, None)
    note_in_passing(
        conn, SILENT_KEY, json.dumps({k: at.isoformat() for k, at in sorted(since.items())})
    )
    return since
