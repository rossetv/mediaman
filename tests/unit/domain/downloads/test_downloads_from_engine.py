"""The download queue, its actions, coming up and the mails, from the engine."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from mediaman.domain.downloads import coming_up, gone, space, strip
from mediaman.domain.downloads import queue as dl_queue
from mediaman.domain.downloads.notifications import check_download_notifications
from mediaman.domain.downloads.queue import ENGINE_DOWN, build_downloads_response
from mediaman.domain.downloads.queue.from_engine import TRY_ANOTHER
from mediaman.domain.downloads.request_updates import sought
from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    Asks,
    EngineUnavailable,
    EpisodeRef,
    Health,
    QueueStatus,
    Release,
    Title,
    TitleKey,
)
from mediaman.domain.engine.problems import Problem
from mediaman.domain.eviction.disks import LibraryDisk, disk_name
from mediaman.domain.media_actions import jobs
from mediaman.shared import arr_move
from tests.helpers.factories import (
    insert_download_notification,
    insert_media_item,
    insert_settings,
)
from tests.helpers.fake_engine import FakeEngine

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
# Searched for long enough that Abandon is offered.
LATER = NOW + timedelta(hours=11)
KEY = "x" * 64
FILM, SHOW, SOON, DONE = (
    TitleKey("movie", 501),
    TitleKey("tv", 502),
    TitleKey("movie", 503),
    TitleKey("movie", 504),
)


class _Boom:
    """An engine that must not be asked."""

    def __getattr__(self, name: str) -> object:
        raise AssertionError(f"the engine was asked for {name}")


@pytest.fixture(autouse=True)
def _fresh():
    dl_queue._reset_previous_queue()
    coming_up.forget()
    yield
    dl_queue._reset_previous_queue()
    coming_up.forget()


@pytest.fixture
def on(monkeypatch):
    """The engine on, with nothing published yet."""
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [None])
    monkeypatch.setattr(dl_queue, "now_utc", lambda: LATER)


@pytest.fixture
def fake(on, monkeypatch):
    engine = FakeEngine(now=NOW)
    monkeypatch.setattr(current, "_published", [engine])
    return engine


def _release(key: TitleKey, name: str, episodes: tuple[EpisodeRef, ...] = ()) -> Release:
    return Release(
        key=key,
        guid=name,
        indexer_id=1,
        indexer="Indexer A",
        name=name,
        quality="1080p",
        size_bytes=1000,
        age_days=1,
        episodes=episodes,
        season_pack=len(episodes) > 1,
    )


def _past(n: int) -> list[date | None]:
    return [NOW.date() - timedelta(days=30 + i) for i in range(n)]


def _fill(engine: FakeEngine, *, queued: bool = False) -> str:
    """A film downloading, or *queued*, a show two of whose seasons are searched for, a film not out yet and
    a film imported at NOW; the clock then at LATER. Returns the film's download's ref."""
    engine.know_movie(FILM.tmdb_id, "Ember Coast", year=2025)
    engine.know_show(SHOW.tmdb_id, "Salt Road", tvdb_id=9502, seasons={1: _past(2), 2: _past(1)})
    engine.know_movie(SOON.tmdb_id, "Far Lantern", year=2027, release_date=date(2027, 1, 15))
    engine.know_movie(DONE.tmdb_id, "Dry Harbour", year=2024)
    for key in (FILM, SHOW, SOON, DONE):
        engine.add_title(key)
    engine.offer(_release(FILM, "Ember.Coast.1080p"))
    engine.offer(_release(DONE, "Dry.Harbour.1080p"))
    engine.run_searches()
    refs = {q.key: q.ref for q in engine.queue() if q.status is not QueueStatus.SEARCHING}
    if not queued:
        engine.progress(refs[FILM], 600, bytes_per_second=50)
    engine.finish(refs[DONE])
    engine.advance(LATER - NOW)
    return refs[FILM]


def _every(data) -> list[dict]:
    return [*([data["hero"]] if data["hero"] else []), *data["queue"]]


def _card(data, key: TitleKey) -> dict:
    (card,) = [i for i in _every(data) if i.get("tmdb_id") == key.tmdb_id]
    return card


# --- The queue ----------------------------------------------------------------------------


def test_on_the_queue_lists_the_engines_downloads_searches_coming_and_recent(conn, fake):
    ref = _fill(fake)

    data = build_downloads_response(conn)

    film = data["hero"]
    assert film["id"] == f"engine:{ref}" and film["state"] == "downloading"
    assert film["progress"] == 40 and film["tmdb_id"] == FILM.tmdb_id
    show = _card(data, SHOW)
    assert show["state"] == "searching" and show["abandon_visible"] is True
    assert show["stuck_seasons"] == [
        {"number": 1, "missing_episodes": 2},
        {"number": 2, "missing_episodes": 1},
    ]
    (soon,) = data["upcoming"]
    assert soon["tmdb_id"] == SOON.tmdb_id and soon["state"] == "upcoming"
    assert SOON.tmdb_id not in [i.get("tmdb_id") for i in _every(data)]
    (done,) = data["recent"]
    assert done["tmdb_id"] == DONE.tmdb_id and done["readiness"] == "ready"
    assert (data["unreachable"], data["outage"], data["rate"]) == ([], "", 50)


def test_on_a_whole_download_client_pause_is_told_as_an_outage_but_not_as_unreachable(conn, fake):
    _fill(fake)
    fake.pause_client()

    data = build_downloads_response(conn)

    assert data["outage"] and data["unreachable"] == []


class _Down:
    """An engine whose every read fails."""

    def __getattr__(self, name: str) -> object:
        def fail(*_a: object, **_k: object) -> object:
            raise EngineUnavailable("nothing answered")

        return fail


def test_on_an_engine_that_cannot_be_read_gives_an_empty_queue_it_names(conn, on, monkeypatch):
    monkeypatch.setattr(current, "_published", [_Down()])

    data = build_downloads_response(conn)

    assert data["hero"] is None and data["outage"] == ENGINE_DOWN and data["unreachable"]


def test_on_an_item_gone_while_the_download_client_is_paused_is_gone(conn, fake):
    _fill(fake)
    fake.pause_client()

    assert jobs.find_item(build_downloads_response(conn), "engine:dl-999") is None


def test_on_while_starting_the_queue_is_empty_and_says_the_engine_is_starting(conn, on):
    data = build_downloads_response(conn)

    assert data["hero"] is None and data["queue"] == [] and data["upcoming"] == []
    assert data["outage"] == current.STARTING
    # Not empty, so nothing waited for is taken as done.
    assert data["unreachable"]


@pytest.mark.parametrize("mode", ["off"])
def test_with_downloads_switched_off_the_page_says_so_and_never_asks_the_engine(
    conn, monkeypatch, mode
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    monkeypatch.setattr(current, "_published", [_Boom()])

    data = build_downloads_response(conn)

    assert data["hero"] is None and data["queue"] == []
    assert data["outage"] == data["subtitle"] == current.DOWNLOADS_OFF
    with pytest.raises(jobs.JobError) as refused:
        jobs.find_item(data, "engine:dl-1")
    assert refused.value.message == current.DOWNLOADS_OFF


def test_on_the_strip_tells_the_engines_titles_by_name_and_id(conn, fake):
    _fill(fake)
    data = build_downloads_response(conn)

    # Just after the film was imported, while it is told as ready.
    items = {i.tmdb_id: i for i in strip.collect(data, (), NOW + timedelta(seconds=30))}

    assert items[SHOW.tmdb_id].state == "searching"
    assert items[SHOW.tmdb_id].title == "Salt Road"
    assert items[FILM.tmdb_id].key == f"engine::{FILM.tmdb_id}"
    assert items[DONE.tmdb_id].state == "ready"


def _notice(conn, kind, *, title="Ember Coast"):
    conn.execute(
        "INSERT INTO eviction_notices (disk_key, kind, detail, need_bytes, for_title, for_key,"
        " updated_at, reclaimable_bytes)"
        " VALUES ('/mnt/films', ?, 'for:x', 5368709120, ?, ?, '2026-01-01', 0)",
        (kind, title, f"movie:{FILM.tmdb_id}"),
    )
    conn.commit()


def _film_on_the_page_and_row(conn):
    data = build_downloads_response(conn)
    card = _card(data, FILM)
    (item,) = [i for i in strip.collect(data, (), LATER) if i.tmdb_id == FILM.tmdb_id]
    return card, item


@pytest.mark.parametrize(
    ("kind", "need", "state", "hint"),
    [
        (
            "waiting",
            5 << 30,
            "needs_attention",
            "Needs 5 GB on /mnt/films. Nothing there is reclaimable. Free space there, or try"
            " another copy.",
        ),
        (
            "limit",
            5 << 30,
            "almost_ready",
            "Needs 5 GB on /mnt/films. Today’s limit there is reached.",
        ),
        (
            # More than a whole day's limit: no day makes that much room by itself.
            "limit",
            900 << 30,
            "needs_attention",
            "Needs 900 GB on /mnt/films. Today’s limit there is reached. Allow more today, or try"
            " another copy.",
        ),
    ],
)
def test_a_held_download_waits_for_space_only_where_the_evictors_notice_has_room_coming(
    conn, fake, kind, need, state, hint
):
    ref = _fill(fake)
    fake.hold(ref, NO_ROOM)
    _notice(conn, kind)
    conn.execute("UPDATE eviction_notices SET need_bytes = ?", (need,))
    conn.commit()

    card, item = _film_on_the_page_and_row(conn)

    assert (card["state"], card["attention_hint"]) == (state, hint)
    assert (item.line == "Waiting for space") is (state == "almost_ready")


def test_a_title_over_the_daily_limit_in_the_way_is_given_as_the_reason_no_room_comes(conn, fake):
    fake.hold(_fill(fake), NO_ROOM)
    _notice(conn, "limit")
    conn.execute("UPDATE eviction_notices SET next_bytes = ?", (900 << 30,))
    conn.commit()

    card, _ = _film_on_the_page_and_row(conn)

    assert (card["state"], card["attention_hint"]) == (
        "needs_attention",
        "Needs 5 GB on /mnt/films. What would go there is 900 GB, more than the daily"
        " eviction limit. Allow more today, or try another copy.",
    )


def test_a_disk_eviction_stopped_on_is_not_mistaken_for_another_of_its_folders_name(
    conn, fake, monkeypatch
):
    folders = ("/library/movies", "/mnt/other/movies")
    disks = [LibraryDisk(f, ("1",), (f,), 100, 1, True) for f in folders]
    monkeypatch.setattr(space, "library_disks", lambda conn: disks)
    insert_settings(conn, eviction_mode="on")
    conn.execute(
        "INSERT INTO eviction_notices (disk_key, kind) VALUES ('/library/movies', 'stopped')"
    )
    conn.commit()
    ref = _fill(fake)
    fake.hold(ref, NO_ROOM)

    assert _card(build_downloads_response(conn), FILM)["state"] == "needs_attention"


@pytest.mark.parametrize("kind", ["making_room", "limit"])
def test_a_film_being_downloaded_says_so_whatever_room_is_made(conn, fake, kind):
    _fill(fake)
    _notice(conn, kind)

    card, item = _film_on_the_page_and_row(conn)

    assert (card["state"], card.get("space"), item.space) == ("downloading", None, "")


def test_a_download_the_evictor_is_making_room_for_says_so(conn, fake):
    _fill(fake, queued=True)
    _notice(conn, "making_room")

    card, item = _film_on_the_page_and_row(conn)

    assert (card["state"], card["space"]) == ("almost_ready", "making_room")
    assert card["attention_hint"] == "Evicting older titles from /mnt/films, 5 GB"
    assert (item.space, item.line) == ("making_room", "Making room")


def _eviction(conn, tmp_path, mode: str, folder: str = "movies") -> None:
    """Eviction in *mode*, with the one library folder *folder* on a disk mediaman can read."""
    library = tmp_path / folder
    library.mkdir()
    insert_settings(
        conn,
        eviction_mode=mode,
        plex_libraries=json.dumps(["1"]),
        disk_thresholds=json.dumps({"1": {"path": str(library)}}),
    )


NO_ROOM = "no_room: 5 bytes needed, 1 free"


@pytest.mark.parametrize(
    ("mode", "folder", "reason", "state", "space"),
    [
        ("on", "movies", NO_ROOM, "almost_ready", "waiting"),
        ("off", "movies", NO_ROOM, "needs_attention", None),
        # Eviction is on, and the film lands on no disk it makes room on.
        ("on", "elsewhere", NO_ROOM, "needs_attention", None),
        ("on", "movies", "broken", "needs_attention", None),
        # Sonarr or Radarr is set up and its library was never brought in: nothing is evicted.
        ("on, not moved in", "movies", NO_ROOM, "needs_attention", None),
    ],
)
def test_a_held_download_waits_for_space_only_where_eviction_makes_room_for_it(
    conn, fake, tmp_path, mode, folder, reason, state, space, monkeypatch
):
    ref = _fill(fake)
    fake.hold(ref, reason)
    if mode == "on, not moved in":
        mode = "on"
        monkeypatch.setattr(arr_move, "_applying", 1)
    _eviction(conn, tmp_path, mode, folder)

    card = _card(build_downloads_response(conn), FILM)

    assert (card["state"], card.get("space")) == (state, space)
    if reason == NO_ROOM and not space:
        assert card["attention"] == "There’s no room on the disk for it"
        assert card["stopped"] == "It’s added by itself once there is room"


@pytest.mark.parametrize("mode", ["on", "off"])
def test_one_held_for_room_can_be_swapped_for_another_copy(conn, fake, tmp_path, mode):
    ref = _fill(fake)
    fake.offer(_release(FILM, "Ember.Coast.Smaller.720p"))
    fake.hold(ref, NO_ROOM)
    _eviction(conn, tmp_path, mode)

    done = jobs.retry(conn, _job(conn, FILM), user="admin", role="admin", via="mcp", secret_key=KEY)

    assert done == {"action": "retried"}
    assert [q.release_name for q in fake.queue() if q.key == FILM] == ["Ember.Coast.Smaller.720p"]


def _job(conn, key: TitleKey) -> str:
    """The job_ref MCP's queue gives the admin for the title."""
    rows = jobs.queue(conn, KEY, user="admin", role="admin")["items"]
    (row,) = [r for r in rows if r.get("no_room")]
    assert jobs.find_item(build_downloads_response(conn), jobs._open(row["job_ref"]))
    return row["job_ref"]


@pytest.mark.parametrize("mode", ["on", "off"])
def test_a_film_held_for_room_can_be_stopped(conn, fake, tmp_path, mode):
    ref = _fill(fake)
    fake.hold(ref, NO_ROOM)
    _eviction(conn, tmp_path, mode)

    jobs.cancel(conn, KEY, _job(conn, FILM), user="admin", role="admin", via="mcp")

    assert not [q for q in fake.queue() if q.key == FILM]


def test_stopping_a_held_episode_stops_that_episode_alone(conn, fake):
    fake.know_show(SHOW.tmdb_id, "Salt Road", tvdb_id=9502, seasons={1: _past(2)})
    fake.add_title(SHOW)
    fake.offer(_release(SHOW, "Salt.Road.S01E01.1080p", (EpisodeRef(1, 1),)))
    fake.run_searches()
    (grab,) = [q for q in fake.queue() if q.status is not QueueStatus.SEARCHING]
    fake.hold(grab.ref, NO_ROOM)

    cancel(conn, f"engine:{grab.ref}")

    assert [e for q in fake.queue() for e in q.episodes] == [EpisodeRef(1, 2)]


# --- Whose a notice is --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "key", "space"),
    [
        # A show of the film's name, and another film of it, are not the film.
        ("Ember Coast", "tv:501", None),
        ("Ember Coast", "movie:999", None),
        ("Another Name", "movie:501", "making_room"),
    ],
)
def test_a_notice_marks_the_title_it_is_for_by_kind_and_id(conn, fake, title, key, space):
    _fill(fake, queued=True)
    _notice(conn, "making_room", title=title)
    conn.execute("UPDATE eviction_notices SET for_key = ?", (key,))
    conn.commit()

    assert _card(build_downloads_response(conn), FILM).get("space") == space


def test_a_download_the_notice_lists_as_waiting_is_matched_by_its_key_too(conn, fake):
    _fill(fake, queued=True)
    listed = {"title": "Ember Coast", "key": "movie:999", "kind": "limit", "need": 1}
    _notice(conn, "waiting", title="")
    conn.execute("UPDATE eviction_notices SET held = ?", (json.dumps([listed]),))
    conn.commit()

    assert "space" not in _card(build_downloads_response(conn), FILM)


# --- Abandon, try again, resume -----------------------------------------------------------


def cancel(conn, item_id: str) -> dict[str, object]:
    ref = jobs._mint({"id": item_id})
    return jobs.cancel(conn, KEY, ref, user="admin", role="admin", via="web")


def test_on_abandon_stops_wanting_every_stuck_season(conn, fake):
    _fill(fake)
    done = cancel(conn, f"engine:search-tv-{SHOW.tmdb_id}")

    assert done == {"kind": "series", "succeeded": [1, 2], "failed": []}
    seasons = {s.number: s.wanted for s in fake.states([SHOW])[SHOW].seasons}
    assert seasons == {1: False, 2: False}


def test_on_try_again_has_the_engine_fetch_another_copy_of_one_that_needs_a_person(conn, fake):
    ref = _fill(fake)
    fake.offer(_release(FILM, "Ember.Coast.Other.1080p"))
    fake.hold(ref, "the download is broken")
    card = _card(build_downloads_response(conn), FILM)
    assert card["state"] == "needs_attention" and card["stopped"] == TRY_ANOTHER
    assert card["attention_hint"] == ""

    assert jobs.retry_item(card) == ref

    (again,) = [q for q in fake.queue() if q.key == FILM]
    assert again.ref != ref and again.release_name == "Ember.Coast.Other.1080p"


def test_on_resume_goes_on_with_a_download_paused_by_itself(conn, fake):
    ref = _fill(fake)
    fake.pause(ref)
    card = _card(build_downloads_response(conn), FILM)

    jobs.resume_item(card)

    assert [q.status for q in fake.queue() if q.ref == ref] == [QueueStatus.DOWNLOADING]


def test_on_while_starting_an_action_answers_that_the_engine_is_starting(conn, on):
    payload = build_downloads_response(conn)

    with pytest.raises(jobs.JobError) as refused:
        jobs.find_item(payload, "engine:dl-1")

    assert refused.value.code == "unavailable"
    assert refused.value.message == current.STARTING


# --- Coming up ----------------------------------------------------------------------------


def test_on_coming_up_reads_the_engines_calendar(conn, fake):
    fake.know_movie(SOON.tmdb_id, "Far Lantern", year=2027, release_date=date(2026, 12, 20))
    fake.know_show(SHOW.tmdb_id, "Salt Road", tvdb_id=9502, seasons={1: [date(2026, 12, 9)]})
    fake.add_title(SOON)
    fake.add_title(SHOW)

    found = coming_up.soon(today=NOW.date())

    assert [(c.kind, c.tmdb_id, c.date, c.season, c.episode) for c in found] == [
        ("tv", SHOW.tmdb_id, "2026-12-09", 1, 1),
        ("movie", SOON.tmdb_id, "2026-12-20", None, None),
    ]


def test_on_a_calendar_that_cannot_be_read_is_asked_again_soon(conn, on, monkeypatch):
    monkeypatch.setattr(current, "_published", [_Down()])
    clock = [0.0]

    assert coming_up.soon(today=NOW.date(), clock=lambda: clock[0]) == []
    fake = FakeEngine(now=NOW)
    fake.know_movie(SOON.tmdb_id, "Far Lantern", year=2027, release_date=date(2026, 12, 20))
    fake.add_title(SOON)
    current.publish(fake)
    clock[0] = coming_up.RETRY_S + 1

    assert coming_up.soon(today=NOW.date(), clock=lambda: clock[0])


def test_on_while_starting_coming_up_is_empty_and_asked_again_soon(conn, on):
    clock = [0.0]

    assert coming_up.soon(today=NOW.date(), clock=lambda: clock[0]) == []
    fake = FakeEngine(now=NOW)
    fake.know_movie(SOON.tmdb_id, "Far Lantern", year=2027, release_date=date(2026, 12, 20))
    fake.add_title(SOON)
    current.publish(fake)
    clock[0] = coming_up.RETRY_S + 1

    assert [c.tmdb_id for c in coming_up.soon(today=NOW.date(), clock=lambda: clock[0])] == [
        SOON.tmdb_id
    ]


# --- The ready mail -----------------------------------------------------------------------


@pytest.fixture
def mailed(conn, monkeypatch):
    insert_settings(
        conn,
        mailgun_domain="mail.example.com",
        mailgun_api_key="dummy-key",
        mailgun_from_address="noreply@mail.example.com",
    )
    sent: list[str] = []
    mailgun = MagicMock()
    mailgun.send.side_effect = lambda to, subject, html, **_: sent.append(to)
    monkeypatch.setattr("mediaman.domain.mail.mailgun.MailgunClient", lambda *a, **k: mailgun)
    return sent


def _show_row(conn, season: int | None) -> int:
    return insert_download_notification(
        conn,
        title="Salt Road",
        media_type="tv",
        tvdb_id=9502,
        service="sonarr",
        season_number=season,
    )


def _notified(conn, row_id: int) -> int:
    return conn.execute(
        "SELECT notified FROM download_notifications WHERE id = ?", (row_id,)
    ).fetchone()[0]


def _one_season_held(engine: FakeEngine) -> None:
    """Salt Road's first season imported whole; its second still searched for."""
    engine.know_show(SHOW.tmdb_id, "Salt Road", tvdb_id=9502, seasons={1: _past(2), 2: _past(1)})
    engine.add_title(SHOW)
    engine.offer(_release(SHOW, "Salt.Road.S01", (EpisodeRef(1, 1), EpisodeRef(1, 2))))
    engine.run_searches()
    (download,) = [q for q in engine.queue() if q.status is not QueueStatus.SEARCHING]
    engine.finish(download.ref)


def test_on_the_ready_mail_goes_for_a_season_the_engine_holds_whole(conn, fake, mailed):
    _one_season_held(fake)
    season_one, season_two, whole = _show_row(conn, 1), _show_row(conn, 2), _show_row(conn, None)

    check_download_notifications(conn, KEY)

    assert mailed == ["user@example.com"]
    assert (_notified(conn, season_one), _notified(conn, season_two), _notified(conn, whole)) == (
        1,
        0,
        0,
    )


def test_on_while_starting_no_ready_mail_is_claimed(conn, on, mailed):
    row_id = _show_row(conn, None)

    check_download_notifications(conn, KEY)

    claimed = conn.execute(
        "SELECT notified, claimed_at FROM download_notifications WHERE id = ?", (row_id,)
    ).fetchone()
    assert tuple(claimed) == (0, None) and mailed == []


# --- The still-looking mail and the arr jobs ----------------------------------------------


def test_what_is_sought_holds_only_the_seasons_the_engine_searches_for(fake):
    fake.know_show(SHOW.tmdb_id, "Salt Road", tvdb_id=9502, seasons={1: _past(2), 2: _past(1)})
    fake.add_title(SHOW)
    # The first season downloads; the second is still searched for.
    fake.offer(_release(SHOW, "Salt.Road.S01", (EpisodeRef(1, 1), EpisodeRef(1, 2))))
    fake.run_searches()
    fake.know_movie(FILM.tmdb_id, "Ember Coast", year=2025)
    fake.add_title(FILM)

    found = {s.key: s for s in sought(fake, NOW.date())}

    show, film = found[SHOW], found[FILM]
    assert (show.tvdb_id, show.season, show.coming) == (9502, 2, {1})
    assert (film.season, film.since) == (None, NOW.timestamp())


def test_a_film_not_out_yet_gets_no_still_looking_card(fake):
    fake.know_movie(SOON.tmdb_id, "Far Lantern", year=2027, release_date=date(2027, 1, 15))
    fake.add_title(SOON)
    fake.advance(timedelta(hours=2))

    assert sought(fake, NOW.date()) == []


@pytest.mark.parametrize(
    ("year", "release_date"),
    [(2027, None), (NOW.year, None), (2028, date(2028, 6, 1))],
    ids=["undated", "undated-this-year", "over-a-year-out"],
)
def test_a_film_with_no_release_date_or_one_far_off_gets_no_still_looking_card(
    fake, year, release_date
):
    fake.know_movie(SOON.tmdb_id, "Far Lantern", year=year, release_date=release_date)
    fake.add_title(SOON)
    fake.advance(timedelta(hours=2))

    assert sought(fake, NOW.date()) == []


def test_a_film_out_today_is_still_looked_for_not_coming_up(conn, fake):
    fake.know_movie(SOON.tmdb_id, "Far Lantern", year=NOW.year, release_date=NOW.date())
    fake.add_title(SOON)
    fake.advance(timedelta(hours=2))

    assert [s.key for s in sought(fake, NOW.date())] == [SOON]
    data = build_downloads_response(conn)
    assert _card(data, SOON)["state"] == "searching"
    assert data["upcoming"] == []


# --- Films of one title -------------------------------------------------------------------


@pytest.mark.parametrize("other", ["downloading too", "in the library", None])
def test_a_film_is_named_by_its_year_only_where_another_has_its_title(conn, fake, other):
    _fill(fake)
    if other == "downloading too":
        fake.know_movie(505, "Ember Coast", year=1999)
        fake.add_title(TitleKey("movie", 505))
        fake.offer(_release(TitleKey("movie", 505), "Ember.Coast.1999.1080p"))
        fake.run_searches()
    elif other:
        insert_media_item(conn, id="old", title="ember coast", media_type="movie")
        conn.execute("UPDATE media_items SET tmdb_id = 505 WHERE id = 'old'")
        conn.commit()

    rows = jobs.queue(conn, KEY, user="admin", role="admin")["items"]

    names = sorted(r["title"] for r in rows if r["title"].startswith("Ember Coast"))
    assert (
        names
        == {
            "downloading too": ["Ember Coast (1999)", "Ember Coast (2025)"],
            "in the library": ["Ember Coast (2025)"],
            None: ["Ember Coast"],
        }[other]
    )


@pytest.mark.parametrize(
    "code",
    [
        "no_nzbget",
        "nzbget_off",
        "nzbget_login",
        "nzbget_address",
        "nzbget_password_unreadable",
        "nzbget_no_history",
    ],
)
def test_on_whatever_stops_the_download_client_is_told_as_an_outage(conn, fake, monkeypatch, code):
    problem = Problem(code, "stop", "get", "nzbget", "In words of its own.")
    health = Health((problem.text, "An indexer is down."), found=(problem,))
    monkeypatch.setattr(fake, "health", lambda: health)

    assert build_downloads_response(conn)["outage"] == "In words of its own."


@pytest.mark.parametrize("code", ["category_missing", "library_away"])
@pytest.mark.parametrize(("level", "out"), [("stop", True), ("warn", False)])
def test_on_a_folder_that_keeps_everything_from_arriving_is_told_as_an_outage(
    conn, fake, monkeypatch, level, out, code
):
    problem = Problem(code, level, "file", "folder", "No category.")
    monkeypatch.setattr(fake, "health", lambda: Health((problem.text,), (problem,)))

    assert build_downloads_response(conn)["outage"] == (problem.text if out else "")


def test_on_a_folder_that_takes_no_writing_is_named_apart_from_one_that_is_away(
    conn, fake, monkeypatch
):
    page = "settings/libraries/library-7"
    problem = Problem("library_away", "stop", "file", "folder", "Shut.", asks=Asks("films", page))
    monkeypatch.setattr(fake, "health", lambda: Health((problem.text,), (problem,)))

    assert build_downloads_response(conn)["stops"] == ["library_unwritable"]


def test_a_show_that_arrived_and_lacks_only_a_special_is_ready_not_partly(conn, fake, monkeypatch):
    fake.know_show(SHOW.tmdb_id, "Salt Road", tvdb_id=9502, seasons={0: _past(2), 1: _past(1)})
    fake.add_title(SHOW, frozenset({0, 1}))
    for season in (0, 1):
        release = _release(SHOW, f"Salt.Road.S{season:02d}E01.1080p", (EpisodeRef(season, 1),))
        fake.offer(release)
        fake.finish(fake.grab(release))
    # What arrived is told apart only where the queue says nothing of it.
    monkeypatch.setattr(fake, "queue", lambda: ())

    (done,) = build_downloads_response(conn)["recent"]

    assert done["readiness"] == "ready"


def test_a_title_with_files_on_two_disks_may_have_room_made_on_either(conn, monkeypatch):
    disks = [
        LibraryDisk("/disks/media", ("1",), ("/disks/media",), 100, 1, True, pooled=True),
        LibraryDisk("/disks/garage", ("1",), ("/disks/garage",), 100, 50, True),
    ]
    title = Title(
        TitleKey("movie", 1), "Glass Harbour", 2020, None, False, "/disks/media/Glass Harbour",
        elsewhere=("/disks/garage/Glass Harbour",),
    )  # fmt: skip
    engine = SimpleNamespace(title_for=lambda kind, **_: title, landing_by_disk=dict)
    monkeypatch.setattr(space, "library_still_in_arr", lambda: False)
    monkeypatch.setattr(
        space, "read_eviction_config", lambda _: SimpleNamespace(mode="on", keep_free_gb=0)
    )
    monkeypatch.setattr(space, "library_disks", lambda _: disks)
    told = space.Space(conn, engine)

    assert told.may_remove(title.key)
    assert told.room(title.key, "ref", size=10**12)["disk"] == disk_name("/disks/garage", disks)


@pytest.mark.parametrize("there", [True, False])
def test_a_folder_on_any_disk_counts_as_the_titles_folder_being_there(tmp_path, there):
    folder = tmp_path / "Glass Harbour"
    if there:
        folder.mkdir()
    title = Title(
        TitleKey("movie", 1), "Glass Harbour", 2020, None, False, str(tmp_path / "gone"),
        elsewhere=(str(folder),),
    )  # fmt: skip
    engine = SimpleNamespace(title_for=lambda kind, **_: title)

    assert gone._folder_there(engine, title.key) is there
