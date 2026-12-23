"""What the page is told of a show that holds files of another show of its name: the question, in
numbers and words, and the moves of such files. Its routes are in ``engine_media``."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection, Iterable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from mediaman.domain.engine.library.mixed import Mixed, Season
    from mediaman.domain.engine.library.moves import Move
    from mediaman.domain.engine.library.namesakes import Line


def which(places: Iterable[tuple[int, int]]) -> str:
    """The episodes at *places*, as "Season 1: 1–10 and 12"."""
    seasons: dict[int, list[int]] = {}
    for season, number in places:
        seasons.setdefault(season, []).append(number)
    return "; ".join(
        f"{season_name(season)}: {numbers(held)}" for season, held in sorted(seasons.items())
    )


def season_name(season: int) -> str:
    return "Specials" if season == 0 else f"Season {season}"


def numbers(held: Collection[int]) -> str:
    """The episodes' numbers, as "1–10 and 12"; "" for none."""
    runs: list[list[int]] = []
    for number in sorted(set(held)):
        if runs and number == runs[-1][-1] + 1:
            runs[-1].append(number)
        else:
            runs.append([number])
    shown = [f"{run[0]}–{run[-1]}" if len(run) > 1 else str(run[0]) for run in runs]
    if len(shown) < 2:
        return "".join(shown)
    *before, last = shown
    return f"{', '.join(before)} and {last}"


def _files(count: int) -> str:
    return "1 file" if count == 1 else f"{count} files"


def shows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """The questions about shows, for an admin."""
    from mediaman.domain.engine.decide.whose import dated_name
    from mediaman.domain.engine.library import mixed, moves, namesakes

    found = []
    for line in moves.questions(conn):
        title = dated_name(line.title, line.year)
        if namesakes.being_read(conn, line.title_id):
            found.append(_reading(conn, line, title))
        else:
            found.append(_question(mixed.look(conn, line), title))
    return found


def _head(line: Line, title: str) -> dict[str, Any]:
    return {
        "file_id": line.file_id,
        "series_id": line.title_id,
        "title": title,
        "other": line.other,
    }


def _reading(conn: sqlite3.Connection, line: Line, title: str) -> dict[str, Any]:
    from mediaman.domain.engine.library import mixed, namesakes, presence

    read, of = mixed.progress(conn, line.title_id)
    others = namesakes.namesakes(conn, line.title_id)
    if presence.library_away(conn, "tv", line.title_id) is None:
        then = "mediaman is reading how long the rest run, and asks once it knows."
    else:
        then = "mediaman asks once their disk is connected and it knows how long the rest run."
    may = f"may be {line.other}" if line.other else "may be of another show"
    return {
        **_head(line, title),
        "shown": line.shown,
        "other_in_library": any(o.label == line.other and o.series_id for o in others),
        "state": "reading",
        "reading": {"read": read, "of": of},
        "reason": f"Some files here {may}. {then}",
        "files": len(line.files),
        **dict.fromkeys(("ours", "theirs", "untold", "kept", "replacing", "elsewhere"), 0),
        "seasons": [],
        "move": None,
        "replace": None,
        "keep": None,
    }


def _question(asked: Mixed, title: str) -> dict[str, Any]:
    from mediaman.domain.engine.library import mixed, namesakes

    line = asked.line
    kinds = (mixed.OURS, mixed.THEIRS, mixed.UNTOLD, mixed.KEPT, mixed.REPLACING, mixed.ELSEWHERE)
    counts = {kind: asked.count(kind) for kind in kinds}
    sure = {row["file_id"] for row in line.rows if row["why"] in namesakes.SURE}
    rest = set(line.files) - sure
    # Only where a release's name can say by its year which of the two shows it is, and not for a
    # file taken in doubt.
    taken = any(row["why"] == namesakes.TAKEN for row in line.rows)
    told = line.year is not None and not (line.other or "").endswith(f"({line.year})")
    return {
        **_head(line, title),
        "shown": asked.shown,
        "other_in_library": asked.other is not None and asked.other.series_id is not None,
        "state": "asks",
        "reading": None,
        "reason": _reason(
            line.other,
            counts[mixed.THEIRS],
            counts[mixed.UNTOLD] if counts[mixed.THEIRS] else len(line.files),
            asked.signs,
        ),
        "files": sum(counts.values()),
        **counts,
        "seasons": [
            {**_season(season, title, line.other, kinds), "goes_in_as": _goes_in_as(asked, season)}
            for season in asked.seasons
        ],
        "move": _plan(asked),
        "replace": {
            "theirs": _downloads(asked, sure),
            "untold": _downloads(asked, rest),
            "may_remove": told and not taken,
        },
        "keep": {"files": len(line.files)},
    }


def _goes_in_as(asked: Mixed, season: Season) -> list[dict[str, str]]:
    """The files of the season that would move under another number than they have here."""
    here: dict[int, set[tuple[int, int]]] = {}
    for row in asked.line.rows:
        here.setdefault(row["file_id"], set()).add((row["season_number"], row["episode_number"]))
    goes = asked.plan.goes if asked.plan else {}
    found = []
    for file_id, at in sorted(here.items(), key=lambda one: sorted(one[1])):
        there = goes.get(file_id)
        if there and there != at and min(at)[0] == season.number:
            to = min(there)[0]
            which = numbers({n for _, n in there})
            words = f"{'episode' if len(there) == 1 else 'episodes'} {which}"
            if to != season.number:
                words += f" of {season_name(to)}"
            found.append({"which": numbers({n for s, n in at if s == season.number}), "as": words})
    return found


def _reason(other: str | None, theirs: int, untold: int, signs: int) -> str:
    if not theirs:
        be, tell = ("is", "It") if untold == 1 else ("are", "They")
        may = f"may be {other}" if other else "may be of another show"
        name = "" if other else f" {tell} {be} posted under a name this one isn’t known by."
        return f"{_files(untold)} here {may}, and mediaman can’t tell for sure.{name}"
    be = "is" if theirs == 1 else "are"
    are = "is" if untold == 1 else "are"
    also = f", and mediaman can’t tell which show {untold} {are} from" if untold else ""
    if not signs:
        return f"{_files(theirs)} here {be} {other}{also}."
    seem = "seems" if theirs == 1 else "seem"
    return f"{_files(theirs)} here {seem} to be {other}: {by_signs(theirs, signs)}{also}."


def by_signs(files: int, signs: int) -> str:
    """Why *files* seem to be another show's, *signs* of them for the title they carry alone."""
    if signs == 1:
        return f"{'its' if files == 1 else 'one'} name carries the title of one of its episodes"
    return f"{'their' if signs == files else signs} names carry titles of its episodes"


def _downloads(asked: Mixed, files: Collection[int]) -> dict[str, int]:
    fetched = [asked.downloads[i] for i in files if i in asked.downloads]
    return {"files": len(files), "downloads": len(fetched), "bytes": sum(fetched)}


def _season(season: Season, title: str, other: str | None, kinds: Iterable[str]) -> dict[str, Any]:
    return {
        "season": season.number,
        "name": season_name(season.number),
        "files": sum(season.files.values()),
        **{kind: season.files[kind] for kind in kinds},
        **{f"{kind}_which": numbers(season.episodes[kind]) for kind in list(kinds)[:3]},
        "why": [
            {"reason": why, "files": count, "text": _untold(why, title, other)}
            for why, count in sorted(season.why.items())
        ],
    }


def dubbed_files(line: Line) -> dict[str, int]:
    """How many files the question about the languages of a show's files is of, how many of them a
    yes has replaced, those of episodes that are wanted, and about how much that downloads: the
    right copies are about as large."""
    wanted = {row["file_id"]: row["size_bytes"] for row in line.rows if row["wanted"]}
    return {
        "files": len(line.files),
        "downloads": len(wanted),
        "bytes": sum(wanted.values()),
    }


def dubbed(conn: sqlite3.Connection, line: Line, put_right: str) -> str:
    """Which languages the files of *line* are in and which the show's is, with what is asked, or
    what is being done about them (*put_right*)."""
    from mediaman.domain.engine.library import dubbed

    own, wanted = dubbed.languages_of(conn, line.title_id)
    tags = {code for row in line.rows for code in json.loads(row["languages"]) if code != "multi"}
    named = sorted(_language(code) for code in tags)
    said = " or ".join(filter(None, (", ".join(named[:-1]), *named[-1:])))
    one = len(line.files) == 1
    text = "This file is" if one else f"These {len(line.files)} files are"
    text += f" in {said}, going by {'its release name' if one else 'their release names'}."
    if own and _language(own) != own:  # a source has codes of its own for a few
        text += f" The show’s own language is {_language(own)}"
        text += f", and you want {_language(wanted)}." if wanted and wanted != own else "."
    if not line.asks:
        return f"{text} {put_right}"
    if not any(row["wanted"] for row in line.rows):
        return (
            f"{text} {'It isn’t' if one else 'They aren’t'} wanted, so no other copy is looked for."
        )
    if rest := len(line.files) - dubbed_files(line)["downloads"]:
        text += (
            f" {rest} of them {'isn’t' if rest == 1 else 'aren’t'} wanted, and can only be kept."
        )
    return f"{text} {'Replace it, or keep it?' if one else 'Replace them, or keep them?'}"


def _language(code: str) -> str:
    from mediaman.domain.tv.cast.tracks import LANGUAGES

    return LANGUAGES.get(code, code)


def _untold(why: str, title: str, other: str | None) -> str:
    """Why a file cannot be told."""
    from mediaman.domain.engine.library import mixed, namesakes

    if why == namesakes.TAKEN and other is None:
        return "It was posted under a name this show isn’t known by."
    return {
        namesakes.LENGTH: f"The name says {other}, but it runs as long as {title}.",
        namesakes.RUNS: f"The name says {title}, but it runs as long as {other}.",
        namesakes.UNSURE: f"The name says {other}, and the length doesn’t tell.",
        namesakes.TORN: f"The name has signs of {title} and of {other}.",
        namesakes.BESIDE: f"Most of this season is {other}, and nothing shows this is {title}.",
        namesakes.DOUBLE: f"It runs as long as two episodes. It may hold two, or be {other}.",
        namesakes.TAKEN: "Neither its name nor its length says which show it is.",
        mixed.ALIKE: "Both shows’ episodes run about as long, and the name doesn’t say which it is.",
        mixed.NOT_READ: "How long it runs could not be read.",
        mixed.NEITHER: "It runs as long as neither show’s episode.",
    }.get(why, "")


def _plan(asked: Mixed) -> dict[str, Any] | None:
    plan, other = asked.plan, asked.other
    if plan is None or other is None or other.tmdb_id is None:
        return None
    stays: dict[str, int] = {}
    for why in plan.stays.values():
        stays[why] = stays.get(why, 0) + 1
    return {
        "files": len(plan.goes),
        "bytes": asked.bytes,
        "adds_show": other.series_id is None,
        "copies": asked.copies,
        "stays": [
            {"reason": why, "files": count, "text": _stays(why, other.label)}
            for why, count in sorted(stays.items())
        ],
    }


def _stays(why: str, other: str) -> str:
    """Why a file that is the other show's stays."""
    from mediaman.domain.engine.importing import mover
    from mediaman.domain.engine.library import mixed

    return {
        mover.CHANGED: "Another file has taken its place. mediaman reads it, and asks again if it"
        " has to.",
        mover.RENUMBERED: f"It would be another episode of {other} than you were told. mediaman"
        " asks again.",
        mixed.CLEARED: f"mediaman couldn’t tell for sure that it is {other}.",
        mixed.HAS_FILE: f"{other} has a file of this episode already.",
        mixed.NO_EPISODE: f"{other} has no such episode.",
        mixed.TWO_FILES: f"Two files here would be the same episode of {other}.",
        mixed.UNCLEAR: f"mediaman can’t tell which episode of {other} it is.",
        mixed.LENGTH: f"It doesn’t run as long as that episode of {other}.",
    }.get(why, "The file was no longer where it was.")


def moves_shown(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """The moves not put away, for an admin."""
    from mediaman.domain.engine.library import moves

    return [_move(conn, move) for move in moves.listed(conn)]


#: How the page knows the state of a move, on its way there and back.
_STATES = {
    "running": ("moving", "moving_back"),
    "stopped": ("stopped", "back_stopped"),
    "done": ("moved", "moved_back"),
}


def _move(conn: sqlite3.Connection, move: Move) -> dict[str, Any]:
    from mediaman.domain.engine.decide.whose import dated_name
    from mediaman.domain.engine.library import moves

    row, lacks = move.row, move.lacks
    # A file whose video is there has moved, though what lies beside it still waits.
    behind = conn.execute(
        "SELECT COUNT(*) FROM show_move_files WHERE move_id = ? AND back = ? AND step = ?",
        (row["id"], row["back"], moves.RECORDED),
    ).fetchone()[0]
    year = conn.execute(
        "SELECT year FROM engine_series WHERE id = ?", (row["series_id"],)
    ).fetchone()
    title = dated_name(row["title"], year and year[0])
    return {
        "id": row["id"],
        "series_id": row["series_id"],
        "title": title,
        "other": row["other"],
        "state": _STATES[row["state"]][row["back"]],
        "waiting": move.waiting and {"reason": move.waiting[0], "text": move.waiting[1]},
        "files": move.moved + len(move.left) + move.to_go,
        "moved": move.moved + behind,
        "left": len(move.left),
        "to_go": move.to_go - behind,
        "left_files": [
            # On the way back it is the first show that may have a file of the episode.
            {"which": which(at), "reason": why, "text": _stays(why, title if row["back"] else row["other"])}
            for at, why in move.left
        ],
        "stuck": [
            {"which": which(at), "reason": why, "text": text} for at, why, text in move.stuck
        ],
        "bare": [which(at) for at in move.bare],
        "lacks": lacks
        and {
            "episodes": len(lacks.places),
            "which": which(lacks.places),
            "not_wanted": len(lacks.not_wanted),
            "bytes": lacks.bytes,
        },
        "presses": move.presses,
    }  # fmt: skip
