"""A person asks again for what the library holds whose file is gone from its disk, or is on a
disk that is away."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Collection
from typing import Literal

from mediaman.domain.auth.password_hash import get_user_email, get_user_role
from mediaman.domain.downloads import requested
from mediaman.domain.downloads.titles import forget_built
from mediaman.domain.engine.api import Engine, EngineError, EpisodeRef, Title, TitleKey
from mediaman.domain.media_actions import requests as media_requests
from mediaman.domain.media_actions import swap
from mediaman.domain.media_actions.requests import AddResult
from mediaman.shared.time import now_utc
from mediaman.web.repository.season_requests import (
    film_removed_by_hand,
    record_season,
    season_refusals,
    show_ids,
)

logger = logging.getLogger(__name__)

PLAYS = "It can be played already, so nothing was fetched."
_THERE_AGAIN = "Its file is there again, so nothing was fetched."
_ALL_THERE = "They are there already, so nothing was fetched."
NO_ANSWER = "The library isn’t answering, so nothing was changed. Try again in a minute."
DROPPED = (
    "The library doesn’t list this show any more, and mediaman has yet to catch up. Nothing was"
    " changed. Try again later."
)
_WHY = {
    "away": "The disk it’s on isn’t connected, so nothing was changed.",
    "silent": "Its disk can’t be read just now, so nothing was changed. Try again in a minute.",
    "busy": "Something of it is being put in place or deleted, so nothing was changed."
    " Try again once that’s done.",
}
# A viewer is told of no disk.
_TO_A_VIEWER = {
    "away": "This title can’t be played right now, so nothing was changed. Try again later.",
    "silent": "This title can’t be played right now, so nothing was changed. Try again in a minute.",
}


class Unsure(Exception):
    """Plex did not say what it plays; the words are for whoever pressed."""


def refusal(
    conn: sqlite3.Connection,
    title: Title,
    name: str,
    season: int | None,
    episodes: Collection[int],
    *,
    admin: bool,
) -> AddResult | None:
    """Why the film, or any of *episodes* of *season*, may not be got again by this person; None
    when it may. Nothing is changed before this has been asked."""
    # Imported here, so that a start with downloads off loads no engine.
    from mediaman.domain.engine.live import lost

    key = title.key
    refs = frozenset(EpisodeRef(season, n) for n in episodes) if season is not None else frozenset()
    if season is None:
        if said := media_requests.leaving_film_refusal(conn, name, key.tmdb_id):
            return _refused(said, 409)
        if not admin and film_removed_by_hand(conn, key.tmdb_id):
            return _refused(media_requests.removed_film_words(name), 403)
    else:
        show = show_ids(conn, key.tmdb_id, title.tvdb_id, title)
        why = season_refusals(conn, show, {season}).get(season)
        if why == "leaving":
            return _refused(f"Season {season} is about to be deleted: keep it first.", 409)
        if why == "removed" and not admin:
            said = f"Season {season} was deleted by an admin, so only an admin can bring it back."
            return _refused(said, 403)
        if lost.is_evicted(conn, key, refs):
            return _refused(
                f"Season {season} was deleted to free space. Get the whole season back first.", 409
            )
    if not admin and lost.is_stopped(conn, key, refs):
        return _refused(swap.COPIES_STOPPED, 403)
    return None


def _refused(said: str, status: int) -> AddResult:
    # Trying again changes neither what is forbidden nor what there is not.
    final = status in (403, 404)
    extra = {"unchanged": True, "retry": False} if final else {"unchanged": True}
    return AddResult("refused", said, status=status, reason="refused", extra=extra)


def is_offered(conn: sqlite3.Connection, title: Title, name: str, *, admin: bool) -> bool:
    """Whether this person may get the film again, whose file is seen to be gone."""
    from mediaman.domain.engine.live import lost

    return refusal(conn, title, name, None, (), admin=admin) is None and bool(
        lost.gone(conn, title.key)
    )


def offered(
    conn: sqlite3.Connection,
    title: Title,
    name: str,
    season: int,
    episodes: Collection[int],
    *,
    admin: bool,
) -> set[int]:
    """Those of *episodes* of *season* that this person may get again: their files are seen to
    be gone."""
    from mediaman.domain.engine.live import lost

    if not episodes or refusal(conn, title, name, season, (), admin=admin):
        return set()
    may = {n for n in episodes if not refusal(conn, title, name, season, [n], admin=admin)}
    truly = lost.gone(conn, title.key, [EpisodeRef(season, n) for n in may]) if may else ()
    return {n for n in may if EpisodeRef(season, n) in truly}


def away(conn: sqlite3.Connection, key: TitleKey) -> frozenset[EpisodeRef | None]:
    """The film (None) or the episodes that cannot be played while their disk is away."""
    from mediaman.domain.engine.live import lost

    return lost.away(conn, key)


def titles_away(conn: sqlite3.Connection) -> set[tuple[str, int]]:
    """The titles, as (kind, TMDB id), of which nothing can be played as their disk is away."""
    from mediaman.domain.engine.live import lost

    return lost.away_titles(conn)


def cannot_play(
    conn: sqlite3.Connection,
    kind: Literal["movie", "tv"],
    tmdb_id: int | None,
    season: int | None = None,
    number: int | None = None,
) -> bool:
    """Whether the disk it is on being away keeps the film, or the episode, from being played;
    of a show without an episode, whether it keeps all of it."""
    from mediaman.domain.engine.live import lost

    if not tmdb_id:
        return False
    if kind == "tv" and season is None:
        return (kind, tmdb_id) in titles_away(conn)
    if season is not None and number is None:
        return False
    episode = EpisodeRef(season, number) if season is not None and number is not None else None
    return episode in lost.away(conn, TitleKey(kind, tmdb_id))


def waits_for_away(conn: sqlite3.Connection, key: TitleKey, season: int | None = None) -> bool:
    """Whether all that is under way for the film or the season goes to a disk that is away."""
    from mediaman.domain.engine.live import lost

    return lost.only_stalled(conn, key, season)


def stalled_downloads(conn: sqlite3.Connection, keys: Collection[TitleKey]) -> set[str]:
    """The downloads of *keys*, by their client's name for them, whose library disk is away."""
    from mediaman.domain.engine.live import lost

    grabs = [grab for key in keys for grab in lost.stalled(conn, key)]
    if not grabs:
        return set()
    marks = ",".join("?" * len(grabs))
    rows = conn.execute(f"SELECT tracking_id FROM engine_grabs WHERE id IN ({marks})", grabs)  # nosec B608
    return {row[0] for row in rows}


def may_get_away(
    conn: sqlite3.Connection,
    title: Title,
    name: str,
    season: int | None,
    episodes: Collection[int],
    *,
    user: str,
) -> bool:
    """Whether this person may get again the film, or *episodes* of *season*, that cannot be
    played while their disk is away: another disk is there to take the copy."""
    from mediaman.domain.engine.live import lost

    if media_requests.may_ask(conn, user) is None:
        return False
    admin = get_user_role(conn, user) == "admin"
    if refusal(conn, title, name, season, episodes, admin=admin):
        return False
    return lost.has_other_disk(conn, title.key, season)


def get_again(
    conn: sqlite3.Connection,
    engine: Engine,
    title: Title,
    *,
    name: str,
    season: int | None,
    episodes: Collection[int],
    played: Callable[[], Collection[int]],
    user: str,
    secret_key: str,
    client_ip: str | None,
) -> AddResult:
    """Let go of the film's file, or of those of *episodes* of *season*, where they are truly
    gone, or on a disk that is away while another is there, and fetch those alone as any ask of
    *user*'s. Anything else changes nothing. *played*
    asks Plex which episodes of the season it plays now, whatever their files are called, and
    raises Unsure where it does not say."""
    # Imported here, so that a start with downloads off loads no engine.
    from mediaman.domain.engine.live import lost

    # Joining another's ask and wanting lost episodes are asks too, and pass no add_title.
    if media_requests.may_ask(conn, user) is None:
        return media_requests.asking_off()
    if (over := media_requests.check_limits(user, client_ip)) is not None:
        return over
    admin = get_user_role(conn, user) == "admin"
    why = _WHY if admin else _WHY | _TO_A_VIEWER

    def refused() -> AddResult | None:
        return refusal(conn, title, name, season, episodes, admin=admin)

    if said_no := refused():
        return said_no
    refs: frozenset[EpisodeRef] = frozenset()
    plays: frozenset[EpisodeRef] = frozenset()
    if season is not None:
        refs = frozenset(EpisodeRef(season, n) for n in episodes)
        if not lost.has_any(conn, title.key, refs):
            return _refused("This show has no such episode.", 404)
    unplayable = lost.away(conn, title.key) & (refs or {None})
    if unplayable and lost.has_other_disk(conn, title.key, season):
        # A film that still has its file is not on its way: this press is what sends it.
        if season is None:
            starts = not media_requests.on_its_way(engine, title.key)
        else:
            held = engine.episodes(title.key, season)
            starts = any(e.has_file and e.episode in unplayable for e in held)
        if kept := lost.let_go_away(conn, title.key, unplayable):
            return _unchanged(why[kept])
        # What waits for the missing disk brings nothing.
        lost.drop_stalled(conn, title.key, unplayable)
        forget_built()
        # Asked for again by whoever presses: one on its way already is joined, never doubled.
        if season is None:
            return _add_film(conn, title, name, user, secret_key, starts=starts)
        episodes_away = frozenset(e for e in unplayable if e)
        return _ask_for_episodes(
            conn, engine, title, name, season, episodes_away, user, admin=admin, starts=starts
        )
    if season is not None:
        try:
            plays = frozenset(EpisodeRef(season, n) for n in played())
        except Unsure as exc:
            return _unchanged(str(exc))
    # An admin may have stopped it while Plex and the disk were waited for.
    looked = lost.let_go(conn, title.key, refs, plays, lambda: refused() is not None)
    if looked is lost.Kept.FORBIDDEN:
        return refused() or _unchanged(_WHY["busy"])
    if isinstance(looked, lost.Kept):
        return _unchanged(why[looked])
    # Another press may have let it go, and an admin stopped or deleted it since.
    if not looked.gone and (said_no := refused()):
        return said_no
    # Of a file of several episodes, only those pressed count.
    there = refs & (plays | looked.back) if refs else looked.back
    renamed = refs & looked.renamed if refs else looked.renamed
    if not looked.gone:
        if renamed:
            return _unchanged(_may_be_there(len(renamed), admin=admin))
        if there:
            said = _ALL_THERE if len(there) > 1 else PLAYS if there <= plays else _THERE_AGAIN
            return AddResult("already_there", said, ok=True, extra={"back": True})
        # Another press was first: what it asked for is joined, and never wanted again by this one.
        on_its_way = (
            media_requests.on_its_way(engine, title.key)
            if season is None
            else any(e.wanted for e in engine.episodes(title.key, season) if e.episode in refs)
        )
        if not on_its_way:
            return _no_more(max(len(refs), 1))
    forget_built()
    if season is None:
        if not looked.gone:
            return _join_film(conn, title, name, user)
        return _add_film(conn, title, name, user, secret_key)
    gone = frozenset(e for e in looked.gone if e)
    result = _ask_for_episodes(
        conn, engine, title, name, season, gone, user, admin=admin, starts=bool(gone)
    )
    if not result.ok or not (there or renamed):
        return result
    said = _each(len(gone), len(there), len(renamed), admin=admin)
    return AddResult("added", said, ok=True, extra={"back": True})


def _add_film(
    conn: sqlite3.Connection,
    title: Title,
    name: str,
    user: str,
    secret_key: str,
    *,
    starts: bool = False,
) -> AddResult:
    return media_requests.add_title(
        conn, kind="movie", tmdb_id=title.key.tmdb_id, seasons=None, user=user, via="web",
        title=name, secret_key=secret_key, limited=False, starts=starts,
    )  # fmt: skip


def _unchanged(said: str) -> AddResult:
    return AddResult("refused", said, status=409, extra={"unchanged": True})


def _no_more(count: int) -> AddResult:
    """The answer for what is neither held nor looked for any more: a page that is behind."""
    isnt, it = ("It isn’t", "it") if count == 1 else ("They aren’t", "them")
    said = (
        f"{isnt} looked for any more, so nothing was fetched. Ask for {it} anew if you want {it}."
    )
    return AddResult("refused", said, status=409, extra={"unchanged": True, "retry": False})


def _may_be_there(count: int, *, admin: bool) -> str:
    found = (
        "A file that may be it is there under another name."
        if count == 1
        else "Files that may be them are there under other names."
    )
    return f"{found} {_who(admin).capitalize()} has to see it first, so nothing was fetched."


def _who(admin: bool) -> str:
    """What is to list a file, as this person is told it."""
    return "Plex" if admin else "the library"


def _each(asked: int, there: int, renamed: int, *, admin: bool) -> str:
    said = ["1 episode was" if asked == 1 else f"{asked} episodes were", "asked for again."]
    if there:
        left = "is there already, so it was" if there == 1 else "are there already, so they were"
        said.append(f"{there} {left} left alone.")
    if renamed:
        names = "another name" if renamed == 1 else "other names"
        said.append(f"{renamed} may be there under {names}: {_who(admin)} has to see it first.")
    return " ".join(said)


def _join_film(conn: sqlite3.Connection, title: Title, name: str, user: str) -> AddResult:
    key = title.key
    joined = media_requests._join_ask(
        conn, name, "movie", key.tmdb_id, title.tvdb_id, get_user_email(conn, user), user, None
    )
    requested.record_ask(conn, user, "movie", key.tmdb_id, now_utc())
    return joined


def _ask_for_episodes(
    conn: sqlite3.Connection,
    engine: Engine,
    title: Title,
    name: str,
    season: int,
    episodes: frozenset[EpisodeRef],
    user: str,
    *,
    admin: bool,
    starts: bool,
) -> AddResult:
    """Want *episodes*, and note the season as asked for by *user*; with none, another's ask has
    them on their way and *user* joins it. *starts* says that this press is what has them
    fetched again, though the season may be wanted already."""
    key = title.key
    show = show_ids(conn, key.tmdb_id, title.tvdb_id, title)
    state = engine.states([key]).get(key)
    was_wanted = any(s.number == season and s.wanted for s in state.seasons) if state else False
    started = starts or (bool(episodes) and not was_wanted)
    if episodes:
        try:
            engine.set_episodes_wanted(key, episodes, True, copies=admin)
        except EngineError as exc:
            logger.warning("Lost episodes of %s could not be asked for", key, exc_info=True)
            return AddResult("refused", str(exc), status=503, reason="unanswered")
    try:
        record_season(
            conn, show, title=name, number=season, actor=user, email=get_user_email(conn, user),
            added=bool(episodes), was_removed=season in season_refusals(conn, show, {season}),
        )  # fmt: skip
    except sqlite3.Error:
        logger.exception("Season %s of %s could not be recorded", season, key)
    requested.record_ask(
        conn, user, "tv", key.tmdb_id, now_utc(), started=started,
        seasons=frozenset({season}), asked_for=frozenset({season}),
    )  # fmt: skip
    forget_built()
    if not episodes:
        said = f"'{name}' is already on its way"
        return AddResult("already_there", said, ok=True, extra={"joined": True})
    return AddResult("added", f"Asked for '{name}' again", ok=True)
