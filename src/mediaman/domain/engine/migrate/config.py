"""Adopt the arrs' configuration: root folders, quality profiles, library settings, blocklist.

``adopt_config`` comes first and needs no titles. ``adopt_blocklist`` needs the titles to be
in the engine already, so the command runs it after ``adopt_titles``. Both can be run again:
what is already there is left as it is, so a later edit in Settings is never overwritten.

A quality profile becomes the engine's three bounds on its own ladder: the lowest allowed
quality, the cutoff and the highest allowed. The arrs allow any set of qualities in any
order; the engine allows every step between the bounds, in its own order. Where that is
more than the arr allowed, the report says so.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any, Protocol

from mediaman.domain.engine import config_store
from mediaman.domain.engine.library import store
from mediaman.domain.engine.release import quality as q
from mediaman.platform.db import write_transaction
from mediaman.shared.settings_reader import get_setting

Data = Mapping[str, Any]

_KIND_OF_APP: dict[str, q.Kind] = {"sonarr": "tv", "radarr": "movie"}
_APP_NAME = {"sonarr": "Sonarr", "radarr": "Radarr"}
_TITLE_WORD = {"tv": "TV", "movie": "movies"}
# The arrs name a remux "Bluray-1080p Remux" in Sonarr and "Remux-1080p" in Radarr.
_QUALITY_ALIASES = {"Bluray-1080p Remux": "Remux-1080p", "Bluray-2160p Remux": "Remux-2160p"}
_LANGUAGE_CODES = {
    "english": "en", "french": "fr", "german": "de", "spanish": "es", "italian": "it",
    "japanese": "ja", "korean": "ko", "chinese": "zh", "portuguese": "pt", "dutch": "nl",
    "russian": "ru", "swedish": "sv", "norwegian": "no", "danish": "da", "finnish": "fi",
    "polish": "pl", "hindi": "hi", "arabic": "ar", "turkish": "tr", "greek": "el",
}  # fmt: skip
_MAX_NAMED = 5


class Report(Protocol):
    def adopted(self, kind: str, count: int = 1) -> None: ...
    def skipped(self, kind: str, count: int = 1) -> None: ...
    def unresolved(self, kind: str, line: str) -> None: ...


def _list(data: Data, key: str) -> list[dict[str, Any]]:
    return list(data.get(key) or [])


def _clean_path(path: str) -> str:
    return "/" + "/".join(p for p in path.split("/") if p not in ("", "."))


def _named(names: list[str]) -> str:
    shown = ", ".join(names[:_MAX_NAMED])
    return shown if len(names) <= _MAX_NAMED else f"{shown} and {len(names) - _MAX_NAMED} more"


# === Root folders ===


def _adopt_roots(
    conn: sqlite3.Connection, data: Data, report: Report, now: str
) -> dict[str, dict[str, int]]:
    """Add the root folders; return each app's path -> engine root folder id."""
    roots: dict[str, dict[str, int]] = {app: {} for app in _KIND_OF_APP}
    series = _list(data, "sonarr_series")
    for app in _KIND_OF_APP:
        for folder in _list(data, f"{app}_rootfolders"):
            path = folder.get("path")
            if not isinstance(path, str) or not path.startswith("/"):
                report.unresolved(
                    "root folders", f"{_APP_NAME[app]} root folder {path!r} is not an absolute path"
                )
                continue
            clean = _clean_path(path)
            prefix = clean.rstrip("/") + "/"
            kind = "movie" if app == "radarr" else "tv"
            held = [s for s in series if str(s.get("path") or "").startswith(prefix)]
            anime = sum(s.get("seriesType") == "anime" for s in held)
            if app == "sonarr" and anime * 2 > len(held):
                kind = "anime"
            existing = conn.execute(
                "SELECT id FROM engine_root_folders WHERE path = ?", (clean,)
            ).fetchone()
            if existing is not None:
                roots[app][clean] = existing["id"]
                report.skipped("root folders")
                continue
            try:
                roots[app][clean] = store.add_root_folder(conn, kind, clean, now)
            except ValueError as exc:
                report.unresolved("root folders", f"{clean} was not added: {exc}")
                continue
            report.adopted("root folders")
    return roots


# === Quality profiles ===


def _place(kind: q.Kind, name: str) -> tuple[int, q.Quality] | None:
    """The tier and quality an arr quality name stands for on the ladder, or None.

    Unknown, and a quality the engine never takes, are on no usable tier.
    """
    wanted = _QUALITY_ALIASES.get(name, name)
    for tier, qualities in enumerate(q.ladder(kind)):
        for quality in qualities:
            if quality.name == wanted and quality != q.UNKNOWN:
                return tier, quality
    return None


def _entries(profile: dict[str, Any]) -> list[tuple[Any, bool, list[str]]]:
    """Each item of the profile as (id, allowed, quality names); a group holds several names."""
    out = []
    for item in profile.get("items") or []:
        if item.get("quality"):
            out.append(
                (item["quality"].get("id"), bool(item.get("allowed")), [item["quality"]["name"]])
            )
        else:
            names = [m["quality"]["name"] for m in item.get("items") or [] if m.get("quality")]
            out.append((item.get("id"), bool(item.get("allowed")), names))
    return out


def _language(profile: dict[str, Any]) -> tuple[str | None, bool, list[str]]:
    """The preferred language, whether to prefer the original, and custom formats left out."""
    preferred = None
    original = False
    name = str((profile.get("language") or {}).get("name") or "").lower()
    if name == "original":
        original = True
    elif name in _LANGUAGE_CODES:
        preferred = _LANGUAGE_CODES[name]
    left_out = []
    for item in profile.get("formatItems") or []:
        score, label = item.get("score") or 0, str(item.get("name") or "")
        lowered = label.lower()
        if score > 0 and "original" in lowered:
            original = True
        elif score > 0 and not lowered.startswith("no "):
            code = next((c for n, c in _LANGUAGE_CODES.items() if n in lowered), None)
            if code is not None and preferred is None:
                preferred = code
                continue
            left_out.append(label)
        elif score:
            left_out.append(label)
    return preferred, original, left_out


def _translate(app: str, profile: dict[str, Any], report: Report) -> dict[str, Any] | None:
    """The engine's fields for an arr profile, or None when it allows nothing the engine takes."""
    kind = _KIND_OF_APP[app]
    label = f"{_APP_NAME[app]} profile {profile.get('name')!r}"
    entries = _entries(profile)
    # (tier, place in the arr's own order, quality) of every allowed quality on the ladder
    allowed: list[tuple[int, int, q.Quality]] = []
    off_ladder = []
    for order, (_, is_allowed, names) in enumerate(entries):
        for name in names if is_allowed else []:
            found = _place(kind, name)
            if found is not None:
                allowed.append((found[0], order, found[1]))
            elif name != "Unknown":
                off_ladder.append(name)
    if off_ladder:
        report.unresolved(
            "quality profiles", f"{label} allows {_named(off_ladder)}, which the engine never takes"
        )
    if not allowed:
        report.unresolved("quality profiles", f"{label} allows no quality the engine can take")
        return None
    low = min(allowed, key=lambda a: a[0])
    high = max(allowed, key=lambda a: a[0])

    cutoff = high
    group = next((names for entry_id, _, names in entries if entry_id == profile.get("cutoff")), [])
    placed = [p for n in group if (p := _place(kind, n)) is not None]
    if placed:
        tier, quality = min(placed, key=lambda p: p[0])
        cutoff = (tier, 0, quality)
    else:
        report.unresolved(
            "quality profiles", f"{label} has no usable cutoff; set to its highest allowed quality"
        )
    if not low[0] <= cutoff[0] <= high[0]:
        moved = low if cutoff[0] < low[0] else high
        report.unresolved(
            "quality profiles",
            f"{label} has its cutoff {cutoff[2].name} outside what it allows;"
            f" moved to {moved[2].name}",
        )
        cutoff = moved

    tiers = {a[0] for a in allowed}
    ladder = q.ladder(kind)
    skipped = [ladder[i][0].name for i in range(low[0] + 1, high[0]) if i not in tiers]
    if skipped:
        report.unresolved(
            "quality profiles",
            f"{label} skips {_named(skipped)} between {low[2].name} and {high[2].name};"
            " the engine takes every step in between",
        )
    in_arr_order = [a[0] for a in sorted(allowed, key=lambda a: a[1])]
    if in_arr_order != sorted(in_arr_order):
        report.unresolved(
            "quality profiles",
            f"{label} ranks its qualities in an order of its own; the engine uses its own order",
        )

    preferred, original, left_out = _language(profile)
    if left_out:
        report.unresolved(
            "quality profiles",
            f"{label} has custom format scores not carried over: {_named(left_out)}",
        )
    return {
        "kind": kind,
        "min_quality": low[2].name,
        "cutoff_quality": cutoff[2].name,
        "max_quality": high[2].name,
        "upgrades_allowed": bool(profile.get("upgradeAllowed")),
        "dolby_vision_allowed": True,
        "preferred_language": preferred,
        "prefer_original_language": original,
    }


def _rank_for(kind: q.Kind) -> config_store.Rank:
    def rank(name: str) -> int | None:
        found = _place(kind, name)
        return None if found is None else found[0]

    return rank


def _profile_id(conn: sqlite3.Connection, name: str, fields: dict[str, Any]) -> tuple[int, bool]:
    """The engine id of the profile and whether it was added now.

    A profile of that name and kind is reused; the other kind's name gets a suffix.
    """
    kind = fields["kind"]
    for candidate in (name, f"{name} ({_TITLE_WORD[kind]})"):
        row = conn.execute(
            "SELECT id, kind FROM engine_quality_profiles WHERE name = ?", (candidate,)
        ).fetchone()
        if row is not None and row["kind"] == kind:
            return row["id"], False
        if row is None:
            added = config_store.add_profile(conn, name=candidate, rank=_rank_for(kind), **fields)
            return added, True
    raise ValueError(f"no free name for profile {name!r}")


def _adopt_profiles(
    conn: sqlite3.Connection, data: Data, report: Report
) -> dict[str, dict[Any, int]]:
    """Add the profiles; return each app's arr profile id -> engine profile id."""
    ids: dict[str, dict[Any, int]] = {app: {} for app in _KIND_OF_APP}
    for app in _KIND_OF_APP:
        for profile in _list(data, f"{app}_profiles"):
            fields = _translate(app, profile, report)
            if fields is None:
                continue
            profile_id, added = _profile_id(conn, str(profile["name"]), fields)
            ids[app][profile.get("id")] = profile_id
            if added:
                report.adopted("quality profiles")
            else:
                report.skipped("quality profiles")
    return ids


# === Library settings ===


def _arr_titles(data: Data, key: str, id_key: str) -> dict[int, dict[str, Any]]:
    """The app's titles by one kind of id: a TVDB and a TMDB id can be the same number."""
    found: dict[int, dict[str, Any]] = {}
    for title in _list(data, key):
        value = title.get(id_key)
        if isinstance(value, int) and value > 0:
            found.setdefault(value, title)
    return found


def _root_of(title: dict[str, Any], root_paths: Iterable[str]) -> str | None:
    """The root folder a title lives under: the longest one that holds its path."""
    path = str(title.get("path") or "")
    holding = [r for r in root_paths if path.startswith(r.rstrip("/") + "/")]
    if holding:
        return max(holding, key=len)
    given = title.get("rootFolderPath")
    return _clean_path(given) if isinstance(given, str) and given.startswith("/") else None


def _profile_of(title: dict[str, Any]) -> Any:
    return title.get("qualityProfileId", title.get("profileId"))


def _link_library(
    conn: sqlite3.Connection,
    library_id: str,
    data: Data,
    roots: dict[str, dict[str, int]],
    profiles: dict[str, dict[Any, int]],
    report: Report,
) -> None:
    rows = conn.execute(
        "SELECT DISTINCT media_type, tmdb_id, tvdb_id FROM media_items"
        " WHERE CAST(plex_library_id AS TEXT) = ?",
        (library_id,),
    ).fetchall()
    label = f"Plex library {library_id}"
    if not rows:
        report.unresolved(
            "library settings", f"{label} has no scanned titles, so it was not linked"
        )
        return
    movies = [r for r in rows if r["media_type"] == "movie"]
    app = "radarr" if len(movies) * 2 > len(rows) else "sonarr"
    if app == "radarr":
        known = _arr_titles(data, "radarr_movies", "tmdbId")
        matched = [known[r["tmdb_id"]] for r in movies if r["tmdb_id"] in known]
    else:
        by_tvdb = _arr_titles(data, "sonarr_series", "tvdbId")
        by_tmdb = _arr_titles(data, "sonarr_series", "tmdbId")
        shows = [r for r in rows if r["media_type"] != "movie"]
        matched = [
            title
            for r in shows
            if (title := by_tvdb.get(r["tvdb_id"]) or by_tmdb.get(r["tmdb_id"])) is not None
        ]
    if not matched:
        report.unresolved(
            "library settings",
            f"{label} has no title that {_APP_NAME[app]} also has, so it was not linked",
        )
        return
    kind: str = _KIND_OF_APP[app]
    if app == "sonarr" and sum(t.get("seriesType") == "anime" for t in matched) * 2 > len(matched):
        kind = "anime"
    root_counts = Counter(_root_of(t, roots[app]) for t in matched)
    profile_counts = Counter(_profile_of(t) for t in matched)
    root_path = root_counts.most_common(1)[0][0]
    profile_key = profile_counts.most_common(1)[0][0]
    root_id = roots[app].get(root_path) if root_path else None
    profile_id = profiles[app].get(profile_key)
    if root_id is None or profile_id is None:
        # Left unlinked rather than half linked, so a later run can still link it whole.
        missing = "root folder" if root_id is None else "quality profile"
        if root_id is None and profile_id is None:
            missing = "root folder or quality profile"
        report.unresolved(
            "library settings", f"{label} has no {missing} to link to, so it was not linked"
        )
        return
    if len(root_counts) > 1 or len(profile_counts) > 1:
        report.unresolved(
            "library settings",
            f"{label} holds titles with different root folders or profiles;"
            " linked to the one most use",
        )
    config_store.set_library_settings(
        conn,
        library_id,
        kind=kind,
        profile_id=profile_id,
        root_folder_id=root_id,
        series_type_default="anime" if kind == "anime" else "standard",
    )
    report.adopted("library settings")


def _adopt_library_settings(
    conn: sqlite3.Connection,
    data: Data,
    roots: dict[str, dict[str, int]],
    profiles: dict[str, dict[Any, int]],
    report: Report,
) -> None:
    ticked = get_setting(conn, "plex_libraries", default=[])
    for library_id in [str(v) for v in ticked] if isinstance(ticked, list) else []:
        if config_store.get_library_settings(conn, library_id) is not None:
            report.skipped("library settings")
            continue
        _link_library(conn, library_id, data, roots, profiles, report)


def adopt_config(
    conn: sqlite3.Connection, data: Data, report: Report, now: str
) -> dict[str, dict[Any, int]]:
    """Adopt root folders, quality profiles and library settings; commits nothing itself.

    Returns each app's arr profile id -> engine profile id, for a profile adopted now or
    found from an earlier run; one the engine could not take has no entry.
    """
    with write_transaction(conn):
        roots = _adopt_roots(conn, data, report, now)
        profiles = _adopt_profiles(conn, data, report)
        _adopt_library_settings(conn, data, roots, profiles, report)
    return profiles


# === Blocklist ===


def _engine_title(
    conn: sqlite3.Connection, app: str, entry: dict[str, Any], titles: dict[Any, dict[str, Any]]
) -> int | None:
    """The engine id of the title a blocklist entry is about, found by its TMDB or TVDB id."""
    if app == "radarr":
        movie = entry.get("movie") or titles.get(entry.get("movieId"), {})
        tmdb = movie.get("tmdbId")
        row = conn.execute("SELECT id FROM engine_movies WHERE tmdb_id = ?", (tmdb,)).fetchone()
    else:
        series = entry.get("series") or titles.get(entry.get("seriesId"), {})
        row = None
        if series.get("tvdbId"):
            row = conn.execute(
                "SELECT id FROM engine_series WHERE tvdb_id = ?", (series["tvdbId"],)
            ).fetchone()
        if row is None and series.get("tmdbId"):
            row = conn.execute(
                "SELECT id FROM engine_series WHERE tmdb_id = ?", (series["tmdbId"],)
            ).fetchone()
    return None if row is None else int(row["id"])


def _indexer_id(conn: sqlite3.Connection, name: Any) -> int | None:
    if not isinstance(name, str):
        return None
    wanted = name.removesuffix(" (Prowlarr)").casefold()
    for row in conn.execute("SELECT id, name FROM engine_indexers"):
        if row["name"].casefold() == wanted:
            return int(row["id"])
    return None


def adopt_blocklist(conn: sqlite3.Connection, data: Data, report: Report, now: str) -> None:
    """Adopt the releases the arrs will not grab again, for titles already in the engine.

    Run it after the titles are adopted; an entry whose title is not found is reported.
    """
    with write_transaction(conn):
        for app, titles_key in (("sonarr", "sonarr_series"), ("radarr", "radarr_movies")):
            titles = {t["id"]: t for t in _list(data, titles_key) if t.get("id") is not None}
            for entry in _list(data, f"{app}_blocklist"):
                release = entry.get("sourceTitle")
                title_id = _engine_title(conn, app, entry, titles)
                if not release or title_id is None:
                    report.unresolved(
                        "blocklist",
                        f"{_APP_NAME[app]} blocklist entry {release or '(no name)'!r}"
                        " is for a title the engine does not have",
                    )
                    continue
                kind, published = _KIND_OF_APP[app], entry.get("publishedDate")
                if conn.execute(
                    "SELECT 1 FROM engine_blocklist WHERE kind = ? AND title_id = ?"
                    " AND release_title = ? AND published_at IS ?",
                    (kind, title_id, release, published),
                ).fetchone():
                    report.skipped("blocklist")
                    continue
                conn.execute(
                    "INSERT INTO engine_blocklist (kind, title_id, release_title, guid,"
                    " indexer_id, published_at, size_bytes, reason, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        kind,
                        title_id,
                        release,
                        None,
                        _indexer_id(conn, entry.get("indexer")),
                        published,
                        entry.get("size"),
                        entry.get("message") or "blocklisted in the old app",
                        entry.get("date") or now,
                    ),
                )
                report.adopted("blocklist")
