"""What stands between mediaman and a download, as one list of problems and one verdict.

Pure: whoever asks reads the facts, ``judge`` says what is wrong with them, and ``state``
reads the verdict off that list. A problem's ``text`` is what a reader with no words of its
own for the ``code`` shows.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, time, timedelta
from typing import Any, Literal

from mediaman.domain.engine.api import (
    CLIENT_NOT_ANSWERING,
    CLIENT_PAUSED,
    DAILY_LIMIT,
    INDEXER_DOWN,
    Asks,
    IndexerFailure,
)
from mediaman.domain.engine.clients.path_mapping import shared_folder
from mediaman.domain.engine.news_server import NOT_PROVEN as NEWS_NOT_PROVEN
from mediaman.domain.engine.news_server import PROBLEM as NEWS_SERVER_PROBLEM

Level = Literal["setup", "stop", "warn", "wait"]
State = Literal["ready", "setup", "stop", "care", "trial"]
Kind = Literal["movie", "tv", "anime"]
#: How NZBGet took being asked. ``silent`` is no usable answer.
NzbgetAnswer = Literal[
    "ok", "silent", "name", "refused", "login", "add_only", "password_unreadable"
]
#: Why finished downloads cannot be put in the library.
CannotFileFor = Literal["no_folder", "not_unpacked", "not_writable", "not_filed"]
LibraryTrouble = Literal[
    "category_missing",
    "folder_unseen",
    "not_writable",
    "folder_missing",
    "folder_slow",
    "folder_checking",
    "library_away",
]

#: Every code, with the part of a download it stops and what it is about.
_CODES: dict[str, tuple[str, str]] = {
    "not_started": ("get", "engine"),
    "no_nzbget": ("get", "nzbget"),
    "no_indexer": ("find", "indexer"),
    "no_folders": ("file", "folder"),
    "no_tmdb": ("find", "tmdb"),
    "nzbget_off": ("get", "nzbget"),
    "indexers_off": ("find", "indexer"),
    "nzbget_down": ("get", "nzbget"),
    "nzbget_never": ("get", "nzbget"),
    "nzbget_address": ("get", "nzbget"),
    "nzbget_login": ("get", "nzbget"),
    "nzbget_password_unreadable": ("get", "nzbget"),
    "nzbget_no_history": ("get", "nzbget"),
    "nzbget_paused": ("get", "nzbget"),
    "nzbget_news_server": ("get", "nzbget"),
    "nzbget_no_news": ("get", "nzbget"),
    "nzbget_news_unproven": ("get", "nzbget"),
    "nzbget_renames": ("get", "nzbget"),
    "nzbget_second": ("get", "nzbget"),
    "indexer_key": ("find", "indexer"),
    "indexer_key_unreadable": ("find", "indexer"),
    "indexer_address": ("find", "indexer"),
    "indexer_never": ("find", "indexer"),
    "indexer_down": ("find", "indexer"),
    "indexer_limited": ("find", "indexer"),
    "indexer_used_up": ("find", "indexer"),
    "indexer_fault": ("find", "indexer"),
    "indexer_expiring": ("find", "indexer"),
    "indexer_expired": ("find", "indexer"),
    "category_missing": ("file", "library"),
    "folder_unseen": ("file", "folder"),
    "not_writable": ("file", "folder"),
    "folder_missing": ("file", "folder"),
    "folder_slow": ("file", "folder"),
    "folder_checking": ("file", "folder"),
    "library_away": ("file", "folder"),
    "may_not_delete": ("file", "folder"),
    "not_moved_over": ("file", "engine"),
    "cannot_file": ("file", "folder"),
}
CODES = tuple(_CODES)

#: What the gaps of setup are called here.
_GAPS = {
    "client": "no_nzbget",
    "client_off": "nzbget_off",
    "indexer": "no_indexer",
    "indexer_off": "indexers_off",
    "tmdb": "no_tmdb",
}
_GAP_TEXTS = {
    "no_nzbget": "No download client is set up, so nothing can be downloaded. Add NZBGet in"
    " Settings, Downloading.",
    "nzbget_off": "The download client is switched off, so nothing can be downloaded. Switch it"
    " on in Settings, Downloading.",
    "no_indexer": "No indexer is set up, so nothing can be found to download. Add one in"
    " Settings, Downloading.",
    "indexers_off": "No indexer is switched on, so nothing can be found to download. Switch one"
    " on in Settings, Downloading.",
    "no_tmdb": "No TMDB key is saved, so no new film or show can be added. Save a TMDB API Read"
    " Token in Settings, under Integrations.",
}
#: The indexer troubles that stay until someone does something.
_NEEDS_SOMEONE = frozenset(
    {
        "indexer_key",
        "indexer_key_unreadable",
        "indexer_address",
        "indexer_never",
        "indexer_fault",
    }
)
_RANK = {"stop": 0, "setup": 1, "warn": 2, "wait": 3}
#: Among what is still to be set up: NZBGet first, then folders, then the indexer.
_SETUP_STEPS = {"engine": -1, "nzbget": 0, "library": 1, "folder": 1}
_EXPIRY_WARNS_DAYS = 30
_NAME_GONE_AFTER = timedelta(hours=24)
_CANNOT_FILE = {
    "no_folder": "A folder that finished downloads go through can’t be used, so nothing gets into the"
    " library. Check NZBGet’s category folders and the folder names in Settings, Downloading.",
    "not_unpacked": "NZBGet doesn’t unpack what it downloads, so nothing gets into the library. Check"
    " Unpack in NZBGet under Settings, Unpack.",
    "not_writable": "mediaman can’t write to {path}, so finished downloads don’t get into the"
    " library. Check the disk and the folder’s permissions.",
    "not_filed": "Finished downloads can’t be put in the library. Check the library’s disk, and the"
    " folder NZBGet and mediaman share.",
}
#: The troubles of a library's folder that say as much of a download that cannot be put there.
_SAYS_AS_MUCH = frozenset({"not_writable", "folder_unseen", "folder_missing"})
_KIND_WORDS = {"movie": "films", "tv": "TV", "anime": "anime"}


@dataclass(frozen=True)
class Problem:
    code: str
    level: Level
    at: str
    about: str
    text: str
    id: int | None = None
    name: str | None = None
    kinds: tuple[str, ...] = ()
    worked: bool = False
    since: datetime | None = None
    until: datetime | None = None
    what: str | None = None
    path: str | None = None
    days: int | None = None
    #: Each library's own folder, where the problem has several and ``path`` names only one.
    folders: tuple[tuple[str, str], ...] = ()
    #: Set where mediaman could not write to the folder when it was chosen.
    asks: Asks | None = None


def as_json(problem: Problem) -> dict[str, Any]:
    """*problem* as the pages are told it."""
    out = asdict(problem)
    out.update(
        since=problem.since and problem.since.isoformat(),
        until=problem.until and problem.until.isoformat(),
        kinds=list(problem.kinds),
    )
    return out


@dataclass(frozen=True)
class IndexerFacts:
    id: int
    name: str
    #: Switched on, with search or the feed on.
    in_use: bool
    #: Its key cannot be opened, or none is saved.
    key_unreadable: bool
    #: It has answered before at this address.
    worked: bool
    #: It has answered before with this key.
    key_worked: bool = False
    #: None when it was last asked with success, or never.
    failure: IndexerFailure | None = None
    #: The failure in plain words, as the end of a sentence.
    why: str = ""
    since: datetime | None = None
    #: When it last failed.
    failed_last: datetime | None = None
    until: datetime | None = None
    #: The daily limit used up today: "searches" or "downloads".
    used_up: str | None = None
    #: Days until it runs out; negative once it has.
    days: int | None = None


@dataclass(frozen=True)
class NzbgetFacts:
    answer: NzbgetAnswer
    #: It has answered before at this address.
    worked: bool
    #: It has answered before with this login.
    login_worked: bool = False
    answered_at: datetime | None = None
    paused: bool = False
    #: It paused itself for want of room, and is resumed once there is enough.
    paused_for_room: bool = False
    #: NZBGet holds back what it does after a download, which a resume does not end.
    post_paused: bool = False
    history_days: int | None = None
    #: NZBGet names what it unpacks after the download, where its own name is scrambled.
    renames: bool = False
    #: A news server is entered in it.
    news: bool = True
    #: It gets nothing from its news server.
    news_server_down: bool = False
    #: That was forgotten on an admin's word, and no article has got through since.
    news_unproven: bool = False


@dataclass(frozen=True)
class LibraryFacts:
    kind: Kind
    #: Where new titles of the kind go; None when no folder is chosen.
    folder: str | None
    trouble: LibraryTrouble | None = None
    #: The folder in trouble; for ``folder_unseen`` as NZBGet names it.
    path: str | None = None
    #: For ``library_away``, what a person is told of it.
    why: str = ""
    #: The folder away is not the one new files go to, so they are filed all the same.
    other: bool = False


@dataclass(frozen=True)
class CannotFile:
    """Downloads of several titles in a row that could not be put in the library for one cause."""

    what: CannotFileFor
    #: When the first of them was sent.
    since: datetime | None
    kinds: tuple[Kind, ...]
    #: The library folder of the latest of them; None where it has none.
    path: str | None = None


@dataclass(frozen=True)
class Facts:
    mode: str
    now: datetime
    #: The engine should be running and is not.
    not_started: bool = False
    #: What setup still lacks, of "client", "client_off", "indexer", "indexer_off" and
    #: "tmdb".
    gaps: tuple[str, ...] = ()
    #: In the order they are asked.
    indexers: tuple[IndexerFacts, ...] = ()
    #: The download client in use; None when none is switched on.
    nzbget: NzbgetFacts | None = None
    #: Another download client is saved as well.
    second_client: bool = False
    libraries: tuple[LibraryFacts, ...] = ()
    cannot_file: CannotFile | None = None
    #: Plex is connected.
    plex: bool = True
    #: Library folders mediaman may not delete from, each with its kind.
    may_not_delete: tuple[tuple[Kind, str], ...] = ()
    #: Why rows of Sonarr and Radarr were not moved over.
    not_moved_over: str | None = None


def judge(facts: Facts) -> list[Problem]:
    """Every problem the facts show, the one to deal with first at the front."""
    gaps = [_GAPS[gap] for gap in facts.gaps]
    found = []
    if facts.not_started:
        found.append(
            _problem(
                "not_started",
                "stop",
                "Downloading didn’t start. Restart mediaman where it’s installed.",
            )
        )
    found += [_gap(code) for code in gaps if code == "nzbget_off"]
    if facts.nzbget is not None:
        found += _nzbget(facts.nzbget)
    found += _indexers(facts.indexers, facts.now)
    found += _libraries(facts.libraries)
    if facts.cannot_file is not None:
        found += _cannot_file(facts.cannot_file, found)
    if facts.nzbget is not None and facts.nzbget.renames:
        found.append(
            _problem(
                "nzbget_renames",
                "warn",
                "NZBGet can lose episodes from a season pack: it gives files with scrambled names"
                " the name of the download, so each one replaces the last. Set RenameAfterUnpack"
                " to no in NZBGet under Settings, Download queue.",
                worked=facts.nzbget.worked,
            )
        )
    if facts.may_not_delete:
        kinds = tuple(dict.fromkeys(kind for kind, _ in facts.may_not_delete))
        paths = [path for _, path in facts.may_not_delete]
        found.append(
            _problem(
                "may_not_delete",
                "warn",
                f"mediaman may not delete from {', '.join(paths)}, so it cannot replace a file"
                " there with a better one. Add them to the folders it may delete from"
                " (MEDIAMAN_DELETE_ROOTS in your container settings).",
                kinds=kinds,
                path=paths[0],
                folders=facts.may_not_delete,
            )
        )
    if facts.not_moved_over:
        found.append(_problem("not_moved_over", "wait", facts.not_moved_over))
    if facts.second_client:
        found.append(
            _problem(
                "nzbget_second",
                "wait",
                "More than one download client is saved; mediaman uses one of them.",
            )
        )
    found += [_gap(code) for code in gaps if code != "nzbget_off"]
    if facts.libraries and not any(
        lib.folder for lib in facts.libraries if lib.kind in ("movie", "tv")
    ):
        found.append(
            _problem(
                "no_folders",
                "setup",
                "No library folder is chosen, so there is nowhere to file films and shows.",
                what=None if facts.plex else "plex",
            )
        )
    return _ordered(found)


def state(facts: Facts, problems: Iterable[Problem]) -> State:
    """The verdict: from the first problem that does not pass by itself."""
    if facts.mode == "shadow":
        return "trial"
    for problem in problems:
        if problem.level == "warn":
            return "care"
        if problem.level != "wait":
            return problem.level
    return "ready"


def _ordered(problems: list[Problem]) -> list[Problem]:
    """The worst level first; the order of setting up sorts within a level."""
    setting_up = any(p.level == "setup" for p in problems)

    def place(problem: Problem) -> tuple[bool, int, int, bool]:
        step = 0
        if setting_up:
            step = 2 if problem.code == "no_indexer" else _SETUP_STEPS.get(problem.about, 3)
        expiry = problem.code in ("indexer_expiring", "indexer_expired")
        return (problem.level == "wait", _RANK[problem.level], step, expiry)

    return sorted(problems, key=place)


def _problem(
    code: str,
    level: Level,
    text: str,
    *,
    id: int | None = None,
    name: str | None = None,
    kinds: tuple[str, ...] = (),
    worked: bool = False,
    since: datetime | None = None,
    until: datetime | None = None,
    what: str | None = None,
    path: str | None = None,
    days: int | None = None,
    folders: tuple[tuple[str, str], ...] = (),
) -> Problem:
    at, about = _CODES[code]
    return Problem(
        code,
        level,
        at,
        about,
        text,
        id,
        name,
        kinds,
        worked,
        since,
        until,
        what,
        path,
        days,
        folders,
    )


def _gap(code: str) -> Problem:
    level: Level = "stop" if code in ("nzbget_off", "indexers_off") else "setup"
    return _problem(code, level, _GAP_TEXTS[code])


def _nzbget(client: NzbgetFacts) -> list[Problem]:
    def stop(code: str, text: str, what: str | None = None) -> Problem:
        worked = client.login_worked if code == "nzbget_login" else client.worked
        return _problem(code, "stop", text, what=what, worked=worked, since=client.answered_at)

    answer = client.answer
    # A name that has worked and is not found now is something stopped, not a slip in it.
    if answer == "name" and client.worked:
        answer = "silent"
    match answer:
        case "password_unreadable":
            return [
                stop(
                    "nzbget_password_unreadable",
                    "The saved password of NZBGet cannot be read; enter it again.",
                )
            ]
        case "silent":
            code = "nzbget_down" if client.worked else "nzbget_never"
            return [stop(code, CLIENT_NOT_ANSWERING)]
        case "name" | "refused" as what:
            why = "cannot be found" if what == "name" else "is one mediaman may not connect to"
            return [
                stop(
                    "nzbget_address",
                    f"The address of NZBGet {why}, so nothing downloads or imports. Check it in"
                    " Settings, Downloading.",
                    what,
                )
            ]
        case "login":
            return [
                stop(
                    "nzbget_login",
                    "NZBGet turns mediaman’s login away, so nothing downloads or imports. Check"
                    " its user name and password in Settings, Downloading.",
                    "wrong",
                )
            ]
        case "add_only":
            return [
                stop(
                    "nzbget_login",
                    "NZBGet’s login may only add downloads, so nothing can be followed or"
                    " imported. Use its full or restricted login, in Settings, Downloading.",
                    "add_only",
                )
            ]
    found = []
    if client.history_days == 0:
        found.append(
            stop(
                "nzbget_no_history",
                "NZBGet keeps no history (KeepHistory is 0), so finished downloads vanish before"
                " mediaman can file them. Set it above 0 in NZBGet under Settings, Download"
                " queue.",
            )
        )
    if client.post_paused:
        found.append(
            stop(
                "nzbget_paused",
                "NZBGet has paused what it does after a download, so nothing is filed. Resume it"
                " in NZBGet; its settings may hold an error.",
                "post",
            )
        )
    elif client.paused and client.paused_for_room:
        found.append(
            stop(
                "nzbget_paused",
                "NZBGet paused itself as its disk is full. It goes on by itself once there is room.",
                "space",
            )
        )
    elif client.paused:
        found.append(stop("nzbget_paused", CLIENT_PAUSED))
    if not client.news:
        found.append(
            stop(
                "nzbget_no_news",
                "NZBGet has no news server yet, so it has nowhere to download from. Enter one in"
                " NZBGet under Settings, News-Servers.",
            )
        )
    elif client.news_server_down:
        found.append(stop("nzbget_news_server", NEWS_SERVER_PROBLEM))
    elif client.news_unproven:
        found.append(_problem("nzbget_news_unproven", "warn", NEWS_NOT_PROVEN))
    return found


def _trouble(indexer: IndexerFacts) -> str | None:
    """The code of what keeps *indexer* from being asked with success; None when nothing does."""
    if indexer.key_unreadable:
        return "indexer_key_unreadable"
    match indexer.failure:
        case "key":
            return "indexer_key"
        case "name" | "refused" | "path":
            return "indexer_address"
        case "fault":
            return "indexer_fault"
        case "silent" if not indexer.worked:
            return "indexer_never"
    if indexer.used_up:
        return "indexer_used_up"
    match indexer.failure:
        case "silent":
            return "indexer_down"
        case "limited":
            return "indexer_limited"
    return None


def _indexers(indexers: Iterable[IndexerFacts], now: datetime) -> list[Problem]:
    asked = [
        replace(i, failure="silent", why="its site is not answering")
        # A name missed again a day after it was first missed has moved or gone, which only a
        # person can put right.
        if i.failure == "name"
        and i.worked
        and not (i.since and i.failed_last and i.failed_last - i.since >= _NAME_GONE_AFTER)
        else i
        for i in indexers
        if i.in_use
    ]
    in_use = [(i, _trouble(i)) for i in asked]
    # A trouble stops downloading only when no other indexer works.
    none_works = all(trouble for _, trouble in in_use)
    midnight = datetime.combine(now.astimezone(UTC).date() + timedelta(days=1), time(), UTC)
    found = []
    for indexer, code in in_use:
        name = indexer.name
        if code is not None:
            level: Level = "stop" if none_works else "warn" if code in _NEEDS_SOMEONE else "wait"
            until = indexer.until if indexer.until and indexer.until > now else None
            since = indexer.since
            what = None
            if code == "indexer_key_unreadable":
                text = f"The saved key of {name} cannot be read; enter it again."
                since = until = None
            elif code == "indexer_used_up":
                what, since, until = indexer.used_up, None, midnight
                text = DAILY_LIMIT.format(name=name, what=what)
            else:
                if code == "indexer_address":
                    what = indexer.failure
                text = INDEXER_DOWN.format(name=name, why=indexer.why)
            found.append(
                _problem(
                    code,
                    level,
                    text,
                    id=indexer.id,
                    name=name,
                    worked=indexer.key_worked if code == "indexer_key" else indexer.worked,
                    since=since,
                    until=until,
                    what=what,
                )
            )
        days = indexer.days
        if days is None or days > _EXPIRY_WARNS_DAYS or code in _NEEDS_SOMEONE:
            continue
        if days < 0:
            when = f"ran out {_days(-days)} ago"
        else:
            when = f"runs out in {_days(days)}" if days else "runs out today"
        found.append(
            _problem(
                "indexer_expired" if days < 0 else "indexer_expiring",
                "warn",
                f"{name} {when}.",
                id=indexer.id,
                name=name,
                worked=indexer.worked,
                days=days,
            )
        )
    return found


def _cannot_file(stopped: CannotFile, found: Iterable[Problem]) -> list[Problem]:
    """That downloads cannot be put in the library; none where a problem of *found* says so."""
    for problem in found:
        kinds = {"tv" if kind == "anime" else kind for kind in problem.kinds}
        says = problem.code in _SAYS_AS_MUCH and stopped.what != "not_unpacked"
        if says and kinds & set(stopped.kinds):
            return []
    path = stopped.path if stopped.what == "not_writable" else None
    text = _CANNOT_FILE[stopped.what].format(path=path or "the library folder")
    return [
        _problem(
            "cannot_file",
            "stop",
            text,
            kinds=stopped.kinds,
            since=stopped.since,
            what=stopped.what,
            path=path,
        )
    ]


def _days(count: int) -> str:
    return "1 day" if count == 1 else f"{count} days"


def _libraries(libraries: tuple[LibraryFacts, ...]) -> list[Problem]:
    in_use = {lib.kind for lib in libraries if lib.folder}
    waiting = ("folder_slow", "folder_checking")
    troubled = {
        lib.kind
        for lib in libraries
        if lib.folder and lib.trouble not in (None, *waiting) and not lib.other
    }
    silent = {lib.kind for lib in libraries if lib.folder and lib.trouble in waiting}
    # Nothing can be filed once every library in use is in some trouble, of whatever kind.
    level: Level = "stop" if in_use <= troubled | silent else "warn"
    by_code: dict[tuple[str, str | None], list[LibraryFacts]] = {}
    for lib in libraries:
        if lib.folder and lib.trouble:
            # Each disk that is away is told of by itself: its own folder has to come back.
            apart_by = lib.path if lib.trouble == "library_away" else None
            by_code.setdefault((lib.trouble, apart_by), []).append(lib)
    found = []
    for (code, _), group in by_code.items():
        kinds = tuple(lib.kind for lib in group)
        folders = "folder" if len(kinds) == 1 else "folders"
        path = group[0].path
        words = " and ".join(_KIND_WORDS[kind] for kind in kinds)
        apart: tuple[tuple[str, str], ...] = ()
        if code == "folder_unseen" and len(group) > 1:
            # One question for the folder they share; with none, each library's page asks its own.
            theirs = [lib.path or "" for lib in group]
            if shared := shared_folder(theirs):
                path = shared
            else:
                apart = tuple(zip(kinds, theirs, strict=True))
        looked = path
        if code in ("folder_slow", "folder_checking") and len(group) > 1:
            apart = tuple((lib.kind, lib.path or "") for lib in group)
            looked = " and ".join(dict.fromkeys(folder for _, folder in apart))
        text = {
            "category_missing": f"NZBGet has no category for {words}. Add it in NZBGet under"
            " Settings, Categories.",
            "folder_unseen": f"mediaman cannot see {path}, where NZBGet puts finished {words}."
            " Check the folder mounts and folder names.",
            "not_writable": f"mediaman may not write in {path}, so it cannot file {words} there.",
            "folder_missing": f"mediaman cannot find {path}, so it cannot file {words} there."
            " Check the folder mounts.",
            "folder_slow": f"The disk of the {words} {folders} is slow to answer, so mediaman"
            f" cannot look at {looked}. Check that the disk is connected and running, then check"
            " again.",
            "library_away": group[0].why,
            "folder_checking": f"mediaman is still checking the {words} {folders}: the disk"
            f" has not answered for {looked} yet.",
        }[code]
        stops = level
        what = None
        if group[0].other:
            stops, what = "warn", "other"
        if code == "folder_slow":
            # A disk may yet answer: it stops only when no library folder answers at all.
            stops = "stop" if in_use <= silent else "warn"
        elif code == "folder_checking":
            stops = "warn"
        found.append(_problem(code, stops, text, kinds=kinds, path=path, folders=apart, what=what))
    return found
