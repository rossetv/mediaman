"""Asking for a title, and asking for a fresh copy of one, for the web and for Claude alike.

Both doors call the functions here, so a request through either has the same checks, the same
limits, the same audit rows and the same "requested by" note. Nothing here reads a web request:
what it needs from the app (the secret key, the caller's address) comes in as an argument.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Literal

from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.domain.auth.password_hash import get_user_email, get_user_role
from mediaman.domain.downloads import requested
from mediaman.domain.downloads import titles as downloads
from mediaman.domain.downloads._notification_claims import STILL_LIVE, live_since
from mediaman.domain.downloads.notifications import record_download_notification as _record_dn
from mediaman.domain.downloads.notifications import requested_tvdb_id
from mediaman.domain.downloads.titles import forget_built
from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    AddOutcome,
    Engine,
    EngineError,
    EngineUnavailable,
    HeldUnder,
    Title,
    TitleKey,
    TitleStatus,
    UnknownTitle,
)
from mediaman.domain.library import catalog as watch_catalog
from mediaman.domain.media_actions import taken_back
from mediaman.domain.media_actions.seasons import (
    SeasonAnswer,
    SeasonPicks,
    add_to_engine_show,
    no_season,
    want_whole_show,
)
from mediaman.domain.setup.progress import setup_note
from mediaman.platform.rate_limit import RateLimiter
from mediaman.shared.audit import log_audit
from mediaman.shared.time import now_iso, now_utc
from mediaman.web.middleware.rate_limit import refusal
from mediaman.web.repository import watch_library as lib
from mediaman.web.repository.library_api import record_redownload
from mediaman.web.repository.season_requests import film_being_deleted, film_removed_by_hand

logger = logging.getLogger(__name__)

# Per-person burst limiter: 20 downloads per minute, 200 per day.
DOWNLOAD_ADMIN_LIMITER = RateLimiter(
    max_attempts=20,
    window_seconds=60,
    max_per_day=200,
    key="actor",
)

# Per-address limiter: 30 downloads per minute (covers unauthenticated / shared sessions).
DOWNLOAD_IP_LIMITER = RateLimiter(max_attempts=30, window_seconds=60)

# A fresh copy starts a search, so it has its own cap.
REDOWNLOAD_LIMITER = RateLimiter(
    max_attempts=20,
    window_seconds=60,
    max_per_day=200,
    key="actor",
)

# Duplicate-request suppression: identical (username, tmdb_id, media_type, seasons) submissions
# within a short window are one double-click. It is process state so it holds across requests;
# the season set is in the key, so seasons {1,2} do not block a later ask for season {3}.
_DOWNLOAD_DEDUP_WINDOW_SECONDS = 10.0
_download_dedup: dict[tuple[str, int, str, str], float] = {}
_download_dedup_lock = threading.Lock()

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")

ASKING_OFF = "Asking for titles is switched off for you."

Outcome = Literal["added", "already_there", "already_requested", "refused"]


@dataclass(frozen=True)
class AddResult:
    """What became of a request for a title.

    *outcome* says it plainly: ``added`` (asked for), ``already_there`` (the service holds it,
    or has it on its way, which the asker is then noted for too),
    ``already_requested`` (the same ask was just sent) or ``refused``, with a *reason* word.
    *ok* is whether anything is here or on its way; *status* and *extra* are what the web
    answers with.
    """

    outcome: Outcome
    message: str
    ok: bool = False
    status: int = 200
    reason: str | None = None
    extra: Mapping[str, object] = field(default_factory=dict)
    #: This ask is what made the title wanted.
    started: bool = False
    #: Of a show it started: the seasons; None for the whole title.
    started_seasons: frozenset[int] | None = None


@dataclass(frozen=True)
class ItemRef:
    """The title, or the season of a show, to bring back: a movie carries *tmdb_id*, a season
    carries *tvdb_id* and *season_number*."""

    title: str = ""
    tmdb_id: int | None = None
    tvdb_id: int | None = None
    season_number: int | None = None


@dataclass(frozen=True)
class Result:
    """What became of a request for a fresh copy: *error* is the machine word of a failure."""

    ok: bool
    message: str
    status: int = 200
    error: str | None = None
    #: Why it cannot be searched for yet, for the page to show in place of its own words.
    setup: str | None = None


def with_note(message: str, note: str) -> str:
    return f"{message.rstrip('.')}. {note}"


def _added(title: str) -> AddResult:
    return AddResult("added", f"Asked for {title}", ok=True)


def _no(outcome: Outcome, reason: str, message: str, status: int, **extra: object) -> AddResult:
    return AddResult(outcome, message, status=status, reason=reason, extra=extra)


def may_ask(
    conn: sqlite3.Connection,
    user: str,
    kind: str = "",
    tmdb_id: int = 0,
    parts: taken_back.Parts | None = None,
) -> taken_back.Claim | None:
    """Whether *user* may make this ask: the one rule of every way of asking, read at each.
    None when asking is switched off for them, unless *parts* of the title are what they stopped
    of late: the claim is then theirs to give back should the ask fail."""
    row = conn.execute("SELECT may_ask FROM admin_users WHERE username = ?", (user,)).fetchone()
    if row is None or row[0]:
        return taken_back.Claim()
    claim = None if parts is None else taken_back.claim(user, kind, tmdb_id, parts)
    if claim is None:
        logger.info("asking.refused user=%s", _sanitise_log_field(user))
    return claim


def asking_off() -> AddResult:
    """The answer to an ask the rule refuses. Trying again would not change it."""
    extra = {"reason": "asking_off", "retry": False, "unchanged": True}
    return AddResult("refused", ASKING_OFF, status=403, reason="asking_off", extra=extra)


def sanitise_title(title: str | None) -> str:
    """*title* with control characters dropped and cut to 256 characters."""
    if not title:
        return ""
    return _CONTROL_CHARS_RE.sub("", title).strip()[:256]


def _seasons_dedup_token(
    monitored_seasons: list[int] | None,
    search_seasons: list[int] | None,
) -> str:
    """Return a stable token for the season selection. None (all seasons) and an empty list
    stay distinct, so "monitor everything" cannot collide with "monitor only season 1";
    sorting makes it order-stable.
    """
    mon = (
        "*"
        if monitored_seasons is None
        else ",".join(str(season) for season in sorted(monitored_seasons))
    )
    srch = (
        "*"
        if search_seasons is None
        else ",".join(str(season) for season in sorted(search_seasons))
    )
    return f"m={mon};s={srch}"


def _is_duplicate_download(
    username: str,
    tmdb_id: int,
    media_type: str,
    seasons_token: str = "",
) -> bool:
    """Return True if an identical request was submitted within the dedup window; stale entries
    are cleaned on each call to bound memory.
    """
    key = (username, tmdb_id, media_type, seasons_token)
    now = time.monotonic()
    with _download_dedup_lock:
        stale = [
            k for k, ts in _download_dedup.items() if now - ts > _DOWNLOAD_DEDUP_WINDOW_SECONDS
        ]
        for k in stale:
            _download_dedup.pop(k, None)
        if key in _download_dedup:
            return True
        _download_dedup[key] = now
        return False


def _reset_download_dedup_for_tests() -> None:
    """Forget every recent submission, so a test can repeat one it already made."""
    with _download_dedup_lock:
        _download_dedup.clear()


def _release_download(
    username: str,
    tmdb_id: int,
    media_type: str,
    seasons_token: str = "",
) -> None:
    """Forget a dedup entry so a request that added nothing can be retried at once."""
    with _download_dedup_lock:
        _download_dedup.pop((username, tmdb_id, media_type, seasons_token), None)


def forget_asked(kind: str, tmdb_id: int) -> None:
    """The title has been cancelled: whoever asks for it next is no second press of the same ask."""
    with _download_dedup_lock:
        for key in [k for k in _download_dedup if k[1:3] == (tmdb_id, kind)]:
            del _download_dedup[key]


def check_limits(user: str, client_ip: str | None = None) -> AddResult | None:
    """The refusal for a person (and, when given, an address) over the download limits, or None."""
    if not DOWNLOAD_ADMIN_LIMITER.check(user):
        logger.warning("search.download_throttled user=%s", _sanitise_log_field(user))
        return _no("refused", "rate_limited", refusal(DOWNLOAD_ADMIN_LIMITER, user), 429)
    if client_ip is not None and not DOWNLOAD_IP_LIMITER.check(client_ip):
        logger.warning("search.download_ip_throttled ip=%s", client_ip)
        return _no("refused", "rate_limited", refusal(DOWNLOAD_IP_LIMITER, client_ip), 429)
    return None


def _via_note(via: str) -> str:
    """The words an audit line carries for a request that did not come through the web."""
    return "" if via == "web" else f" via {via}"


def _already_there(
    conn: sqlite3.Connection, title: str, mark: Callable[[], None] | None
) -> AddResult:
    """The answer for a title the service already holds; *mark* notes it, as sent, to the
    caller's own list."""
    if mark is not None:
        try:
            with conn:
                mark()
        except sqlite3.Error:
            logger.exception("'%s' could not be marked downloaded", title)
    said = f"'{title}' has already been added"
    return _no("already_there", "already_there", said, 409)


def on_its_way(engine: Engine, key: TitleKey) -> bool:
    """Whether the title is tracked and something of it is still to come."""
    state = engine.states([key]).get(key)
    return state is not None and state.status not in (
        TitleStatus.IN_LIBRARY,
        TitleStatus.NOT_WANTED,
    )


def _nearly_there(
    conn: sqlite3.Connection, secret_key: str, key: TitleKey, seasons: Collection[int] | None
) -> bool:
    """Whether the title, or the one season of it asked for, is in place and only waits for Plex
    to list it: until then nobody can watch it, and its mail is still to come."""
    row = downloads.find(conn, secret_key, f"{key.kind}-{key.tmdb_id}")
    if row is None or not row.item.get("arriving"):
        return False
    return key.kind == "movie" or set(seasons or ()) == {e.season for e in row.arrived}


def removed_film_refusal(
    conn: sqlite3.Connection, engine: Engine, title: str, tmdb_id: int, role: str | None
) -> str | None:
    """Why this person's press may not fetch the film: an admin deleted it, and the press would
    bring it back. None when it may."""
    key = TitleKey("movie", tmdb_id)
    state = engine.states([key]).get(key)
    if role == "admin" or (state is not None and state.status is not TitleStatus.NOT_WANTED):
        return None
    if not film_removed_by_hand(conn, tmdb_id):
        return None
    return removed_film_words(title)


def removed_film_words(title: str) -> str:
    return f"'{title}' was deleted by an admin, so only an admin can bring it back."


def leaving_film_refusal(conn: sqlite3.Connection, title: str, tmdb_id: int) -> str | None:
    """Why nobody may ask for the film now: it is being deleted, though it may be here still.
    None when it is not."""
    if not film_being_deleted(conn, tmdb_id):
        return None
    return f"'{title}' is about to be deleted: keep it first."


#: The titles being read for their first ask, by kind and TMDB id, once for each such ask.
_reading: list[tuple[str, int]] = []


def being_read(kind: str, tmdb_id: int) -> bool:
    return (kind, tmdb_id) in _reading


def mark_unread_ask(
    conn: sqlite3.Connection,
    kind: Literal["movie", "tv"],
    tmdb_id: int,
    email: str | None,
    username: str | None,
    asked: str | None,
) -> None:
    """Mark the person's unsent note of the title as of an ask the engine may not have taken,
    *asked* holding its seasons as JSON; None takes the mark off. Does not commit."""
    conn.execute(
        "UPDATE download_notifications SET unread_ask = ? WHERE media_type = ? AND tmdb_id = ?"
        " AND notified = 0 AND (username = ? OR (username IS NULL AND email = ?))",
        (asked, kind, tmdb_id, username, email or ""),
    )


def keep_if_read_fails(
    conn: sqlite3.Connection,
    kind: Literal["movie", "tv"],
    tmdb_id: int,
    email: str | None,
    username: str | None,
    seasons: Collection[int] | None,
) -> None:
    """For an ask made while another's was having the title read: should that read fail, the
    title is dropped, so this one is carried out from its note."""
    try:
        with conn:
            mark_unread_ask(conn, kind, tmdb_id, email, username, _as_asked(seasons))
    except sqlite3.Error:
        logger.exception("The ask of %s %s could not be kept", kind, tmdb_id)


def _as_asked(seasons: Collection[int] | None) -> str:
    return json.dumps(None if seasons is None else sorted(seasons))


@contextmanager
def noted_while_read(
    conn: sqlite3.Connection,
    engine: Engine,
    kind: Literal["movie", "tv"],
    tmdb_id: int,
    title: str,
    email: str | None,
    username: str | None,
    seasons: Collection[int] | None,
) -> Iterator[None]:
    """Keep the ask of a title not yet tracked on record while the engine reads it, which a
    restart can cut short: ``finish_unread_asks`` carries it out then. Taken back once the read
    is over, for the caller to note what became of the ask."""
    if engine.title_for(kind, tmdb_id=tmdb_id) is not None:
        yield
        return
    asked_at = now_utc()
    note = None
    reading = False
    try:
        with conn:
            note = _record_dn(
                conn,
                email=email or "",
                title=title,
                media_type=kind,
                tmdb_id=tmdb_id,
                service="radarr" if kind == "movie" else "sonarr",
                # One season asked is mailed for by itself, and a press for it adds no second.
                season_number=next(iter(seasons)) if seasons and len(seasons) == 1 else None,
                username=username,
            )
            mark_unread_ask(conn, kind, tmdb_id, email, username, _as_asked(seasons))
            # Before the commit: whoever sees the note sees that it is being read.
            _reading.append((kind, tmdb_id))
            reading = True
        if username:
            asked_for = None if seasons is None else frozenset(seasons)
            requested.record(conn, username, kind, tmdb_id, asked_at, asked_for=asked_for)
    except sqlite3.Error:
        logger.exception("The ask for '%s' could not be noted ahead", title)
    try:
        yield
    finally:
        try:
            with conn:
                conn.execute("DELETE FROM download_notifications WHERE id = ?", (note,))
                mark_unread_ask(conn, kind, tmdb_id, email, username, None)
                requested.withdraw(conn, kind, tmdb_id, asked_at)
        except sqlite3.Error:
            logger.exception("The note made ahead for '%s' could not be taken back", title)
        finally:
            if reading:
                _reading.remove((kind, tmdb_id))


def finish_unread_asks(
    conn: sqlite3.Connection, engine: Engine, only: TitleKey | None = None
) -> None:
    """Carry out, as asked, each ask a read did not see to its end: one a restart cut short, or
    one made while another's read then failed. One that cannot be yet is left for the next
    round, until it expires: then it is closed as given up, with no mail. With *only*, those of
    that title."""
    with conn:
        conn.execute(
            "UPDATE download_notifications SET notified = 1, gave_up_at = ?,"
            " gave_up_seasons = NULLIF(unread_ask, 'null'), unread_ask = NULL"
            f" WHERE unread_ask IS NOT NULL AND notified = 0 AND NOT {STILL_LIVE}",  # nosec B608
            (now_iso(), live_since()),
        )
    sql = (
        "SELECT id, media_type, tmdb_id, title, email, username, unread_ask, created_at"
        " FROM download_notifications"
        " WHERE unread_ask IS NOT NULL AND notified = 0"
    )
    params: tuple[object, ...] = ()
    if only is not None:
        sql += " AND media_type = ? AND tmdb_id = ?"
        params = (only.kind, only.tmdb_id)
    for row in conn.execute(sql, params).fetchall():
        if being_read(row["media_type"], row["tmdb_id"]):
            continue
        try:
            _carry_out(conn, engine, row)
        # A ValueError is a season the engine has not read yet.
        except (EngineError, ValueError, sqlite3.Error):
            logger.warning("'%s', asked for, could not be taken yet", row["title"], exc_info=True)


def _carry_out(conn: sqlite3.Connection, engine: Engine, row: sqlite3.Row) -> None:
    kind, tmdb_id, title, username = (
        row["media_type"],
        row["tmdb_id"],
        row["title"],
        row["username"],
    )
    seasons = json.loads(row["unread_ask"])
    role = get_user_role(conn, username or "")
    if kind == "movie" and removed_film_refusal(conn, engine, title, tmdb_id, role):
        with conn:
            conn.execute("DELETE FROM download_notifications WHERE id = ?", (row["id"],))
        return
    key = TitleKey(kind, tmdb_id)
    wanted = None if seasons is None else frozenset(seasons)
    try:
        added = engine.add_title(key) if kind == "movie" else engine.add_title(key, wanted)
    except HeldUnder as held:
        _carry_out_held(conn, engine, row, held.tmdb_id)
        return
    with conn:
        conn.execute(
            "UPDATE download_notifications SET unread_ask = NULL WHERE id = ?", (row["id"],)
        )
        if username and added.outcome is not AddOutcome.ALREADY_TRACKED:
            detail = _added_detail(title, kind, username, "web", tmdb_id)
            log_audit(conn, title, "downloaded", detail, actor=username)
    # Such an ask is of a title that was not tracked, though the read it was cut short in may have
    # tracked it: this ask is what made it wanted all the same. One tracked only later is somebody
    # else's.
    if username:
        started = added.outcome is not AddOutcome.ALREADY_TRACKED or not _tracked_after(
            conn, key, row["created_at"]
        )
        requested.record(
            conn, username, kind, tmdb_id, now_utc(),
            started=started, seasons=wanted, asked_for=wanted,
        )  # fmt: skip


def _carry_out_held(
    conn: sqlite3.Connection, engine: Engine, row: sqlite3.Row, tmdb_id: int
) -> None:
    """``_carry_out`` for a show that was held all along, as *tmdb_id*: by the rules of one that
    is there, and noted under that id."""
    tracked = engine.title_for("tv", tmdb_id=tmdb_id)
    if tracked is None:  # gone since: the next round adds it
        return
    title, email, username = row["title"], row["email"], row["username"]
    seasons = json.loads(row["unread_ask"])
    actor = username or ""
    # Left on the old note, its TVDB id would have the new one taken for a second of it.
    with conn:
        conn.execute("UPDATE download_notifications SET tvdb_id = NULL WHERE id = ?", (row["id"],))
    if seasons is None:
        result = _engine_whole_show(conn, engine, tracked, title, email, actor, "web", None)
    else:
        answer = add_to_engine_show(
            conn, engine, tracked=tracked, title=title, numbers=seasons, actor=actor, email=email
        )
        results = answer.extra.get("seasons")
        if isinstance(results, list) and any(s["result"] == "failed" for s in results):
            return  # what was taken is found so at the next round
        result = _from_seasons(answer, None, conn, title)
    if result.outcome == "refused":
        # It waits, to be tried again. Nobody looks for it, so no mail may say somebody does.
        with conn:
            conn.execute(
                "UPDATE download_notifications SET looking_sent_at = ? WHERE id = ?",
                (now_iso(), row["id"]),
            )
        return
    with conn:
        if result.outcome == "already_there" and not result.ok:
            # Nobody was there to be told so: the mail says it.
            _record_dn(
                conn, email=email, title=title, media_type="tv", service="sonarr",
                tmdb_id=tmdb_id, tvdb_id=tracked.tvdb_id, username=username,
            )  # fmt: skip
        conn.execute("DELETE FROM download_notifications WHERE id = ?", (row["id"],))
        for table, over in (("user_download_requests", "done_at"), ("asks", "ended_at")):
            conn.execute(
                f"DELETE FROM {table} WHERE media_type = 'tv' AND tmdb_id = ? AND {over} IS NULL"  # nosec B608
                " AND user_id = (SELECT id FROM admin_users WHERE username = ?)",
                (row["tmdb_id"], username),
            )
    if username and (result.ok or result.outcome == "already_there"):
        requested.record(
            conn, username, "tv", tmdb_id, now_utc(), started=result.started,
            seasons=result.started_seasons,
            asked_for=None if seasons is None else frozenset(seasons),
        )  # fmt: skip


def _tracked_after(conn: sqlite3.Connection, key: TitleKey, asked_at: str) -> bool:
    """Whether the title came in well after an ask made at *asked_at*, so not by its read, which
    tracks it at once."""
    table = "engine_movies" if key.kind == "movie" else "engine_series"
    row = conn.execute(
        f"SELECT julianday(added_at) > julianday(?, '+1 minute') FROM {table} WHERE tmdb_id = ?",  # nosec B608
        (asked_at, key.tmdb_id),
    ).fetchone()
    return row is not None and bool(row[0])


def _join_ask(
    conn: sqlite3.Connection,
    title: str,
    kind: Literal["movie", "tv"],
    tmdb_id: int,
    tvdb_id: int | None,
    notify_email: str | None,
    actor: str,
    mark: Callable[[], None] | None,
    kept_out: str = "",
    season_number: int | None = None,
) -> AddResult:
    """The answer for a title, or its season *season_number*, somebody else's ask has on its way:
    this person is mailed too."""
    try:
        with conn:
            if mark is not None:
                mark()
            _record_dn(
                conn,
                email=notify_email or "",
                title=title,
                media_type=kind,
                tmdb_id=tmdb_id,
                tvdb_id=tvdb_id,
                service="radarr" if kind == "movie" else "sonarr",
                season_number=season_number,
                username=actor or None,
            )
    except sqlite3.Error:
        logger.exception("Who else asked for '%s' could not be recorded", title)
    message = f"'{title}' is already on its way"
    if kept_out:
        message = with_note(message, kept_out)
    return AddResult("already_there", message, ok=True, extra={"joined": True})


def _from_seasons(
    answer: SeasonAnswer, mark: Callable[[], None] | None, conn: sqlite3.Connection, title: str
) -> AddResult:
    """The result of adding seasons to a show the engine tracks, noting it with *mark* when the
    seasons were all recorded."""
    seasons = answer.extra.get("seasons")
    results = [s["result"] for s in seasons] if isinstance(seasons, list) else []
    if not answer.ok:
        return AddResult(
            "refused",
            answer.message,
            status=answer.status,
            # One about to be deleted, which is not noted as asked for.
            reason="leaving" if answer.status == 409 else "seasons",
            extra=answer.extra,
        )
    # Where a season could not be recorded, noting it would wait as long for the same lock.
    if mark is not None and "unrecorded" not in results:
        try:
            with conn:
                mark()
        except sqlite3.Error:
            logger.exception("'%s' could not be marked downloaded", title)
    outcome: Outcome = "added" if "asked" in results else "already_there"
    return AddResult(
        outcome,
        answer.message,
        ok=True,
        extra=answer.extra,
        started=bool(answer.started),
        started_seasons=answer.started,
    )


def refusal_setup(conn: sqlite3.Connection, role: str | None, exc: EngineUnavailable) -> str | None:
    """The setup sentence where unfinished setup is why the engine refused, else None."""
    if str(exc) in (current.STARTING, current.DOWNLOADS_OFF):
        return None
    return setup_note(conn, role, refused=True)


def engine_refusal(conn: sqlite3.Connection, role: str | None, exc: EngineUnavailable) -> str:
    """What a person is told while the engine cannot be asked: that it is starting or that
    downloads are switched off, or that setup is unfinished; anything else it said, to an admin
    only."""
    if note := refusal_setup(conn, role, exc):
        return note
    said = str(exc)
    if said in (current.STARTING, current.DOWNLOADS_OFF) or role == "admin":
        return said
    return "Downloads aren’t answering right now."


def _engine_unavailable(conn: sqlite3.Connection, role: str, exc: EngineUnavailable) -> AddResult:
    note = refusal_setup(conn, role, exc)
    extra = {"setup": note} if note else {}
    return _no("refused", "unanswered", engine_refusal(conn, role, exc), 503, **extra)


def _ask_engine(
    conn: sqlite3.Connection,
    *,
    kind: Literal["movie", "tv"],
    title: str,
    tmdb_id: int,
    picks: SeasonPicks,
    notify_email: str | None,
    actor: str,
    role: str,
    via: str,
    mark: Callable[[], None] | None,
    starts: bool | None,
) -> AddResult:
    try:
        engine = current.engine()
        # A press after a restart comes after what it cut short, so that it is asked for once.
        finish_unread_asks(conn, engine, TitleKey(kind, tmdb_id))
        if kind == "movie":
            return _engine_movie(
                conn, engine, title, tmdb_id, notify_email, actor, role, via, mark, starts
            )
        return _engine_show(conn, engine, title, tmdb_id, picks, notify_email, actor, via, mark)
    except EngineUnavailable as exc:
        return _engine_unavailable(conn, role, exc)
    except UnknownTitle:
        return _no("refused", "not_found", "The download service doesn’t know this title.", 404)


def _engine_movie(
    conn: sqlite3.Connection,
    engine: Engine,
    title: str,
    tmdb_id: int,
    notify_email: str | None,
    actor: str,
    role: str,
    via: str,
    mark: Callable[[], None] | None,
    starts: bool | None,
) -> AddResult:
    key = TitleKey("movie", tmdb_id)
    if refused := removed_film_refusal(conn, engine, title, tmdb_id, role):
        return _no("refused", "removed", refused, 403)
    if refused := leaving_film_refusal(conn, title, tmdb_id):
        return _no("refused", "leaving", refused, 409)
    state = engine.states([key]).get(key)
    if role != "admin" and state is not None and state.status is TitleStatus.IN_LIBRARY:
        # Asked of the engine, it would lift what an admin stopped of it.
        return _already_there(conn, title, mark)
    with noted_while_read(conn, engine, "movie", tmdb_id, title, notify_email, actor, None):
        added = engine.add_title(key)
    outcome = added.outcome
    if outcome is AddOutcome.ALREADY_TRACKED and starts is None:
        if not on_its_way(engine, key):
            return _already_there(conn, title, mark)
        tvdb_id = added.title.tvdb_id
        return _join_ask(conn, title, "movie", tmdb_id, tvdb_id, notify_email, actor, mark)
    if outcome is AddOutcome.EVICTED:
        # Pressing Download on a film left unwanted wants it again.
        engine.set_wanted(key, True)
    _record_engine_add(conn, title, "movie", tmdb_id, None, notify_email, actor, via, mark)
    return replace(_added(title), started=starts is not False)


def _engine_show(
    conn: sqlite3.Connection,
    engine: Engine,
    title: str,
    tmdb_id: int,
    picks: SeasonPicks,
    notify_email: str | None,
    actor: str,
    via: str,
    mark: Callable[[], None] | None,
) -> AddResult:
    key = TitleKey("tv", tmdb_id)
    seasons = picks.to_add()
    tracked = engine.title_for("tv", tmdb_id=tmdb_id)
    if tracked is not None and seasons is None:
        return _engine_whole_show(conn, engine, tracked, title, notify_email, actor, via, mark)
    if tracked is not None and not picks.search_seasons:
        return _already_there(conn, title, mark)
    if tracked is not None:
        answer = add_to_engine_show(
            conn,
            engine,
            tracked=tracked,
            title=title,
            numbers=picks.search_seasons or (),
            actor=actor,
            email=notify_email,
        )
        return _from_seasons(answer, mark, conn, title)
    if seasons is not None and not seasons:
        return _from_seasons(no_season(), None, conn, title)
    wanted = None if seasons is None else frozenset(seasons)
    try:
        with noted_while_read(conn, engine, "tv", tmdb_id, title, notify_email, actor, wanted):
            added = engine.add_title(key, wanted)
    except ValueError:
        return _no("refused", "seasons", "Some of those seasons can’t be asked for yet.", 400)
    tvdb_id = added.title.tvdb_id
    if added.outcome is AddOutcome.ALREADY_TRACKED:
        # Another ask added it meanwhile, and may still be reading it.
        return _join_ask(conn, title, "tv", tmdb_id, tvdb_id, notify_email, actor, mark)
    _record_engine_add(
        conn, title, "tv", tmdb_id, tvdb_id, notify_email, actor, via, mark,
        # One season asked is mailed for by itself, as while the show was read.
        season_number=next(iter(wanted)) if wanted and len(wanted) == 1 else None,
    )  # fmt: skip
    return replace(_added(title), started=True, started_seasons=wanted)


def _engine_whole_show(
    conn: sqlite3.Connection,
    engine: Engine,
    tracked: Title,
    title: str,
    notify_email: str | None,
    actor: str,
    via: str,
    mark: Callable[[], None] | None,
) -> AddResult:
    key, tvdb_id = tracked.key, tracked.tvdb_id
    asked = want_whole_show(conn, engine, tracked, actor=actor)

    def claimed(result: AddResult) -> AddResult:
        # An ask that adds no season may still be what has the later ones wanted.
        return replace(result, started=bool(asked.started), started_seasons=asked.started)

    if asked.added:
        _record_engine_add(
            conn,
            title,
            "tv",
            key.tmdb_id,
            tvdb_id,
            notify_email,
            actor,
            via,
            mark,
            # The name under which a season's deletion is seen to be asked for again.
            audit_id=f"tvdb:{tvdb_id}" if asked.restored and tvdb_id else None,
        )
        result = _added(title)
        if asked.kept_out:
            result = replace(result, message=with_note(result.message, asked.kept_out))
        return claimed(result)
    if on_its_way(engine, key):
        joined = _join_ask(
            conn, title, "tv", key.tmdb_id, tvdb_id, notify_email, actor, mark, asked.kept_out
        )
        return claimed(joined)
    if asked.kept_out:
        reason = "leaving" if asked.status == 409 else "seasons"
        return _no("refused", reason, asked.kept_out, asked.status)
    return _already_there(conn, title, mark)


def _added_detail(title: str, kind: str, actor: str, via: str, tmdb_id: int) -> str:
    """The audit line of an add: who asked for what is read back from it."""
    if kind == "movie":
        return f"Added film '{title}' by {actor}{_via_note(via)} [tmdb:{tmdb_id}]"
    return f"Added show '{title}' by {actor}{_via_note(via)}"


def _record_engine_add(
    conn: sqlite3.Connection,
    title: str,
    kind: Literal["movie", "tv"],
    tmdb_id: int,
    tvdb_id: int | None,
    notify_email: str | None,
    actor: str,
    via: str,
    mark: Callable[[], None] | None,
    *,
    audit_id: str | None = None,
    season_number: int | None = None,
) -> None:
    """Note what the engine took."""
    try:
        with conn:
            if mark is not None:
                mark()
            _record_dn(
                conn,
                email=notify_email or "",
                title=title,
                media_type=kind,
                tmdb_id=tmdb_id,
                tvdb_id=tvdb_id,
                service="radarr" if kind == "movie" else "sonarr",
                season_number=season_number,
                username=actor or None,
            )
            if actor:  # an ask from an address alone names nobody
                log_audit(
                    conn,
                    audit_id or title,
                    "downloaded",
                    _added_detail(title, kind, actor, via, tmdb_id),
                    actor=actor,
                )
    except sqlite3.Error:
        # The engine took the add: the answer says so, whatever could be noted of it.
        logger.exception("'%s' was asked for but could not be recorded", title)


def _waiting(
    kind: Literal["movie", "tv"], tmdb_id: int, asked_seasons: frozenset[int] | None
) -> bool:
    """Whether the engine still has something to search for of what was asked: the title whole
    where *asked_seasons* is None."""
    key = TitleKey(kind, tmdb_id)
    try:
        state = current.engine().states([key]).get(key)
    except EngineError:
        return False
    if state is None:
        return False
    status = watch_catalog.whole_status(state, asked_seasons)
    return status in (TitleStatus.QUEUED, TitleStatus.PARTIAL)


def _told_setup(
    conn: sqlite3.Connection,
    role: str,
    result: AddResult,
    kind: Literal["movie", "tv"],
    tmdb_id: int,
    asked_seasons: frozenset[int] | None,
) -> AddResult:
    """*result* with the setup sentence, where what was asked for now waits on setup."""
    seasons = result.extra.get("seasons")
    if result.outcome == "already_there":
        if not _waiting(kind, tmdb_id, asked_seasons):
            return result
    elif not result.ok or (
        isinstance(seasons, list)
        and not {s["result"] for s in seasons} & {"asked", "already_asked", "unrecorded"}
    ):
        return result
    note = setup_note(conn, role)
    if note is None:
        return result
    return replace(
        result, message=with_note(result.message, note), extra={**result.extra, "setup": note}
    )


def _asked_seasons(kind: Literal["movie", "tv"], picks: SeasonPicks) -> frozenset[int] | None:
    """The seasons of a show *picks* asks to have; None for the whole title."""
    numbers = None if kind == "movie" else picks.to_add()
    return None if numbers is None else frozenset(numbers)


def engine_show_id(
    view: watch_catalog.DownloadView, tmdb_id: int | None, tvdb_id: int | None
) -> int | None:
    """The id the engine holds a show under: *tmdb_id* where it tracks that, else that of the
    series it tracks under *tvdb_id*, which Plex can file under another; else *tmdb_id*."""
    if tmdb_id and view.show_tracked(tmdb_id):
        return tmdb_id
    return (view.tmdb_id_for_tvdb(tvdb_id) if tvdb_id else None) or tmdb_id


def _library_tvdb_id(conn: sqlite3.Connection, tmdb_id: int) -> int | None:
    """The TVDB id mediaman's own rows give the show *tmdb_id*: its scan, then its removals."""
    # No last_* columns: each is kept on its own, so two can be of different Plex matches.
    for sql in (
        "SELECT tvdb_id FROM media_items WHERE tmdb_id = ? AND media_type != 'movie'"
        " AND tvdb_id IS NOT NULL LIMIT 1",
        "SELECT tvdb_id FROM deleted_media WHERE tmdb_id = ? AND tvdb_id IS NOT NULL"
        " AND media_type != 'movie' ORDER BY audit_id DESC LIMIT 1",
    ):
        row = conn.execute(sql, (tmdb_id,)).fetchone()
        if row is not None:
            return int(row[0])
    return None


def held_show(
    conn: sqlite3.Connection,
    view: watch_catalog.DownloadView,
    tmdb_id: int,
    title: str,
    tvdb_id: int | None = None,
) -> tuple[int, int | None]:
    """The id the engine holds the show *tmdb_id*, named *title*, under, as TMDB lists some shows
    twice, and the TVDB id it is known by: *tvdb_id*, else that of an earlier ask, else the one
    mediaman's own rows give. One held under another name is another show, as by the engine's own
    rule (``adopt_plex.tracked``): TMDB has parts of some shows as shows of their own. Not so by a
    *tvdb_id* the caller gives, a deletion's own: that finds the show whatever its name."""
    # Imported here: the engine's modules are loaded only when they are needed.
    from mediaman.domain.engine.decide.whose import name_of

    given = tvdb_id
    tvdb_id = tvdb_id or requested_tvdb_id(conn, tmdb_id) or _library_tvdb_id(conn, tmdb_id)
    held = engine_show_id(view, tmdb_id, tvdb_id) or tmdb_id
    if held != tmdb_id and not given:
        there = view.tracked_show(held)
        if there is None or name_of(there.name) != name_of(title):
            return tmdb_id, None
    return held, tvdb_id


def unread_show(view: watch_catalog.DownloadView, tvdb_id: int | None) -> EngineUnavailable | None:
    """The refusal where a missed read may hide the series held under *tvdb_id*, which an add
    would then make a second copy of."""
    if tvdb_id and isinstance(view, watch_catalog.EngineView) and not view.answers_for("tv"):
        return EngineUnavailable("Downloads aren’t answering right now.")
    return None


def add_title(
    conn: sqlite3.Connection,
    *,
    kind: Literal["movie", "tv"],
    tmdb_id: int,
    seasons: SeasonPicks | None,
    user: str,
    via: str,
    title: str,
    secret_key: str,
    client_ip: str | None = None,
    limited: bool = True,
    mark: Callable[[], None] | None = None,
    ask_held: bool = True,
    starts: bool | None = None,
) -> AddResult:
    """Ask the engine for a film (a "movie"), a show ("tv") or the seasons *seasons* names of
    one, on behalf of *user*, and record it: the notification, the audit row, who asked and
    the watch catalog.

    *limited* applies the per-person limit (and the per-address one, with *client_ip*) and
    suppresses the same ask sent twice at once; a caller with limits of its own passes False.
    *mark* is called, in the transaction that records an add, to note the ask elsewhere, and
    for a title the service already held. With *ask_held* a title the service already holds
    is noted as the asker's too; a caller that answers it differently passes False. *starts* is
    given by a caller that has just set a film the service holds going again: this ask is the
    first one and joins nobody's, and it says whether the film was not wanted before, so that
    taking the ask back may end that.
    """
    view = tvdb_id = None
    if kind == "tv":
        # Before anything is noted: the engine's mails and lists go by its own id.
        view = watch_catalog.download_view()
        # One Plex files under another id is the one its page shows, whatever its name.
        listed = engine_show_id(view, tmdb_id, _library_tvdb_id(conn, tmdb_id)) or tmdb_id
        tmdb_id, tvdb_id = held_show(conn, view, listed, title)
    picks = seasons or SeasonPicks()
    numbers = _asked_seasons(kind, picks)
    parts: taken_back.Parts = taken_back.WHOLE if numbers is None else dict.fromkeys(numbers)

    def ask(tmdb_id: int, *, again: bool = False) -> AddResult:
        claim = may_ask(conn, user, kind, tmdb_id, parts)
        if claim is None:
            return asking_off()
        return claim.settle(lambda: send(tmdb_id, again), lambda result: result.ok)

    def send(tmdb_id: int, again: bool) -> AddResult:
        if view is not None and (unread := unread_show(view, tvdb_id)):
            role = get_user_role(conn, user) or "viewer"
            return _engine_unavailable(conn, role, unread)
        return _add_title(
            conn,
            kind=kind,
            tmdb_id=tmdb_id,
            picks=picks,
            user=user,
            via=via,
            title=title,
            secret_key=secret_key,
            client_ip=client_ip,
            limited=limited,
            mark=mark,
            ask_held=ask_held,
            starts=starts,
            again=again,
        )

    try:
        return ask(tmdb_id)
    except HeldUnder as held:
        # Only TMDB could tell, as the show was about to be added. Nothing is noted yet.
        return ask(held.tmdb_id, again=True)


def _add_title(
    conn: sqlite3.Connection,
    *,
    kind: Literal["movie", "tv"],
    tmdb_id: int,
    picks: SeasonPicks,
    user: str,
    via: str,
    title: str,
    secret_key: str,
    client_ip: str | None,
    limited: bool,
    mark: Callable[[], None] | None,
    ask_held: bool,
    starts: bool | None,
    again: bool,
) -> AddResult:
    """add_title, once the ask is allowed. *again*: the same press, counted already."""
    token = _seasons_dedup_token(picks.monitored_seasons, picks.search_seasons)
    if limited:
        if not again and (over := check_limits(user, client_ip)) is not None:
            return over
        if _is_duplicate_download(user, tmdb_id, kind, token):
            logger.info(
                "search.download_duplicate_suppressed user=%s tmdb=%s type=%s seasons=%s",
                _sanitise_log_field(user),
                tmdb_id,
                kind,
                token,
            )
            return _no(
                "already_requested",
                "duplicate",
                "That request was just sent. Wait a moment before trying again.",
                429,
                duplicate=True,
            )
    try:
        role = get_user_role(conn, user) or "viewer"
        notify_email = get_user_email(conn, user)
        reading = being_read(kind, tmdb_id)
        result = _ask_engine(
            conn,
            kind=kind,
            title=title,
            tmdb_id=tmdb_id,
            picks=picks,
            notify_email=notify_email,
            actor=user,
            role=role,
            via=via,
            mark=mark,
            starts=starts,
        )
        key = TitleKey(kind, tmdb_id)
        if result.outcome == "already_there" and _nearly_there(
            conn, secret_key, key, picks.search_seasons
        ):
            found = current.engine().title_for(kind, tmdb_id=tmdb_id)
            joined = _join_ask(
                conn, title, kind, tmdb_id, found.tvdb_id if found else None, notify_email, user,
                None, season_number=next(iter(picks.search_seasons or ()), None),
            )  # fmt: skip
            result = replace(joined, started=result.started, started_seasons=result.started_seasons)
        result = _told_setup(conn, role, result, kind, tmdb_id, _asked_seasons(kind, picks))
        if result.ok and (reading or being_read(kind, tmdb_id)):
            keep_if_read_fails(conn, kind, tmdb_id, notify_email, user, picks.to_add())
    except BaseException:
        if limited:
            _release_download(user, tmdb_id, kind, token)
        raise
    if limited and not result.ok:
        _release_download(user, tmdb_id, kind, token)
    there = not result.ok and result.outcome == "already_there"
    retaken = there and requested.took_back(conn, user, kind, tmdb_id) is not None
    if result.ok or retaken or (ask_held and result.status == 409 and result.reason != "leaving"):
        try:
            requested.record_ask(
                conn,
                user,
                kind,
                tmdb_id,
                now_utc(),
                via=via,
                started=result.started,
                seasons=result.started_seasons,
                asked_for=_asked_seasons(kind, picks),
            )
            if retaken:
                _mail_again(conn, kind, tmdb_id, title, user, notify_email)
        except (sqlite3.Error, EngineError):
            logger.exception("Who asked for '%s' could not be recorded", title)
        forget_built()
    return result


def _mail_again(
    conn: sqlite3.Connection,
    kind: Literal["movie", "tv"],
    tmdb_id: int,
    title: str,
    user: str,
    email: str | None,
) -> None:
    """Owe *user* a mail of a title on its way that they took back and now ask for again: it is
    what lists it for them, as their first one was closed."""
    key = TitleKey(kind, tmdb_id)
    engine = current.engine()
    state = engine.states([key]).get(key)
    if state is None or state.status in (TitleStatus.IN_LIBRARY, TitleStatus.NOT_WANTED):
        return
    tracked = engine.title_for(kind, tmdb_id=tmdb_id)
    with conn:
        _record_dn(
            conn,
            email=email or "",
            title=title,
            media_type=kind,
            tmdb_id=tmdb_id,
            tvdb_id=tracked.tvdb_id if tracked else None,
            service="radarr" if kind == "movie" else "sonarr",
            username=user,
        )


# --- a fresh copy of a title ---------------------------------------------------------------


def is_evicted_film(conn: sqlite3.Connection, tmdb_id: int | None) -> bool:
    """Whether the film *tmdb_id* was evicted for room and is not back."""
    return tmdb_id is not None and any(
        e.season_number is None and e.tmdb_id == tmdb_id
        for e in lib.evicted_titles(conn, lib.scanned_library_ids(conn), tmdb_ids=[tmdb_id])
    )


def _bad(error: str) -> Result:
    return Result(False, error, 400, error)


def _redownload_audit_id(
    *, media_type: str, tmdb_id: int | None, tvdb_id: int | None, season_number: int | None = None
) -> str:
    # Imported here: that module sits in the routes package, which imports this one.
    from mediaman.web.routes.library_api._redownload_match import _redownload_audit_id as pick

    return pick(
        media_type=media_type, tmdb_id=tmdb_id, tvdb_id=tvdb_id, season_number=season_number
    )


def _engine_redownload(
    conn: sqlite3.Connection,
    engine: Engine,
    item_ref: ItemRef,
    *,
    title: str,
    username: str,
    role: str,
    via: str,
) -> Result:
    """A title the engine tracks is wanted again, one it does not is added."""
    tmdb_id, tvdb_id, season_number = item_ref.tmdb_id, item_ref.tvdb_id, item_ref.season_number
    try:
        if tmdb_id is not None and tvdb_id is None:
            return _engine_redownload_movie(conn, engine, title, tmdb_id, username, via)
        if tvdb_id is not None and tmdb_id is None and season_number is not None:
            return _engine_redownload_season(
                conn, engine, title, tvdb_id, season_number, username, via
            )
    except EngineUnavailable as exc:
        return Result(
            False,
            engine_refusal(conn, role, exc),
            503,
            "engine_unavailable",
            setup=refusal_setup(conn, role, exc),
        )
    except UnknownTitle:
        text = f"The download service doesn’t know '{title}'."
        return Result(False, text, 404, "not_found")
    except ValueError as exc:
        return _bad(str(exc))
    return _bad("Provide tmdb_id for a movie, or tvdb_id and season_number for a season")


def _engine_redownload_movie(
    conn: sqlite3.Connection, engine: Engine, title: str, tmdb_id: int, username: str, via: str
) -> Result:
    key = TitleKey("movie", tmdb_id)
    found = engine.states([key]).get(key)
    if found is not None:
        engine.set_wanted(key, True)
        message = f"Asked for '{title}' again and started a search"
    else:
        engine.add_title(key)
        message = f"Asked for '{title}'"
    record_redownload(
        conn,
        audit_id=_redownload_audit_id(media_type="movie", tmdb_id=tmdb_id, tvdb_id=None),
        audit_detail=f"Re-downloaded '{title}' by {username}{_via_note(via)}",
        actor=username,
        email=get_user_email(conn, username),
        title=title,
        media_type="movie",
        service="radarr",
        tmdb_id=tmdb_id,
    )
    # One wanted already was not switched on by this press.
    started = found is None or found.evicted or found.status is TitleStatus.NOT_WANTED
    requested.record_ask(conn, username, "movie", tmdb_id, now_utc(), via=via, started=started)
    return Result(True, message)


def _show_tmdb_id(conn: sqlite3.Connection, tvdb_id: int) -> int | None:
    """The TMDB id mediaman's own rows give the show *tvdb_id*: its deletions, then its scan."""
    for sql in (
        "SELECT tmdb_id FROM deleted_media WHERE tvdb_id = ? AND tmdb_id IS NOT NULL"
        " AND media_type != 'movie' ORDER BY audit_id DESC LIMIT 1",
        "SELECT tmdb_id FROM media_items WHERE tvdb_id = ? AND tmdb_id IS NOT NULL LIMIT 1",
    ):
        row = conn.execute(sql, (tvdb_id,)).fetchone()
        if row is not None:
            return int(row[0])
    return None


def _engine_redownload_season(
    conn: sqlite3.Connection,
    engine: Engine,
    title: str,
    tvdb_id: int,
    season_number: int,
    username: str,
    via: str,
) -> Result:
    # Imported here: the routes package imports this module.
    from mediaman.web.routes.download._season import already_there, season_name

    what = f"{season_name(season_number).lower()} of '{title}'"
    seasons = frozenset({season_number})
    tracked = engine.title_for("tv", tvdb_id=tvdb_id)
    started = True
    if tracked is None:
        tmdb_id = _show_tmdb_id(conn, tvdb_id)
        if tmdb_id is None:
            raise UnknownTitle(f"no TMDB id is known for the show tvdb:{tvdb_id}")
        key = TitleKey("tv", tmdb_id)
        try:
            engine.add_title(key, seasons)
        except HeldUnder as held:
            # TMDB has another TVDB id for it than Plex.
            tracked = engine.title_for("tv", tmdb_id=held.tmdb_id)
            if tracked is None:
                raise EngineUnavailable("the show is no longer tracked") from None
        message = f"Asked for {what}"
    if tracked is not None:
        key = tracked.key
        state = engine.states([key]).get(key)
        season = (
            next((s for s in state.seasons if s.number == season_number), None) if state else None
        )
        if season is not None and watch_catalog.season_held(season):
            text = already_there(season_number, title)
            return Result(False, text, 409, text)
        started = season is None or season.evicted or not season.wanted
        engine.set_wanted(key, True, seasons)
        message = f"Asked for {what} again and started a search"
    record_redownload(
        conn,
        audit_id=_redownload_audit_id(
            media_type="tv", tmdb_id=None, tvdb_id=tvdb_id, season_number=season_number
        ),
        audit_detail=f"Re-downloaded {what} by {username}{_via_note(via)}",
        actor=username,
        email=get_user_email(conn, username),
        title=title,
        media_type="tv",
        service="sonarr",
        # The mail is sent by the TMDB id: TMDB may have another TVDB id than Plex.
        tmdb_id=key.tmdb_id,
        tvdb_id=tvdb_id,
        season_number=season_number,
    )
    requested.record_ask(
        conn,
        username,
        "tv",
        key.tmdb_id,
        now_utc(),
        via=via,
        started=started,
        seasons=seasons,
        asked_for=seasons,
    )
    return Result(True, message)


def redownload(
    conn: sqlite3.Connection,
    item_ref: ItemRef,
    *,
    user: str,
    role: str,
    via: str,
) -> Result:
    """Bring back a movie (*item_ref* with a TMDB id) or a season of a show (a TVDB id and a
    season number) for *user*. An admin brings back anything deleted; anyone else, only a film
    evicted for room."""
    if may_ask(conn, user) is None:
        return Result(False, ASKING_OFF, 403, "asking_off")
    if not REDOWNLOAD_LIMITER.check(user):
        logger.warning("media.redownload_throttled user=%s", _sanitise_log_field(user))
        text = refusal(REDOWNLOAD_LIMITER, user)
        return Result(False, text, 429, text)
    title = item_ref.title.strip()[:256]
    if not title:
        return _bad("No title provided")
    tmdb_id = item_ref.tmdb_id
    if role != "admin" and not is_evicted_film(conn, tmdb_id):
        return Result(False, "Only an admin can bring this back.", 403, "admins_only")

    try:
        engine = current.engine()
    except EngineUnavailable as exc:
        return Result(
            False,
            engine_refusal(conn, role, exc),
            503,
            "engine_unavailable",
            setup=refusal_setup(conn, role, exc),
        )
    result = _engine_redownload(
        conn,
        engine,
        item_ref,
        title=title,
        username=user,
        role=role,
        via=via,
    )
    if result.ok:
        forget_built()
    note = setup_note(conn, role) if result.ok else None
    if note is None:
        return result
    return replace(result, message=with_note(result.message, note), setup=note)
