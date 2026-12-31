"""What the Libraries section of Settings reads and saves: the quality rules, each library's
rules and folder, the files they reach and the folders on disk.

The read makes one bounded look at the disks, so a mount that hangs holds it two seconds at
most. A save is one transaction: a refusal stores nothing.
"""

from __future__ import annotations

import importlib
import json
import logging
import os
import shutil
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from mediaman.domain.engine import config_store
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.engine.library import places, store, wanted
from mediaman.domain.engine.live.config import media_roots
from mediaman.domain.engine.release import quality as q
from mediaman.domain.setup.progress import PENDING, SOURCE_KEY, read_progress
from mediaman.platform.db import write_transaction
from mediaman.platform.db.engine_schema import DEFAULT_PROFILE_NAMES
from mediaman.platform.storage import configured_delete_roots, delete_state
from mediaman.platform.storage.disk_reads import DiskReads
from mediaman.platform.storage.mounts import MountTable
from mediaman.shared.settings_reader import get_setting

logger = logging.getLogger(__name__)


def _disk_of(key: str) -> str | None:
    """The mount the folder of a look is on, told by the mount table alone."""
    return MountTable().point_led_to(os.path.normpath(key.removeprefix("\0")))


_disk_reads: DiskReads[Any] = DiskReads(4, _disk_of)

_MAX_FOUND = 20

#: The bounds of rules made from nothing: "Full HD".
_NEW_RULES = {
    "min_quality": q.HDTV_720P.name,
    "cutoff_quality": q.BLURAY_1080P.name,
    "max_quality": q.BLURAY_1080P.name,
}
_NULLABLE = frozenset({"preferred_language", "min_mb_per_min", "max_mb_per_min"})
_PROFILE_FLAGS = (
    "upgrades_allowed",
    "upgrade_revisions",
    "dolby_vision_allowed",
    "prefer_original_language",
    "refuse_without_preferred",
    "for_titles",
)
#: What a library is called while Plex cannot name it.
_UNNAMED = {"movie": "Film library", "tv": "TV library", "anime": "Anime library"}

# What a file of each quality usually takes, in MB (1024²) a minute of running time.
_CINEMA = (6, 16)
_SD = (6, 14)
_HD = (14, 32)
_FULL_HD = (25, 75)
_UHD_WEB = (100, 190)
_RATES: dict[q.Quality, tuple[int, int]] = {
    **dict.fromkeys((q.WORKPRINT, q.CAM, q.TELESYNC, q.TELECINE, q.REGIONAL, q.DVDSCR), _CINEMA),
    **dict.fromkeys(
        (q.SDTV, q.DVD, q.WEBDL_480P, q.WEBRIP_480P, q.BLURAY_480P, q.BLURAY_576P), _SD
    ),
    q.DVDR: (32, 56),
    **dict.fromkeys((q.HDTV_720P, q.WEBDL_720P, q.WEBRIP_720P), _HD),
    q.BLURAY_720P: (20, 45),
    **dict.fromkeys((q.HDTV_1080P, q.WEBDL_1080P, q.WEBRIP_1080P), _FULL_HD),
    q.BLURAY_1080P: (30, 75),
    q.REMUX_1080P: (160, 320),
    q.HDTV_2160P: (95, 160),
    **dict.fromkeys((q.WEBDL_2160P, q.WEBRIP_2160P), _UHD_WEB),
    q.BLURAY_2160P: (160, 400),
    q.REMUX_2160P: (360, 800),
}
#: A film's Blu-ray takes more than an episode's.
_FILM_RATES = {q.BLURAY_1080P: (40, 125)}


class Refused(Exception):
    """A change the page asked for that nothing is stored of."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int = 400,
        profile: str | None = None,
        library: str | None = None,
        **extra: object,
    ) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status
        self.extra = extra
        if profile is not None:
            self.extra["at"] = {"profile": profile}
        if library is not None:
            self.extra["at"] = {"library": library}


def _titles_kind(library_kind: str) -> q.Kind:
    return "movie" if library_kind == "movie" else "tv"


def _ranks(kind: q.Kind) -> config_store.Rank:
    return {
        x.name: tier for tier, held in enumerate(q.ladder(kind)) for x in held if x != q.UNKNOWN
    }.get


def qualities(kind: q.Kind) -> list[dict[str, Any]]:
    """Each quality of *kind*, worst first, with its tier and the MB a minute it takes."""
    rates = {**_RATES, **_FILM_RATES} if kind == "movie" else _RATES
    return [
        {"name": x.name, "tier": tier, "mb_min": list(rates[x])}
        for tier, held in enumerate(q.ladder(kind))
        for x in held
        if x != q.UNKNOWN
    ]


# === Folders on disk ===


def _read_folder(key: str, delete_roots: list[str]) -> Any:
    """What one look finds: a folder's facts, or for a key starting ``\\0`` its subfolders."""
    if key.startswith("\0"):
        with os.scandir(key[1:]) as entries:
            return [e.path for e in entries if not e.name.startswith(".") and e.is_dir()]
    if not os.path.isdir(key):
        return {"exists": False, "total_bytes": None, "free_bytes": None, "deletable": None}
    usage = shutil.disk_usage(key)
    return {
        "exists": True,
        "total_bytes": usage.total,
        "free_bytes": usage.free,
        "deletable": delete_state(key, delete_roots),
    }


def _look(keys: Iterable[str]) -> dict[str, Any]:
    """``_read_folder`` of each key, together; None for a disk that did not answer in time."""
    delete_roots = configured_delete_roots()
    return _disk_reads.read_all(dict.fromkeys(keys), lambda key: _read_folder(key, delete_roots))


#: What a person is told of a folder whose disk did not answer.
SILENT_DISK = "This folder’s disk doesn’t answer."


def typed_folder(conn: sqlite3.Connection, path: str) -> bool | None:
    """Whether a save would find a folder at a typed *path*; None when its disk does not answer."""
    if not path.startswith("/") or ".." in path.split("/") or any(ord(c) < 32 for c in path):
        return False
    return is_folder(conn, os.path.normpath(path))


def is_folder(conn: sqlite3.Connection, path: str) -> bool | None:
    """Whether *path* is a folder here; None where its disk does not answer, so nothing is
    known of it."""
    facts = _look([path])[path]
    return None if facts is None else bool(facts["exists"])


def _media_folders(conn: sqlite3.Connection) -> tuple[list[str], list[str]]:
    """The media folders mediaman already knows, and the keys that list their siblings."""
    known = [p for p in (os.path.normpath(r) for r in media_roots(conn)) if p != "/"]
    parents = dict.fromkeys(os.path.dirname(p) for p in known)
    return known, ["\0" + p for p in parents if p != "/"]


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _found(
    facts: Mapping[str, Any], known: list[str], listings: list[str], chosen: list[str]
) -> list[str]:
    """Folders that look like media and are not inside or around one already chosen."""
    candidates = [p for p in known if (facts[p] or {}).get("exists")]
    candidates += [p for key in listings for p in facts[key] or []]
    return sorted(
        p
        for p in set(candidates)
        if not os.path.basename(p).startswith(".")
        and not any(_within(p, root) or _within(root, p) for root in chosen)
    )[:_MAX_FOUND]


def guesses(
    conn: sqlite3.Connection,
    libraries: Sequence[tuple[str, str | None, str | None, list[str]]],
    *,
    kept: bool = True,
) -> dict[str, tuple[str | None, str | None]]:
    """For each ``(id, type, title, folders)`` Plex lists: the kind and the folder to offer.

    A folder is offered only to a library that has none saved. With *kept* off, nothing saved
    by library id is looked at: it is another server's.
    """
    saved = {s["plex_library_id"]: s for s in config_store.list_library_settings(conn) if kept}
    thresholds = get_setting(conn, "disk_thresholds", default={}) if kept else {}
    thresholds = thresholds if isinstance(thresholds, dict) else {}
    wanted_paths: dict[str, list[str]] = {}
    for library_id, _type, _title, folders in libraries:
        if (saved.get(library_id) or {}).get("root_folder_id") is not None:
            continue
        cfg = thresholds.get(library_id)
        ours = cfg.get("path") if isinstance(cfg, dict) else None
        paths = [ours.strip()] if isinstance(ours, str) else []
        wanted_paths[library_id] = [
            os.path.normpath(p) for p in [*paths, *folders] if p.startswith("/")
        ]
    facts: dict[str, Any] = {}
    found: list[str] = []
    if wanted_paths:
        known, listings = _media_folders(conn)
        chosen = [r["path"] for r in store.list_root_folders(conn)]
        facts = _look([*(p for ps in wanted_paths.values() for p in ps), *known, *listings])
        found = _found(facts, known, listings, chosen)

    out: dict[str, tuple[str | None, str | None]] = {}
    for library_id, plex_type, title, _folders in libraries:
        kind = {"movie": "movie", "show": "tv"}.get(plex_type or "")
        if kind == "tv" and "anime" in (title or "").casefold():
            kind = "anime"
        paths = wanted_paths.get(library_id, [])
        names = {os.path.basename(p).casefold() for p in paths}
        here = [p for p in paths if p != "/" and (facts[p] or {}).get("exists")]
        here += [p for p in found if os.path.basename(p).casefold() in names]
        out[library_id] = (kind, here[0] if here else None)
    return out


# === The read ===


def _profiles(conn: sqlite3.Connection, settings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    used_by: dict[int, list[dict[str, Any]]] = {}
    for row in conn.execute(
        "SELECT 'tv' AS kind, id, title, profile_id FROM engine_series WHERE profile_id IS NOT NULL"
        " UNION ALL SELECT 'movie', id, title, profile_id FROM engine_movies"
        " WHERE profile_id IS NOT NULL ORDER BY title"
    ):
        used_by.setdefault(row["profile_id"], []).append(
            {"kind": row["kind"], "id": row["id"], "name": row["title"]}
        )
    out = []
    for profile in config_store.list_profiles(conn):
        libraries = [s["plex_library_id"] for s in settings if s["profile_id"] == profile["id"]]
        titles = used_by.get(profile["id"], [])
        own = len(libraries) == 1 and not titles and not profile["for_titles"]
        del profile["page_made"]  # the save's own business
        out.append(
            {
                **profile,
                **{flag: bool(profile[flag]) for flag in _PROFILE_FLAGS},
                "own_of": libraries[0] if own else None,
                "libraries": libraries,
                "titles": titles,
            }
        )
    return out


def _stock(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """The files there are, by library, a title's own rules and quality (null when unknown,
    which is never replaced). ``files`` counts them all; the rest only what a sweep looks at."""
    episodes = wanted._EPISODES_WHERE.removeprefix(" WHERE ")
    movies = wanted._MOVIES_WHERE.removeprefix(" WHERE ")
    # rationale: every fragment is a constant of this package; nothing from a request.
    rows = conn.execute(
        "SELECT kind, library, own, quality, COUNT(*) AS files, SUM(looked) AS wanted,"
        " CAST(ROUND(TOTAL(looked * bytes)) AS INTEGER) AS bytes,"
        " SUM(looked * minutes) AS minutes FROM ("
        "SELECT 'tv' AS kind, s.plex_library_id AS library, s.profile_id AS own,"
        " CASE WHEN f.quality_known = 1 THEN f.quality_name END AS quality,"
        f" ({episodes}) AS looked,"
        # a file of several episodes is split over them
        " f.size_bytes * 1.0 / COUNT(*) OVER (PARTITION BY e.file_id) AS bytes,"
        " COALESCE(e.runtime_minutes, s.runtime_minutes, 45) AS minutes"
        f"{wanted._EPISODES_FROM} JOIN engine_episode_files f ON f.id = e.file_id"
        " UNION ALL SELECT 'movie', m.plex_library_id, m.profile_id,"
        " CASE WHEN f.quality_known = 1 THEN f.quality_name END,"
        f" ({movies}), f.size_bytes, COALESCE(m.runtime_minutes, 110)"
        f"{wanted._MOVIES_FROM} JOIN engine_movie_files f ON f.id = m.file_id"
        ") GROUP BY kind, library, own, quality"  # nosec B608
    )
    return [dict(row) for row in rows]


def _on_disks(
    conn: sqlite3.Connection, settings: list[dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """For each library, by id: how many disks it has a folder on and the bytes of its files."""
    held = places.disks(conn)
    sizes: dict[str, int] = {}
    for library, size in conn.execute(
        "SELECT m.plex_library_id, f.size_bytes FROM engine_movies m"
        " JOIN engine_movie_files f ON f.id = m.file_id"
        " UNION ALL SELECT s.plex_library_id, f.size_bytes FROM engine_series s"
        " JOIN engine_episode_files f ON f.series_id = s.id"
        " WHERE f.id IN (SELECT file_id FROM engine_episodes)"
    ):
        sizes[library] = sizes.get(library, 0) + (size or 0)
    out = {}
    for s in settings:
        library = s["plex_library_id"]
        on = [
            d.name
            for d in held
            if any(r.id == s["root_folder_id"] or r.library == library for r in d.roots)
        ]
        out[library] = {
            "disks": len(on),
            "shared": len(on) > 1,
            "on": on[0] if len(on) == 1 else None,
            "bytes": sizes.get(library, 0),
        }
    return out


def _follows_only_new(conn: sqlite3.Connection) -> bool:
    """Whether a library newly set up follows only what is new: once setup has read Plex into
    the library, and while it still is to. An install that finished before that keeps fetching
    everything."""
    return (
        get_setting(conn, config_store.READ_LIBRARIES_KEY, default=None) is not None
        or not read_progress(conn)["finished"]
        or get_setting(conn, SOURCE_KEY, default=None) == PENDING
    )


def read(conn: sqlite3.Connection) -> dict[str, Any]:
    """Everything the page shows that is kept on this machine."""
    settings = config_store.list_library_settings(conn)
    roots = store.list_root_folders(conn)
    mappings = config_store.list_path_mappings(conn)
    facts = _look([*(r["path"] for r in roots), *(m["local_prefix"] for m in mappings)])
    unread = dict.fromkeys(("exists", "total_bytes", "free_bytes", "deletable"))

    titles_in: dict[int, int] = dict(
        conn.execute(
            "SELECT root_folder_id, COUNT(*) FROM (SELECT root_folder_id FROM engine_series"
            " UNION ALL SELECT root_folder_id FROM engine_movies) GROUP BY root_folder_id"
        ).fetchall()
    )
    clients = conn.execute(
        "SELECT id, name, enabled FROM engine_download_clients ORDER BY id"
    ).fetchall()
    client_names = {c["id"]: c["name"] for c in clients}
    # A request goes to the first library of its kind with a folder, in this list's order.
    first: dict[str, str] = {}
    for s in settings:
        if s["root_folder_id"] is not None:
            first.setdefault(s["kind"], s["plex_library_id"])
    on_disks = _on_disks(conn, settings)
    return {
        # What a library nobody chose for will follow once saved.
        "follow_new": _follows_only_new(conn),
        "qualities": {kind: qualities(kind) for kind in ("tv", "movie")},
        "profiles": _profiles(conn, settings),
        "libraries": [
            {
                **s,
                **on_disks[s["plex_library_id"]],
                "takes_requests": first.get(s["kind"]) == s["plex_library_id"],
            }
            for s in settings
        ],
        "roots": [
            {
                **dict(r),
                **(facts[r["path"]] or unread),
                "libraries": [
                    s["plex_library_id"] for s in settings if s["root_folder_id"] == r["id"]
                ],
                "titles": titles_in.get(r["id"], 0),
            }
            for r in roots
        ],
        "stock": _stock(conn),
        "mappings": [
            {
                **m,
                "client": client_names.get(m["client_id"]),
                "exists": (facts[m["local_prefix"]] or unread)["exists"],
            }
            for m in mappings
        ],
        "client": next(({"id": c["id"], "name": c["name"]} for c in clients if c["enabled"]), None),
    }


def _laid_over(raw: str | None) -> dict[str, Any]:
    """What a title's overrides say: the two fields anything writes there."""
    try:
        changes = json.loads(raw or "{}")
    except ValueError:
        return {}
    if not isinstance(changes, dict):
        return {}
    return {k: changes[k] for k in ("refused_terms", "dolby_vision_allowed") if k in changes}


#: How many titles one search answers with.
PAGE = 20


def titles(
    conn: sqlite3.Connection, term: str | None = None, *, ref: str | None = None, offset: int = 0
) -> list[dict[str, Any]]:
    """The titles whose rules, or what is laid over them, are not their library's; with *term*,
    instead, the titles whose name holds it, those that start with it first, from *offset*: up to
    PAGE of them and one more where others follow, every title for an empty *term*; and with *ref*
    that title alone.
    ``profile_id`` is None for a title that follows its library, ``overrides`` for one with
    nothing laid over."""
    libraries = {
        s["plex_library_id"]: s["profile_id"] for s in config_store.list_library_settings(conn)
    }
    rules = {p["id"]: p for p in config_store.list_profiles(conn)}
    wanted_name = (term or "").casefold()
    out = []
    for row in conn.execute(
        "SELECT 'tv' AS kind, tmdb_id, title, year, plex_library_id, profile_id, profile_overrides"
        " FROM engine_series UNION ALL SELECT 'movie', tmdb_id, title, year, plex_library_id,"
        " profile_id, profile_overrides FROM engine_movies"
    ):
        its_ref = f"tmdb-{row['kind']}-{row['tmdb_id']}"
        if ref is not None and its_ref != ref:
            continue
        followed = libraries.get(row["plex_library_id"])
        own = row["profile_id"]
        if own == followed:
            own = None
        overrides = _laid_over(row["profile_overrides"])
        library = rules.get(followed)
        differs = own is not None or (
            library is not None and any(library[k] != v for k, v in overrides.items())
        )
        if ref is None and (
            not differs if term is None else wanted_name not in row["title"].casefold()
        ):
            continue
        out.append(
            {
                "ref": its_ref,
                "kind": row["kind"],
                "name": row["title"],
                "year": row["year"],
                "library": row["plex_library_id"],
                "profile_id": own,
                "overrides": overrides or None,
            }
        )
    out.sort(key=lambda t: (not t["name"].casefold().startswith(wanted_name), t["name"].casefold()))
    return out if term is None else out[offset : offset + PAGE + 1]


def delete_title_rules(conn: sqlite3.Connection, profile_id: int) -> bool:
    """Delete rules made for single titles that nothing uses; False where these are not such."""
    with write_transaction(conn):
        profile = config_store.get_profile(conn, profile_id)
        if (
            profile is None
            or not profile["for_titles"]
            or config_store.profile_used(conn, profile_id)
        ):
            return False
        config_store.delete_profile(conn, profile_id)
    return True


# === The save ===


def _default_profile(conn: sqlite3.Connection, kind: q.Kind) -> int | None:
    name = DEFAULT_PROFILE_NAMES[kind]
    return next(
        (
            p["id"]
            for p in config_store.list_profiles(conn)
            if p["kind"] == kind and p["name"] == name
        ),
        None,
    )


def _free_name(conn: sqlite3.Connection, wanted_name: str) -> str:
    taken = {p["name"] for p in config_store.list_profiles(conn)}
    name, n = wanted_name[:100], 1
    while name in taken:
        n += 1
        name = f"{wanted_name[:95]} {n}"
    return name


def _copy(profile: Mapping[str, Any]) -> dict[str, Any]:
    """The rules of *profile*, without its name."""
    own = ("id", "name", "kind", "for_titles", "page_made")
    return {k: v for k, v in profile.items() if k not in own}


class _Save:
    """One save, inside its transaction."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        profiles: list[dict[str, Any]],
        libraries: list[dict[str, Any]],
        names: Mapping[str, str],
    ) -> None:
        self.conn = conn
        self.names = names
        self.entries = {e["plex_library_id"]: e for e in libraries}
        self.before = {s["plex_library_id"]: s for s in config_store.list_library_settings(conn)}
        self.rules_before = {p["id"]: p for p in config_store.list_profiles(conn)}
        self.keys = {p["key"] for p in profiles}
        #: The ids the new keys became, and the new key meant for each library.
        self.made: dict[str, int] = {}
        self.own: dict[str, str] = {}
        # Rules a library is given by this save are not free for another to take over.
        self.claimed = {int(e["profile"]) for e in libraries if (e.get("profile") or "").isdigit()}

    def _kind_of(self, library_id: str) -> str | None:
        entry = self.entries.get(library_id) or {}
        return entry.get("kind") or (self.before.get(library_id) or {}).get("kind")

    def _current(self, library_id: str, kind: q.Kind) -> dict[str, Any] | None:
        """The rules the library has now, when they suit *kind*."""
        profile_id = (self.before.get(library_id) or {}).get("profile_id")
        profile = None if profile_id is None else self.rules_before.get(profile_id)
        return profile if profile is not None and profile["kind"] == kind else None

    def first_rules(
        self, library_id: str, kind: q.Kind, fields: dict[str, Any], key: str | None
    ) -> int:
        """Rules for a library that has none: its kind's default ones when nobody uses them,
        else a copy, so that no unused set is left over."""
        default = _default_profile(self.conn, kind)
        if (
            default is not None
            and default not in self.claimed
            and not config_store.profile_used(self.conn, default)
        ):
            self.claimed.add(default)
            self.update(default, fields, key)
            return default
        base = _NEW_RULES if default is None else _copy(self.rules_before[default])
        return self.add(kind, base, fields, library_id, key)

    def add(
        self,
        kind: q.Kind,
        base: Mapping[str, Any],
        changes: dict[str, Any],
        library_id: str | None,
        key: str | None,
    ) -> int:
        """New rules: *base* with *changes* laid over it."""
        fields = {**base, **changes}
        name = fields.pop("name", None)
        if name is None and library_id is not None:
            library_kind = self._kind_of(library_id) or kind
            name = _free_name(self.conn, self.names.get(library_id) or _UNNAMED[library_kind])
            # A copy nobody named or changed is the page's to delete once it is left.
            fields["page_made"] = all(base.get(k) == v for k, v in changes.items())
        if name is None:
            raise Refused("invalid_profile", "Give the rules a name.", profile=key)
        try:
            return config_store.add_profile(
                self.conn, name=name, kind=kind, rank=_ranks(kind), **fields
            )
        except ValueError as exc:
            raise Refused("invalid_profile", str(exc), profile=key) from exc
        except sqlite3.IntegrityError as exc:
            raise Refused(
                "name_taken", "Rules with this name exist already.", status=409, profile=key
            ) from exc

    def update(self, profile_id: int, changes: dict[str, Any], key: str | None) -> None:
        current = config_store.get_profile(self.conn, profile_id)
        if current is None:
            raise Refused("not_found", "These rules are gone.", status=404, profile=key)
        kind = changes.get("kind", current["kind"])
        try:
            config_store.update_profile(self.conn, profile_id, _ranks(kind), **changes)
        except config_store.ProfileInUse as exc:
            raise Refused("wrong_kind", str(exc), profile=key) from exc
        except ValueError as exc:
            raise Refused("invalid_profile", str(exc), profile=key) from exc
        except sqlite3.IntegrityError as exc:
            raise Refused(
                "name_taken", "Rules with this name exist already.", status=409, profile=key
            ) from exc

    def profile(self, sent: dict[str, Any]) -> None:
        fields = {k: v for k, v in sent.items() if v is not None or k in _NULLABLE}
        key = fields.pop("key")
        library_id = fields.pop("for_library", None)
        if key.isdigit():
            if fields.get("name") == "":
                raise Refused("invalid_profile", "Give the rules a name.", profile=key)
            self.update(int(key), fields, key)
            return
        if fields.get("name") == "":
            del fields["name"]  # a library's own rules are named after it
        kind = fields.pop("kind", None)
        if library_id is None:
            if kind is None:
                raise Refused("invalid_profile", "Say whether these are for films.", profile=key)
            fields = {**fields, "for_titles": True}
            self.made[key] = self.add(kind, _NEW_RULES, fields, None, key)
            return
        library_kind = self._kind_of(library_id)
        kind = kind or (None if library_kind is None else _titles_kind(library_kind))
        if kind is None:
            raise Refused("wrong_kind", "Choose what this library holds.", library=library_id)
        current = self._current(library_id, kind)
        if current is None:
            self.made[key] = self.first_rules(library_id, kind, fields, key)
        else:
            self.made[key] = self.add(kind, _copy(current), fields, library_id, key)
        self.own[library_id] = key

    def library(self, entry: dict[str, Any], root_id: int | None) -> None:
        library_id = entry["plex_library_id"]
        current = self.before.get(library_id) or {}
        kind = self._kind_of(library_id)
        if kind is None:
            raise Refused("wrong_kind", "Choose what this library holds.", library=library_id)
        titles = _titles_kind(kind)

        key = entry.get("profile") or self.own.get(library_id)
        if key is None:
            kept = self._current(library_id, titles)
            profile_id = kept["id"] if kept else self.first_rules(library_id, titles, {}, None)
        elif key in self.made:
            profile_id = self.made[key]
        else:
            profile_id = int(key) if key.isdigit() else None
        profile = None if profile_id is None else config_store.get_profile(self.conn, profile_id)
        if profile is None:
            raise Refused("not_found", "These rules are gone.", status=404, library=library_id)
        if profile["kind"] != titles:
            raise Refused("wrong_kind", f"This library needs {titles} rules.", library=library_id)

        if root_id is None:
            root = next(
                (r for r in store.list_root_folders(self.conn) if r["id"] == self._root(entry)),
                None,
            )
            if root is None and self._root(entry) is not None:
                raise Refused("not_found", "That folder is gone.", status=404, library=library_id)
            root_id = None if root is None else root["id"]
        else:
            root = next(r for r in store.list_root_folders(self.conn) if r["id"] == root_id)
        if root is not None and _titles_kind(root["kind"]) != titles:
            raise Refused(
                "wrong_kind", f"This library needs a {titles} folder.", library=library_id
            )
        # A library saved before without a folder may still be changed without one.
        if root_id is None and (not current or current["root_folder_id"] is not None):
            raise Refused(
                "no_folder",
                "mediaman doesn’t know where this library’s files are. Check that it sees the"
                " same folders as Plex, then try again.",
                library=library_id,
            )

        same_kind = current.get("kind") == kind
        config_store.set_library_settings(
            self.conn,
            library_id,
            kind=kind,
            profile_id=profile_id,
            root_folder_id=root_id,
            series_type_default=entry.get("series_type_default")
            or (current["series_type_default"] if same_kind else None)
            or ("anime" if kind == "anime" else "standard"),
            monitor_new=entry.get("monitor_new")
            or current.get("monitor_new")
            or (config_store.FOLLOWS_NEW[kind] if _follows_only_new(self.conn) else "all"),
        )

    def delete_left_rules(self) -> None:
        """Delete the rules libraries moved off that the page made for one and nobody has named
        or changed since, unless a library or a title still uses them."""
        for left in {s["profile_id"] for s in self.before.values()} - {None}:
            profile = config_store.get_profile(self.conn, left)
            if profile and profile["page_made"] and not config_store.profile_used(self.conn, left):
                config_store.delete_profile(self.conn, left)

    def keeps_folder(self, entry: dict[str, Any]) -> None:
        """Refuse a folder other than its own for a library that is set up."""
        library_id = entry["plex_library_id"]
        own = (self.before.get(library_id) or {}).get("root_folder_id")
        if own is None:
            return
        new = entry.get("new_folder")
        if new is None:
            kept = entry.get("root_folder_id", own) == own
        else:
            kept = entry.get("root_folder_id") in (None, own) and any(
                r["id"] == own and os.path.normpath(r["path"]) == os.path.normpath(new)
                for r in store.list_root_folders(self.conn)
            )
        if not kept:
            raise Refused(
                "folder_fixed",
                "mediaman picks the disk now, so this library’s folder can’t be changed here."
                " See Disk space.",
                status=422,
                library=library_id,
            )

    def _root(self, entry: dict[str, Any]) -> int | None:
        """The root folder the entry names; the library's own when it names none."""
        if "root_folder_id" in entry:
            sent: int | None = entry["root_folder_id"]
            return sent
        saved: int | None = (self.before.get(entry["plex_library_id"]) or {}).get("root_folder_id")
        return saved

    def new_folder(self, entry: dict[str, Any], now: str) -> tuple[int, bool]:
        """The id of the root folder at the entry's new path, and whether it was added now."""
        library_id, path = entry["plex_library_id"], os.path.normpath(entry["new_folder"])
        for root in store.list_root_folders(self.conn):
            if os.path.normpath(root["path"]) == path:
                return root["id"], False
        kind = self._kind_of(library_id)
        if kind is None:
            raise Refused("wrong_kind", "Choose what this library holds.", library=library_id)
        try:
            return store.add_root_folder(self.conn, kind, path, now), True
        except ValueError as exc:
            raise Refused("invalid_root", str(exc), library=library_id) from exc


def needs_names(
    conn: sqlite3.Connection, profiles: list[dict[str, Any]], libraries: list[dict[str, Any]]
) -> bool:
    """Whether a save may make rules that are named after a library."""
    saved = {s["plex_library_id"]: s for s in config_store.list_library_settings(conn)}

    def may_be_given_rules(entry: dict[str, Any]) -> bool:
        current = saved.get(entry["plex_library_id"]) or {}
        unruled = current.get("profile_id") is None
        changed = entry.get("kind") not in (None, current.get("kind"))
        return not entry.get("profile") and (unruled or changed)

    return any(p.get("for_library") and not p.get("name") for p in profiles) or any(
        map(may_be_given_rules, libraries)
    )


def save(
    conn: sqlite3.Connection,
    profiles: list[dict[str, Any]],
    libraries: list[dict[str, Any]],
    *,
    names: Mapping[str, str],
    now: str,
) -> list[str]:
    """Store the page's changes, all or none; the root folders it added, to be marked.

    Raises Refused. *names* are the libraries' names in Plex, for rules named after one.
    """
    # Looked at before the transaction: a slow disk must not hold the database.
    for entry in libraries:
        path = entry.get("new_folder")
        if path is None:
            continue
        # The words add_root_folder refuses it with; normpath would resolve it first.
        if ".." in path.split("/"):
            raise Refused(
                "invalid_root",
                f"root folder must be an absolute path: {path!r}",
                library=entry["plex_library_id"],
            )
        here = typed_folder(conn, path)
        if here is None:
            raise Refused("disk_silent", SILENT_DISK, library=entry["plex_library_id"])
        if not here:
            raise Refused(
                "not_a_folder",
                f"mediaman can’t find the folder {path}.",
                library=entry["plex_library_id"],
            )
    added = []
    with write_transaction(conn):
        run = _Save(conn, profiles, libraries, names)
        if len(run.keys) != len(profiles):
            raise Refused("invalid_profile", "The same rules were sent twice.")
        for sent in profiles:
            run.profile(sent)
        for entry in libraries:
            run.keeps_folder(entry)
            root_id = None
            if entry.get("new_folder") is not None:
                root_id, new = run.new_folder(entry, now)
                if new:
                    added.append(os.path.normpath(entry["new_folder"]))
            run.library(entry, root_id)
        run.delete_left_rules()
    if added:
        places.ensure_disks(conn)
    return added


def libraries_added(conn: sqlite3.Connection, library_ids: Iterable[str]) -> None:
    """Have the shared disks, or the folder Plex has it in, take each library ticked just now.

    Never raises: what was saved stays saved.
    """
    if engine_mode() != "on" or not (ids := sorted(library_ids)):
        return
    name = "mediaman.domain.disks.adding"
    try:
        adding = importlib.import_module(name)
    except ModuleNotFoundError as exc:
        if exc.name != name:
            raise
        return
    for library_id in ids:
        try:
            adding.library_added(conn, library_id)
        # rationale: it reads and writes disks, after a save that already went through.
        except Exception:
            logger.warning("disks.library_added_failed library=%r", library_id, exc_info=True)
