"""The engine as the app runs it: each ``Engine`` operation, over the engine tables and the parts
the runtime built from saved settings.

Reads go to ``reads`` and ``events``, writes to ``actions``, searches to the search runner.
Short of ``on`` nothing a person asks for is changed: every write raises ``EngineUnavailable``.
A download's ref is its tracking id; what is still searched for has a ref of its own, which no download call takes.

Live progress comes from the watcher's last read of the download client, never from a call of
its own, so a page view costs the client nothing; a download's speed is how far it got
between the watcher's last two reads.
"""

from __future__ import annotations

import contextlib
import functools
import logging
import sqlite3
import threading
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from datetime import UTC, date, datetime
from functools import partial
from typing import TYPE_CHECKING

from mediaman.domain.engine import api, config_store, state
from mediaman.domain.engine.api import (
    EVENTS_KEPT,
    NO_ROOM,
    STOPPED,
    UNNAMED_PACKS,
    UNWANTED,
    AlreadyImporting,
    EngineUnavailable,
    EpisodeRef,
    GrabRefused,
    QueueItem,
    QueueStatus,
    TitleKey,
    UnknownDownload,
)
from mediaman.domain.engine.clients.base import DownloadClientError, DownloadJob, JobStatus
from mediaman.domain.engine.decide import planner, search_state
from mediaman.domain.engine.decide.rank import name_key
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.grab import allowance
from mediaman.domain.engine.grab.grabber import LacksRoom
from mediaman.domain.engine.importing.run import Ending, disk_is_away, ending
from mediaman.domain.engine.importing.watcher import MISSING, REMOVED_BEFORE_IMPORT
from mediaman.domain.engine.library import asking, presence, store
from mediaman.domain.engine.library.namesakes import FILMS_NOT_THERE_SQL, NOT_THERE_SQL
from mediaman.domain.engine.library.wanted import (
    _EPISODES_FROM,
    _EPISODES_WHERE,
    _MOVIES_FROM,
    _MOVIES_WHERE,
)
from mediaman.domain.engine.live import actions, events, reads, unwritten
from mediaman.domain.engine.metadata.refresh import RefreshSources, refresh_title
from mediaman.domain.engine.search import wishes
from mediaman.domain.engine.search.context import unit_for
from mediaman.domain.engine.search.runner import ToTake
from mediaman.domain.engine.state import (
    GRAB_STATES,
    IMPORT_WAITS_SQL,
    TRIED_ANOTHER,
    own_transaction,
)
from mediaman.shared.time import now_utc, parse_iso_utc

if TYPE_CHECKING:
    from mediaman.domain.engine.clients.base import DownloadClient
    from mediaman.domain.engine.live.runtime import RuntimeParts

logger = logging.getLogger(__name__)

#: A read of the download client older than this is not shown: the client stopped answering.
FRESH_S = 120.0
#: A watcher's good read of the download client this recent, with no failed one since, tells
#: the health check the client answers, and whether it is paused, without asking it.
ANSWERED_S = 5.0
#: How long the health check keeps the client's own answer on whether it is paused.
PAUSE_KEPT_S = 5.0
#: How long the client's folders are kept, and how long it is not asked again after no answer.
FOLDERS_KEPT_S = 300.0
NO_FOLDERS_KEPT_S = 60.0
#: The outcomes of a search that looked and took nothing. One that could not look is made
#: again at the next press, as is one whose download is gone: cancelled, say.
_LOOKED = (
    "none_found",
    "grab_failed",
    search_state.UNNAMED_PACKS,
    search_state.CHOSEN_GONE,
    search_state.CHOSEN_OVER,
)

#: The outcomes of a search that an indexer answered and that brought nothing to take. Unlike
#: ``_LOOKED``, which spares a press the same search, a copy found but not fetched is none.
_CAME_TO_NOTHING = frozenset(
    {
        "none_found",
        "none_taken",
        search_state.ALL_LEFT_OUT,
        search_state.UNNAMED_PACKS,
        search_state.CHOSEN_GONE,
        search_state.CHOSEN_OVER,
    }
)

_ACTIVE = tuple(sorted(GRAB_STATES - {"imported", "failed", "cancelled"}))
_TITLES = {"movie": "engine_movies", "tv": "engine_series"}
#: A grab's state as the queue shows it, before the client's word on it.
_SHOWN = {
    "sending": QueueStatus.QUEUED,
    "queued": QueueStatus.QUEUED,
    "downloading": QueueStatus.DOWNLOADING,
    "completed": QueueStatus.IMPORTING,
    "importing": QueueStatus.IMPORTING,
    "held": QueueStatus.NEEDS_ATTENTION,
}


class LiveEngine:
    """*sources* are the metadata clients a new title is read from; *secret_key* opens the
    saved download client settings the health check reads."""

    def __init__(
        self,
        parts: RuntimeParts,
        *,
        clock: Callable[[], datetime] = now_utc,
        sources: RefreshSources | None = None,
        secret_key: str = "",
    ) -> None:
        self._parts = parts
        self._clock = clock
        self._sources = sources or RefreshSources(tmdb=None)
        self._secret_key = secret_key
        # Downloads resumed since the watcher's read that showed them paused, with that read's
        # time: until a newer read comes they are not shown paused.
        self._resumed: dict[str, float] = {}
        # Web threads read and resume at once.
        self._resumed_lock = threading.Lock()
        self._choosing = threading.Lock()
        # A client's last answer on whether it is paused, and when (the clock's seconds).
        self._paused_kept: tuple[float, DownloadClient, bool] | None = None
        # A client's folders, None when it did not answer, and until when they are kept.
        self._folders_kept: tuple[float, DownloadClient, unwritten.ClientFolders | None] | None = (
            None
        )

    # --- Settings -------------------------------------------------------------

    def indexers_changed(self) -> None:
        """Take up the saved indexers now."""
        try:
            self._parts.reload_indexers()
        # rationale: the save is done; the ticker's own reload tries again.
        except Exception:
            logger.exception("the saved indexers could not be read")

    # --- Titles ---------------------------------------------------------------

    def add_title(
        self,
        key: TitleKey,
        seasons: frozenset[int] | None = None,
        *,
        follow: bool = False,
    ) -> api.Added:
        self._parts.reread_tmdb()
        return actions.add_title(
            self._conn(),
            self._parts.mode,
            key,
            seasons,
            follow=follow,
            now=self._clock(),
            sources=self._sources,
            refresh_title=refresh_title,
            press=functools.partial(self._press_if_needed, self._conn()),
        )

    def _press_if_needed(self, conn: sqlite3.Connection, unit: Unit) -> None:
        """Search for what a person asked for again, unless nothing of it is missing and out,
        a download brings it, or a search already stands for them."""
        now = self._clock()
        title = Unit(unit.kind, unit.title_id)
        if unit in _missing(conn, now, title) and not _search_stands(conn, unit, now):
            self._parts.runner.press(unit)

    def set_wanted(
        self,
        key: TitleKey,
        wanted: bool,
        seasons: frozenset[int] | None = None,
        *,
        search: bool = True,
    ) -> None:
        conn = self._conn()
        now = self._clock()
        actions.set_wanted(
            conn,
            self._parts.mode,
            key,
            wanted,
            seasons,
            now=now,
            press=self._parts.runner.press,
            client=None,
            mapper=self._parts.mapper,
            search=search,
        )
        self._wake()
        if not wanted:
            # Else asking for it again would take up the old search, counted from before.
            unit = unit_for(conn, key)
            _close_waiting(conn, unit, seasons, now)

            def of_seasons(wish: wishes.Wish) -> bool:
                assert wish.chosen is not None
                return (
                    seasons is None or {e.season for e in wish.chosen.release.episodes} <= seasons
                )

            wishes.end_for(conn, unit, now, UNWANTED, of_seasons)

    def unfollow(self, key: TitleKey) -> None:
        actions.unfollow(self._conn(), self._parts.mode, key)

    def states(self, keys: Iterable[TitleKey]) -> Mapping[TitleKey, api.TitleState]:
        conn = self._conn()
        remaining = {t: job.remaining_bytes for t, job in self._jobs().items()}
        for (ref,) in conn.execute(
            "SELECT tracking_id FROM engine_grabs WHERE state IN ('completed', 'importing')"
        ):
            remaining[ref] = 0
        return reads.states(conn, keys, self._clock(), remaining)

    def title_for(
        self,
        kind: api.Kind,
        *,
        tmdb_id: int | None = None,
        tvdb_id: int | None = None,
        path: str | None = None,
    ) -> api.Title | None:
        return reads.title_for(self._conn(), kind, tmdb_id=tmdb_id, tvdb_id=tvdb_id, path=path)

    def titles_for(
        self, asks: Sequence[tuple[api.Kind, int | None, int | None, str | None]]
    ) -> tuple[api.Title | None, ...]:
        return reads.titles_for(self._conn(), asks)

    def episodes(self, key: TitleKey, season: int | None = None) -> tuple[api.EpisodeState, ...]:
        return reads.episodes(self._conn(), key, self._clock(), season)

    def set_episodes_wanted(
        self,
        key: TitleKey,
        episodes: frozenset[EpisodeRef],
        wanted: bool,
        *,
        search: bool = True,
        copies: bool = True,
        for_season: bool = False,
    ) -> None:
        actions.set_episodes_wanted(
            self._conn(),
            self._parts.mode,
            key,
            episodes,
            wanted,
            now=self._clock(),
            press=self._parts.runner.press,
            client=None,
            mapper=self._parts.mapper,
            search=search,
            copies=copies,
            for_season=for_season,
        )
        self._wake()
        if not wanted:

            def of_these(wish: wishes.Wish) -> bool:
                assert wish.chosen is not None
                return episodes.issuperset(wish.chosen.release.episodes)

            conn = self._conn()
            wishes.end_for(conn, unit_for(conn, key), self._clock(), UNWANTED, of_these)

    def ids_of(self, key: TitleKey) -> api.TitleIds:
        return reads.ids_of(self._conn(), key)

    def set_overrides(self, key: TitleKey, overrides: api.Overrides) -> None:
        actions.set_overrides(self._conn(), self._parts.mode, key, overrides)

    # --- What is going on -----------------------------------------------------

    def queue(self) -> tuple[QueueItem, ...]:
        conn = self._conn()
        jobs = self._jobs()
        watcher = self._parts.watcher
        speeds = watcher.speeds() if jobs and watcher is not None else {}
        rows = conn.execute(
            f"SELECT g.* FROM engine_grabs g WHERE {reads.LIVE_SQL} ORDER BY g.id", _ACTIVE
        ).fetchall()
        return (
            *self._downloads(conn, rows, jobs, speeds),
            *self._unfetched(conn),
            *self._searching(conn),
        )

    def _unfetched(self, conn: sqlite3.Connection) -> list[QueueItem]:
        """The copies people chose that wait for room, each held for that as a download is."""
        items = []
        for wish in wishes.chosen(conn, self._clock()):
            assert wish.chosen is not None
            release = wish.chosen.release
            items.append(
                QueueItem(
                    ref=wish.ref,
                    key=wish.key,
                    title=wish.title,
                    status=QueueStatus.NEEDS_ATTENTION,
                    episodes=release.episodes,
                    episode_titles=wish.chosen.episode_titles,
                    release_name=release.name,
                    quality=release.quality,
                    size_bytes=wish.size,
                    remaining_bytes=wish.size,
                    added_at=parse_iso_utc(wish.chosen.since),
                    replaces_existing=wish.chosen.replaces,
                    asked=True,
                    attention=NO_ROOM,
                    unfetched=True,
                    costs_none=wish.spared,
                )
            )
        return items

    def events(
        self,
        after: int = 0,
        *,
        kinds: Collection[api.EventKind] | None = None,
        since: datetime | None = None,
    ) -> tuple[api.Event, ...]:
        kept = self._clock() - EVENTS_KEPT
        return events.read_events(
            self._conn(), after, kinds=kinds, since=kept if since is None else max(since, kept)
        )

    def calendar(self, start: date, end: date) -> tuple[api.CalendarEntry, ...]:
        return reads.calendar(self._conn(), start, end)

    def landing_by_disk(self) -> Mapping[str, tuple[api.Landing, ...]]:
        return reads.landing_by_disk(self._conn())

    def still_to_write(self) -> Mapping[str, tuple[api.DiskUse, ...] | None]:
        return unwritten.still_to_write(
            self._conn(), self._jobs(), self._folders, self._parts.mapper, self._clock()
        )

    def way_in(self, root: str, kind: str) -> tuple[api.Way, ...] | None:
        category = self._parts.categories[config_store.download_kind(self._conn(), kind)]
        return unwritten.way_in(self._conn(), self._folders(), self._parts.mapper, root, category)

    def temp_room(self) -> int | None:
        return unwritten.temp_room(self._folders(), self._jobs())

    def take_back(self, ref: str) -> bool:
        taken = allowance.take_back(self._conn(), ref, self._clock())
        if taken and self._parts.watcher is not None:
            self._parts.watcher.wake()  # it takes the job out of the client
        return taken

    def taken_out(self, ref: str) -> api.TakenOut:
        watcher = self._parts.watcher
        return "not yet" if watcher is None else watcher.taken_out(self._conn(), ref)

    def client_known(self) -> bool:
        if self._parts.client_for() is None:
            return True
        watcher = self._parts.watcher
        return (
            watcher is not None
            and watcher.past_is_known(self._conn())
            and self._folders() is not None
        )

    def wishes(self) -> tuple[tuple[api.Landing, tuple[api.DiskUse, ...]], ...]:
        grabber = self._parts.grabber
        may_fetch = None if grabber is None else grabber.may_fetch
        return wishes.claims(self._conn(), self._clock(), may_fetch)

    def health(self) -> api.Health:
        from mediaman.domain.engine import health_check
        from mediaman.domain.engine.failures import held_problems
        from mediaman.domain.engine.library import plex_match
        from mediaman.domain.library.scanner.repository.settings import (
            read_delete_allowed_roots_setting,
        )

        conn = self._conn()
        client = self._client()
        found = health_check.find(
            conn,
            self._secret_key,
            read_delete_allowed_roots_setting(conn, quiet=True),
            mode=self._parts.mode,
            now=self._clock(),
            paused=None if client is None else partial(self._paused, client),
            read_at=self.client_read_at(),
            patient=True,
        )
        # A second client saved is nothing wrong, only something Settings can tidy.
        on = self._parts.mode == "on"
        away = presence.disconnected(conn) if on else []
        lines = [p.text for p in found.problems if p.code != "nzbget_second"]
        if on:
            # A library's folder is told of among the problems; here are the others.
            said = {p.path for p in found.problems if p.code == "library_away"}
            lines += [presence.why_away(conn, folder) for folder in away if folder not in said]
            told = {*away, *(p.path for p in found.problems if p.code == "not_writable")}
            lines += [
                presence.UNMARKED.format(folder=folder)
                for folder in presence.unmarked(conn)
                if folder not in told
            ]
            if full := allowance.upgrades_waiting(conn):
                lines.append(api.UPGRADES_WAIT.format(folders=" and ".join(full)))
        if self._parts.watcher is not None:
            for title in allowance.made_way(conn, self._parts.watcher.refused()):
                lines.append(api.NOT_REMOVED.format(title=title))
        lines += [
            *held_problems(conn),
            *plex_match.problems(conn),
        ]
        packs = [
            i
            for i in (self._searching(conn) if on and _found_unnamed_packs(conn) else ())
            if i.attention == UNNAMED_PACKS and i.episodes
        ]
        lines += [
            f"{i.title}, season {i.episodes[0].season}: {i.attention[0].lower()}"
            f"{i.attention[1:]}. mediaman goes on looking for others."
            for i in packs
        ]
        return api.Health(
            tuple(lines), tuple(found.problems), asks_of=frozenset(i.key for i in packs)
        )

    def _paused(self, client: DownloadClient) -> bool:
        """Whether the whole download client is paused; raises as the client does when it
        does not answer. A watcher's recent read of jobs says so without a call; otherwise
        the client is asked, its answer kept for ``PAUSE_KEPT_S``."""
        from mediaman.domain.engine.health_check import bounded

        now = self._clock().timestamp()
        watcher = self._parts.watcher
        if watcher is not None:
            read, failed = watcher.last_read(), watcher.last_failed_read()
            if (
                read is not None
                and read[0]
                and now - read[1] <= ANSWERED_S
                and (failed is None or failed < read[1])
            ):
                return any(j.client_paused for j in read[0])
        kept = self._paused_kept
        if kept is not None and kept[1] is client and now - kept[0] < PAUSE_KEPT_S:
            return kept[2]
        # The call under way holds the client, so no other client has its id meanwhile.
        paused = bounded(("paused", id(client)), client.downloads_paused)
        self._paused_kept = (now, client, paused)
        return paused

    # --- Searching and grabbing -------------------------------------------------

    def search_now(self, key: TitleKey, seasons: frozenset[int] | None = None) -> bool:
        _require_on(self._parts.mode)
        conn = self._conn()
        title = unit_for(conn, key)
        for season in seasons or ():
            unit_for(conn, key, season)  # refuses a season the show does not have
        self._end_waits(conn, title, seasons)
        units = [
            u
            for u in sorted(_missing(conn, self._clock(), title), key=lambda u: u.season or 0)
            if seasons is None or u.season in seasons
        ]
        for unit in units:
            if unit.kind == "movie":  # a press begins a season's count anew itself
                state.reset_attempts(conn, "movie", unit.title_id, self._clock().isoformat())
            self._parts.runner.press(unit)
        return bool(units)

    def _end_waits(
        self, conn: sqlite3.Connection, title: Unit, seasons: frozenset[int] | None
    ) -> None:
        """Stop the title's held downloads that would only be fetched again: a person asks now. One
        that brings another copy goes on, as nothing is missing without it."""
        for grab in conn.execute(
            "SELECT id, tracking_id, last_error FROM engine_grabs WHERE state = 'held'"
            " AND origin != 'upgrade' AND kind = ? AND title_id = ?",
            (title.kind, title.title_id),
        ).fetchall():
            its = {season for _, _, season in state.grab_units(conn, grab["id"])}
            if ending(str(grab["last_error"])) is Ending.AGAIN and (
                seasons is None or its & seasons
            ):
                with contextlib.suppress(AlreadyImporting):
                    self.cancel(grab["tracking_id"])

    def search_releases(
        self, key: TitleKey, season: int | None = None, episode: int | None = None
    ) -> tuple[api.Release, ...]:
        return self._parts.runner.search_releases(key, season, episode)

    def can_redownload(self, key: TitleKey, season: int | None = None) -> bool:
        return self._parts.runner.can_redownload(key, season)

    def offers(
        self, key: TitleKey, season: int | None = None, episode: int | None = None
    ) -> api.Offers:
        return self._parts.runner.offers(key, season, episode)

    def last_choice(
        self, key: TitleKey, season: int | None = None, episode: int | None = None
    ) -> api.LastChoice | None:
        return wishes.last_choice(self._conn(), key, season, episode)

    def choose(
        self,
        key: TitleKey,
        copy_id: str,
        season: int | None = None,
        episode: int | None = None,
        *,
        by: str | None = None,
    ) -> api.Choice:
        _require_on(self._parts.mode)
        grabber = self._parts.grabber
        if grabber is None:
            raise EngineUnavailable("no download client is set up")
        runner = self._parts.runner
        # Presses take turns, so that a second sees what the first set going.
        with self._choosing:
            conn = self._conn()
            take = runner.chosen_copy(key, copy_id, season, episode)
            if here := self._on_its_way(conn, take):
                return here
            release = take.release
            if any(r.reason is api.Reason.NOTHING_NEW for r in release.rejections):
                raise api.GrabRefused(api.NOTHING_NEW)
            verdict, ctx = runner.verdict_for(release, replace_existing=take.replaces, by_hand=True)
            its = verdict.candidate.episode_ids if key.kind == "tv" else (ctx.unit.title_id,)
            try:
                ref = grabber.grab(
                    verdict, ctx, origin="press", replace_existing=take.replaces, pressed=True,
                    picked=True, by_hand=True,
                )  # fmt: skip
            except LacksRoom:
                if release.size_bytes > allowance.room_after_removals(conn, ctx.unit, key)(its):
                    raise api.NoRoom from None
                ref = wishes.keep(
                    conn, ctx.unit, verdict.candidate, self._clock(), picked=True, by_hand=True
                )
                wishes.record_choice(conn, ctx.unit, key, season, release, ref, by)
                return self._choice(conn, ctx.unit, release.name, ref, its, waits=True)
            except GrabRefused:
                # A search of the engine's own may have been quicker.
                if here := self._on_its_way(
                    conn, runner.chosen_copy(key, copy_id, season, episode)
                ):
                    return here
                raise
            wishes.record_choice(conn, ctx.unit, key, season, release, ref, by)
            wishes.give_way(conn, ctx.unit, its, self._clock())
            wishes.tidy(conn, self._clock())
            return self._choice(conn, ctx.unit, release.name, ref, its)

    def _on_its_way(self, conn: sqlite3.Connection, take: ToTake) -> api.Choice | None:
        """The copy of *take* as it is already coming for what was asked, or waits, chosen by
        hand; None where it is to be fetched. Raises ``AlreadyComing`` where nothing of what was
        asked is free of another copy's download."""
        release, unit, asked, free, _ = take
        item = "movie_id" if unit.kind == "movie" else "episode_id"
        rows = conn.execute(
            # rationale: only "?" placeholders are interpolated; every value is bound
            "SELECT g.tracking_id, g.release_title FROM engine_grabs g"  # nosec B608
            " JOIN engine_grab_items i ON i.grab_id = g.id AND i.active = 1"
            f" WHERE i.{item} IN ({_marks(asked)}) ORDER BY g.id",
            asked,
        ).fetchall()
        for row in rows:
            if name_key(row["release_title"]) == name_key(release.name):
                held = conn.execute(
                    f"SELECT i.{item} FROM engine_grab_items i"  # nosec B608
                    " JOIN engine_grabs g ON g.id = i.grab_id WHERE g.tracking_id = ?",
                    (row["tracking_id"],),
                )
                its = [found[0] for found in held]
                return self._choice(conn, unit, release.name, row["tracking_id"], its)
        if rows and not free:
            raise api.AlreadyComing(rows[0]["release_title"], rows[0]["tracking_id"])
        post = (release.indexer_id, release.guid)
        for wish in wishes.chosen(conn, self._clock()):
            chosen = wish.chosen
            if (
                chosen is not None
                and chosen.by_hand
                and (wish.unit.kind, wish.unit.title_id) == (unit.kind, unit.title_id)
                and not wish.slots.isdisjoint(asked)
                and post in chosen.posts
            ):
                return self._choice(conn, unit, release.name, wish.ref, wish.slots, waits=True)
        return None

    def _choice(
        self,
        conn: sqlite3.Connection,
        unit: Unit,
        release: str,
        ref: str,
        its: Collection[int],
        *,
        waits: bool = False,
    ) -> api.Choice:
        """The answer of a press that has the episodes *its*, or the film, on the way as *ref*."""
        if unit.kind == "movie":
            found = conn.execute(
                "SELECT file_id FROM engine_movies WHERE id = ?", (unit.title_id,)
            ).fetchone()
            there = found["file_id"] is not None
            return api.Choice(release, ref, waits, replaces_film=there)
        rows = conn.execute(
            # rationale: only "?" placeholders are interpolated; every value is bound
            "SELECT season_number, episode_number, file_id FROM engine_episodes"  # nosec B608
            f" WHERE id IN ({_marks(its)}) ORDER BY season_number, episode_number",
            (*its,),
        ).fetchall()
        takes = tuple(api.EpisodeRef(r["season_number"], r["episode_number"]) for r in rows)
        replaces = tuple(
            api.EpisodeRef(r["season_number"], r["episode_number"])
            for r in rows
            if r["file_id"] is not None
        )
        return api.Choice(release, ref, waits, takes, replaces)

    def grab(
        self,
        release: api.Release,
        *,
        replace_existing: bool = False,
        pressed: bool = False,
        picked: bool = False,
        waits: bool = False,
    ) -> str:
        _require_on(self._parts.mode)
        grabber = self._parts.grabber
        if grabber is None:
            raise EngineUnavailable("no download client is set up")
        verdict, ctx = self._parts.runner.verdict_for(release, replace_existing=replace_existing)
        conn, now = self._conn(), self._clock()
        try:
            ref = grabber.grab(
                verdict, ctx, origin="press", replace_existing=replace_existing, pressed=pressed,
                picked=picked,
            )  # fmt: skip
        except LacksRoom:
            if not waits:
                raise
            return wishes.keep(conn, ctx.unit, verdict.candidate, now, picked=picked)
        # Another copy that waits for room to take the place of the same file does so no more.
        wishes.tidy(conn, now)
        return ref

    # --- Downloads ----------------------------------------------------------------

    def indexer_answered(
        self, indexer_id: int, reason: str | None = None, retry_after: float | None = None
    ) -> None:
        self._parts.indexer_status.answered(indexer_id, reason, retry_after)

    def client_resumed(self) -> None:
        self._paused_kept = None
        if self._parts.watcher is not None:
            self._parts.watcher.wake()

    def client_read_at(self) -> datetime | None:
        watcher = self._parts.watcher
        read = None if watcher is None else watcher.last_read()
        return None if read is None else datetime.fromtimestamp(read[1], UTC)

    def carry_over(self) -> None:
        if self._parts.mode != "on":
            return
        actions.rekey_at_switch_on(
            self._conn(),
            now=self._clock(),
            client=self._client(),
            mapper=self._parts.mapper,
            secret_key=self._secret_key,
        )

    def cancel(self, ref: str) -> None:
        _require_on(self._parts.mode)
        if wishes.end(self._conn(), ref, self._clock(), "cancelled by request"):
            return
        actions.cancel(
            self._conn(),
            self._parts.mode,
            ref,
            now=self._clock(),
            client=None,
            mapper=self._parts.mapper,
        )
        self._wake()

    def retry(self, ref: str, *, fetch_next: bool = True) -> str | None:
        _require_on(self._parts.mode)
        conn, now = self._conn(), self._clock()
        if any(wish.ref == ref for wish in wishes.chosen(conn, now)):
            if fetch_next:
                raise GrabRefused("nothing of it is fetched yet: it waits for room")
            wishes.end(conn, ref, now, STOPPED)
            return None
        # The download client may be slow, so the old job is removed by the search that fetches
        # the next one, before it does. Were this process to stop first, or nothing to follow, the
        # watcher removes it.
        removals: list[actions.Removal] = []
        runner = self._parts.runner

        def next_release(unit: Unit, replacing: frozenset[int]) -> None:
            runner.retry_later(unit, replacing, first=removals[0] if removals else None)

        actions.retry(
            self._conn(),
            self._parts.mode,
            ref,
            now=self._clock(),
            client=self._client(),
            mapper=self._parts.mapper,
            next_release=next_release if fetch_next else None,
            later=removals.append,
            disk_missing=self._disk_missing,
        )
        if not fetch_next:
            self._wake()
        # The next one is fetched in the background: it has no ref yet.
        return None

    def _disk_missing(self, ref: str) -> str | None:
        watcher = self._parts.watcher
        return None if watcher is None else watcher.disk_missing(self._conn(), ref)

    def resume(self, ref: str) -> bool:
        _require_on(self._parts.mode)
        found = (
            self._conn()
            .execute(
                f"SELECT 1 FROM engine_grabs WHERE tracking_id = ? AND state IN ({_marks(_ACTIVE)})",
                (ref, *_ACTIVE),
            )
            .fetchone()
        )
        if found is None:
            raise UnknownDownload(f"no download {ref}")
        watcher, client, read = self._parts.watcher, self._client(), self._read()
        if watcher is None or client is None or read is None:
            raise EngineUnavailable("the download client has not answered lately")
        jobs, at = read
        job = next((j for j in jobs if j.tracking_id == ref), None)
        if job is not None and job.client_paused:
            raise EngineUnavailable("the whole download client is paused; resume it there")
        with self._resumed_lock:
            resumed = self._resumed.get(ref) == at
        if job is None or job.status is not JobStatus.PAUSED or resumed:
            return False
        with self._resumed_lock:
            self._resumed[ref] = at

        def resume() -> None:
            """Apart, as the client may be slow. It is listed as paused again where this fails."""
            try:
                # The job is read again: the saved client may since be another NZBGet, on which
                # the last read's job number is someone else's.
                job = next((j for j in client.queue() if j.tracking_id == ref), None)
                if job is not None:
                    client.resume(job)
                    watcher.wake()
                    return
                why = "it lists no such job"
            except DownloadClientError as exc:
                why = str(exc)
            logger.warning("the download client did not resume %s: %s", ref, why)
            with self._resumed_lock:
                if self._resumed.get(ref) == at:
                    del self._resumed[ref]

        threading.Thread(target=resume, name="engine-resume", daemon=True).start()
        return True

    # --- Files ------------------------------------------------------------------------

    def files_of(self, key: TitleKey, season: int | None = None) -> tuple[api.MediaFile, ...]:
        return reads.files_of(self._conn(), key, season)

    def forget_files(
        self, key: TitleKey, season: int | None = None, gone: Collection[str] | None = None
    ) -> tuple[api.MediaFile, ...]:
        forgotten = actions.forget_files(
            self._conn(),
            self._parts.mode,
            key,
            season,
            gone,
            now=self._clock(),
            client=None,
            mapper=self._parts.mapper,
        )
        self._wake()
        return forgotten

    def imported_at(self) -> Mapping[str, datetime]:
        return reads.imported_at(self._conn())

    def blocklist(self, key: TitleKey) -> tuple[api.BlockedRelease, ...]:
        return reads.blocklist(self._conn(), key)

    def unblock(self, key: TitleKey, ids: frozenset[int] | None = None) -> int:
        return actions.unblock(self._conn(), self._parts.mode, key, ids, now=self._clock())

    # --- Inside ---------------------------------------------------------------------

    def _conn(self) -> sqlite3.Connection:
        return self._parts.connect()

    def _wake(self) -> None:
        """Have the watcher remove at once, from the client and its disk, what was just cancelled:
        whoever asked does not wait for a client that may be slow or away."""
        if self._parts.watcher is not None:
            self._parts.watcher.wake()

    def _client(self) -> DownloadClient | None:
        return self._parts.client_for()

    def _folders(self) -> unwritten.ClientFolders | None:
        """Where the client writes, kept a while; None when it does not answer."""
        client = self._client()
        if client is None:
            return None
        now = self._clock().timestamp()
        kept = self._folders_kept
        if kept is not None and kept[1] is client and now < kept[0]:
            return kept[2]
        roots = [r["path"] for r in store.list_root_folders(self._conn())]
        found = unwritten.read_client(client, self._parts.mapper, roots)
        until = now + (NO_FOLDERS_KEPT_S if found is None else FOLDERS_KEPT_S)
        self._folders_kept = (until, client, found)
        return found

    def _read(self) -> tuple[list[DownloadJob], float] | None:
        """The watcher's last read of the client's queue, and when; None when there is none
        from the last ``FRESH_S``."""
        watcher = self._parts.watcher
        read = None if watcher is None else watcher.last_read()
        if read is None or self._clock().timestamp() - read[1] > FRESH_S:
            return None
        return read

    def _jobs(self) -> dict[str, DownloadJob]:
        """The client's jobs by tracking id, as the watcher last read them lately."""
        read = self._read()
        if read is None:
            return {}
        jobs, at = read
        with self._resumed_lock:
            self._resumed = {t: when for t, when in self._resumed.items() if when == at}
        return {j.tracking_id: j for j in jobs if j.tracking_id is not None}

    def _downloads(
        self,
        conn: sqlite3.Connection,
        grabs: Sequence[sqlite3.Row],
        jobs: Mapping[str, DownloadJob],
        speeds: Mapping[str, int],
    ) -> list[QueueItem]:
        if not grabs:
            return []
        episodes: dict[int, list[tuple[EpisodeRef, str]]] = defaultdict(list)
        for ids in reads.chunks([g["id"] for g in grabs]):
            for r in conn.execute(
                "SELECT i.grab_id, e.season_number, e.episode_number, e.title"
                " FROM engine_grab_items i JOIN engine_episodes e ON e.id = i.episode_id"
                f" WHERE i.grab_id IN ({_marks(ids)}) ORDER BY e.season_number, e.episode_number",
                ids,
            ):
                ref = EpisodeRef(r["season_number"], r["episode_number"])
                episodes[r["grab_id"]].append((ref, r["title"] or ""))
        titles = _titles(conn, {(g["kind"], g["title_id"]) for g in grabs})
        # Only what is held tells of its folder, and telling reads the disks.
        held_any = any(g["state"] == "held" for g in grabs)
        waiting = asking.titles(conn) if held_any and self._parts.mode == "on" else {}
        waits = {
            r[0] for r in conn.execute(f"SELECT g.id FROM engine_grabs g WHERE {IMPORT_WAITS_SQL}")
        }
        items = []
        for g in grabs:
            found = titles.get((g["kind"], g["title_id"]))
            if found is None:
                continue
            key, name = found
            size = g["size_bytes"] or 0
            job = jobs.get(g["tracking_id"])
            held = episodes[g["id"]]
            status = self._status(g, job)
            unit = (g["kind"], g["title_id"])
            away = disk_is_away(g["state"], g["last_error"])
            attention = ""
            if g["state"] == "held":
                attention = asking.held_reason(waiting, *unit, g["last_error"] or "")
            items.append(
                QueueItem(
                    ref=g["tracking_id"],
                    key=key,
                    title=name,
                    status=status,
                    finishing=status is QueueStatus.IMPORTING and bool(job and job.finishing),
                    waits=g["id"] in waits,
                    episodes=tuple(e for e, _ in held),
                    episode_titles=tuple(t for _, t in held),
                    release_name=g["release_title"],
                    quality=g["quality_name"] or "",
                    size_bytes=size,
                    remaining_bytes=_remaining(g, job),
                    bytes_per_second=speeds.get(g["tracking_id"], 0),
                    added_at=parse_iso_utc(g["created_at"]),
                    replaces_existing=g["origin"] == "upgrade",
                    asked=bool(g["asked"]),
                    attention=attention,
                    disk_away=away,
                    asks=waiting.get(unit) if away else None,
                )
            )
        return items

    def _status(self, grab: sqlite3.Row, job: DownloadJob | None) -> QueueStatus:
        shown = _SHOWN[grab["state"]]
        if job is None or shown not in (QueueStatus.QUEUED, QueueStatus.DOWNLOADING):
            return shown
        if job.finishing:
            return QueueStatus.IMPORTING
        with self._resumed_lock:
            resumed = grab["tracking_id"] in self._resumed
        if job.status is JobStatus.PAUSED and not resumed:
            return QueueStatus.PAUSED
        if job.status is JobStatus.DOWNLOADING:
            return QueueStatus.DOWNLOADING
        return shown

    def _searching(self, conn: sqlite3.Connection) -> list[QueueItem]:
        """One item per wanted movie or season with something missing and nothing on its way."""
        now = self._clock()
        dates: dict[Unit, datetime] = {}
        missing = _missing(conn, now, dates=dates, counted=True)
        if not missing:
            return []
        titles = _titles(conn, {(u.kind, u.title_id) for u in missing})
        progresses, in_vain = _progress(conn, list(missing), self._parts.runner.waited_for())
        # One looked for with room for it says how that search ended.
        said = _by_slot(conn, (w for w in wishes.said_yes(conn, now) if not w.after))
        records = planner.attempts(conn)
        asked_at = planner.asked_times(conn, missing)
        another = _turned_down(conn, [u for u in missing if progresses[u].retrying])
        waiting = asking.titles(conn) if self._parts.mode == "on" else {}
        items = []
        for unit, held in missing.items():
            found = titles.get((unit.kind, unit.title_id))
            if found is None:
                continue
            key, name = found
            held.sort()
            progress = progresses[unit]
            slots = [None] if unit.kind == "movie" else [e for e, _ in held]
            asked = [(unit.kind, unit.title_id, slot) for slot in slots]
            chosen = next(filter(None, map(said.get, asked)), None)
            no_space = progress.no_space or chosen is not None
            record = records.get(unit)
            gave_up_at = parse_iso_utc(record["gave_up_at"]) if record else None
            failed = record is not None and bool(record["failures"] or gave_up_at)
            asks = waiting.get((unit.kind, unit.title_id))
            items.append(
                QueueItem(
                    ref=_search_ref(key, unit),
                    key=key,
                    title=name,
                    status=QueueStatus.SEARCHING,
                    episodes=tuple(e for e, _ in held),
                    episode_titles=tuple(t for _, t in held),
                    searching_since=progress.searching_since,
                    searches=progress.searches,
                    last_searched_at=progress.last_searched_at,
                    attention=NO_ROOM
                    if no_space
                    else UNNAMED_PACKS
                    if progress.unnamed_packs
                    else "",
                    size_bytes=chosen.size
                    if chosen is not None
                    else wishes.size_found(conn, unit)
                    if no_space
                    else 0,
                    # That a person waits for another copy outlasts a restart in the grab.
                    looking=(progress.looking or unit in another) and asks is None,
                    asks=asks,
                    sought=unit in in_vain or failed,
                    outcome="another"
                    if unit in another
                    else progress.outcome or ("failed" if failed else ""),
                    next_search_at=planner.next_search_at(
                        now,
                        last_aired=dates.get(unit) if unit.kind == "tv" else None,
                        last_searched_at=progress.last_searched_at,
                        searches=progress.searches,
                        gave_up_at=gave_up_at,
                        not_before=parse_iso_utc(record["next_search_at"]) if record else None,
                        out_at=dates.get(unit) if unit.kind == "movie" else None,
                        unit=unit,
                        asked_at=asked_at(unit),
                        unanswered=progress.unanswered,
                        counted_from=progress.counted_from,
                    ),
                    gave_up=gave_up_at is not None,
                    all_left_out=progress.all_left_out,
                )
            )
        items.sort(key=lambda i: (i.title, i.key.tmdb_id, i.episodes[:1]))
        return items


def _by_slot(
    conn: sqlite3.Connection, found_for: Iterable[wishes.Wish]
) -> dict[tuple[str, int, EpisodeRef | None], wishes.Wish]:
    """By each film, and each episode of a show, the first of *found_for* that brings it."""
    found: dict[tuple[str, int, EpisodeRef | None], wishes.Wish] = {}
    for wish in found_for:
        slots: list[EpisodeRef | None] = [None]
        if wish.unit.kind == "tv":
            slots = [
                EpisodeRef(*r)
                for r in conn.execute(
                    "SELECT season_number, episode_number FROM engine_episodes"
                    f" WHERE id IN ({_marks(wish.slots)})",
                    tuple(wish.slots),
                )
            ]
        for slot in slots:
            found.setdefault((wish.unit.kind, wish.unit.title_id, slot), wish)
    return found


def _turned_down(conn: sqlite3.Connection, units: Sequence[Unit]) -> set[Unit]:
    """Those of *units* whose latest download a person turned down for another copy."""
    if not units:
        return set()
    wanted = set(units)
    found: set[Unit] = set()
    for chunk in reads.chunks(sorted({u.title_id for u in units})):
        # SQLite gives the other columns of the row that MAX picks.
        for r in conn.execute(
            "SELECT g.kind, g.title_id, e.season_number, MAX(g.id), g.state, g.last_error"
            " FROM engine_grabs g JOIN engine_grab_items i ON i.grab_id = g.id"
            " LEFT JOIN engine_episodes e ON e.id = i.episode_id"
            f" WHERE g.title_id IN ({_marks(chunk)})"
            " GROUP BY g.kind, g.title_id, e.season_number",
            chunk,
        ):
            unit = Unit(r["kind"], r["title_id"], r["season_number"])
            turned = r["state"] == "cancelled" and r["last_error"] == TRIED_ANOTHER
            if turned and unit in wanted:
                found.add(unit)
    return found


def _found_unnamed_packs(conn: sqlite3.Connection) -> bool:
    """Whether any search ended so, before each season is looked at for it."""
    row = conn.execute(
        "SELECT 1 FROM engine_search_jobs WHERE outcome = ? LIMIT 1",
        (search_state.UNNAMED_PACKS,),
    ).fetchone()
    return row is not None


def _search_stands(conn: sqlite3.Connection, unit: Unit, now: datetime) -> bool:
    """Whether a person's search of the unit waits or runs, or has just looked."""
    row = conn.execute(
        "SELECT 1 FROM engine_search_jobs WHERE kind = ? AND title_id = ?"
        " AND (season_number IS ? OR season_number IS NULL)"
        " AND reason = 'press' AND (finished_at IS NULL"
        f" OR (finished_at > ? AND outcome IN ({_marks(_LOOKED)})))",
        (
            unit.kind,
            unit.title_id,
            unit.season,
            (now - planner.BACKOFF_FIRST).isoformat(),
            *_LOOKED,
        ),
    ).fetchone()
    return row is not None


def _missing(
    conn: sqlite3.Connection,
    now: datetime,
    title: Unit | None = None,
    *,
    dates: dict[Unit, datetime] | None = None,
    counted: bool = False,
) -> dict[Unit, list[tuple[EpisodeRef, str]]]:
    """Each movie, or season of a show, with something missing, as ``planner.wanted_lists``
    lists it, with its missing episodes and their titles; of *title* alone when given. Only
    what has no file, or another show's, is read, so the cost follows what is missing, not the
    library. *dates* is given each season's newest air date and each film's release day, as the
    planner reads them. *counted* leaves out what a season does not count (``reads.COUNTED``)."""
    found: dict[Unit, list[tuple[EpisodeRef, str]]] = {}
    one = () if title is None else (title.title_id,)
    if title is None or title.kind == "movie":
        for r in conn.execute(
            "SELECT m.id, m.release_date"
            + _MOVIES_FROM
            + _MOVIES_WHERE
            + ("" if title is None else " AND m.id = ?")
            + f" AND (m.file_id IS NULL OR m.file_id IN ({FILMS_NOT_THERE_SQL}))"
            " AND NOT EXISTS (SELECT 1 FROM engine_grab_items i"
            " WHERE i.active = 1 AND i.movie_id = m.id)",
            one,
        ):
            found[Unit("movie", r["id"])] = []
            if dates is not None and (out := parse_iso_utc(r["release_date"])) is not None:
                dates[Unit("movie", r["id"])] = out
    if title is None or title.kind == "tv":
        for r in conn.execute(
            "SELECT e.series_id, e.season_number, e.episode_number, e.title, e.air_date_utc"
            + _EPISODES_FROM
            + _EPISODES_WHERE
            + ("" if title is None else " AND e.series_id = ?")
            + f" AND (e.file_id IS NULL OR e.file_id IN ({NOT_THERE_SQL}))"
            " AND NOT EXISTS (SELECT 1 FROM engine_grab_items i"
            " WHERE i.active = 1 AND i.episode_id = e.id)"
            + (f" AND {reads.COUNTED}" if counted else ""),
            (*one, reads.sql_time(now)) if counted else one,
        ):
            aired = planner.aired_at(r["air_date_utc"])
            if aired is None or aired > now:
                continue
            unit = Unit("tv", r["series_id"], r["season_number"])
            ref = EpisodeRef(r["season_number"], r["episode_number"])
            found.setdefault(unit, []).append((ref, r["title"] or ""))
            if dates is not None and (air := planner.may_air_at(r["air_date_utc"])) is not None:
                dates[unit] = max(air, dates.get(unit, air))
    return found


def _progress(
    conn: sqlite3.Connection, units: list[Unit], waited: Collection[int]
) -> tuple[dict[Unit, search_state.SearchProgress], set[Unit]]:
    """How each unit has been searched for, counted as ``search_state.search_progress`` counts
    it, in two statements for each run of units ``reads.chunks`` makes; and those of the units a
    search of which has really ended with nothing, whatever became of the later ones."""
    found: dict[Unit, search_state.SearchProgress] = {}
    in_vain: set[Unit] = set()
    for chunk in reads.chunks(units):
        progresses, vain = _progress_of(conn, chunk, waited)
        found.update(progresses)
        in_vain |= vain
    return found, in_vain


def _progress_of(
    conn: sqlite3.Connection, units: Sequence[Unit], waited: Collection[int]
) -> tuple[dict[Unit, search_state.SearchProgress], set[Unit]]:
    movies = sorted({u.title_id for u in units if u.kind == "movie"})
    shows = sorted({u.title_id for u in units if u.kind == "tv"})
    # The latest grab or failure reset of each movie and season, from when searches count.
    starts: dict[tuple[str, int], list[tuple[int | None, datetime]]] = defaultdict(list)
    for r in conn.execute(
        "SELECT kind, title_id, season, MAX(at) AS at FROM ("
        " SELECT 'movie' AS kind, i.movie_id AS title_id, NULL AS season, g.created_at AS at"
        " FROM engine_grabs g JOIN engine_grab_items i ON i.grab_id = g.id"
        f" WHERE i.movie_id IN ({_marks(movies)})"
        " UNION ALL SELECT 'tv', e.series_id, e.season_number, g.created_at"
        " FROM engine_grabs g JOIN engine_grab_items i ON i.grab_id = g.id"
        f" JOIN engine_episodes e ON e.id = i.episode_id WHERE e.series_id IN ({_marks(shows)})"
        " UNION ALL SELECT kind, title_id, CASE WHEN kind = 'movie' THEN NULL"
        " ELSE season_number END, reset_at FROM engine_wanted_attempts"
        f" WHERE (kind = 'tv' AND title_id IN ({_marks(shows)}))"
        f" OR (kind = 'movie' AND season_number = -1 AND title_id IN ({_marks(movies)}))"
        ") GROUP BY kind, title_id, season",
        (*movies, *shows, *shows, *movies),
    ):
        at = parse_iso_utc(r["at"])
        if at is not None:
            starts[(r["kind"], r["title_id"])].append((r["season"], at))
    title_ids = sorted({*movies, *shows})
    jobs: dict[tuple[str, int], list[sqlite3.Row]] = defaultdict(list)
    for r in conn.execute(
        "SELECT id, kind, title_id, season_number, reason, created_at, started_at, finished_at,"
        " outcome FROM engine_search_jobs"
        " WHERE NOT (started_at IS NULL AND finished_at IS NOT NULL)"
        f" AND title_id IN ({_marks(title_ids)})",
        title_ids,
    ):
        jobs[(r["kind"], r["title_id"])].append(r)
    found = {}
    in_vain = set()
    for unit in units:
        season = unit.season if unit.kind == "tv" else None
        start = max(
            (at for s, at in starts[(unit.kind, unit.title_id)] if season in (None, s)),
            default=None,
        )
        its = [j for j in jobs[(unit.kind, unit.title_id)] if j["season_number"] in (season, None)]
        found[unit] = search_state.progress_of_jobs(its, start, waited)
        if any(
            j["outcome"] in _CAME_TO_NOTHING
            and (made := parse_iso_utc(j["created_at"])) is not None
            and (start is None or made > start)
            for j in its
        ):
            in_vain.add(unit)
    return found, in_vain


def _close_waiting(
    conn: sqlite3.Connection, title: Unit, seasons: frozenset[int] | None, now: datetime
) -> None:
    """Close the title's searches still waiting, or those of *seasons*, as no longer wanted;
    a search for the whole show goes too once none of its seasons is wanted."""
    picked = sorted(seasons or ())
    whole = ""
    with own_transaction(conn):
        if seasons is not None:
            wanted = conn.execute(
                "SELECT 1 FROM engine_seasons WHERE series_id = ? AND monitored = 1 LIMIT 1",
                (title.title_id,),
            ).fetchone()
            whole = " OR season_number IS NULL" if wanted is None else ""
        conn.execute(
            "UPDATE engine_search_jobs SET finished_at = ?, outcome = ? WHERE kind = ?"
            " AND title_id = ? AND started_at IS NULL AND finished_at IS NULL"
            + ("" if seasons is None else f" AND (season_number IN ({_marks(picked)}){whole})"),
            (now.isoformat(), search_state.NOT_WANTED, title.kind, title.title_id, *picked),
        )


def _remaining(grab: sqlite3.Row, job: DownloadJob | None) -> int:
    """What is left to fetch: nothing once downloaded, and all of it before the client says. A
    download held with no job in the queue had finished, unless it is its files that are gone."""
    if grab["state"] in ("completed", "importing"):
        return 0
    if (
        grab["state"] == "held"
        and job is None
        and grab["last_error"] not in (MISSING, REMOVED_BEFORE_IMPORT)
    ):
        return 0
    return (grab["size_bytes"] or 0) if job is None else job.remaining_bytes


def _require_on(mode: str) -> None:
    if mode != "on":
        raise EngineUnavailable(f"the engine is {mode}, so it changes nothing yet")


def _marks(values: Iterable[object]) -> str:
    return ", ".join("?" for _ in values)


def _search_ref(key: TitleKey, unit: Unit) -> str:
    """The ref of what is searched for, as the gave-up event names it."""
    suffix = "" if unit.season is None else f"-s{unit.season}"
    return f"search-{key.kind}-{key.tmdb_id}{suffix}"


def _titles(
    conn: sqlite3.Connection, wanted: set[tuple[str, int]]
) -> dict[tuple[str, int], tuple[TitleKey, str]]:
    """The key and name of each (kind, title id)."""
    found: dict[tuple[str, int], tuple[TitleKey, str]] = {}
    for kind in ("movie", "tv"):
        for ids in reads.chunks([i for k, i in wanted if k == kind]):
            for r in conn.execute(
                f"SELECT id, tmdb_id, title FROM {_TITLES[kind]} WHERE id IN ({_marks(ids)})", ids
            ):
                found[(kind, r["id"])] = (TitleKey(kind, r["tmdb_id"]), r["title"])
    return found
