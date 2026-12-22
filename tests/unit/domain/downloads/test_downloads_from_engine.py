"""The download queue, its actions, coming up and the mails, from the engine."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock

import pytest

from mediaman.domain.downloads import coming_up, strip
from mediaman.domain.downloads import queue as dl_queue
from mediaman.domain.downloads.notifications import check_download_notifications
from mediaman.domain.downloads.queue import ENGINE_DOWN, build_downloads_response
from mediaman.domain.downloads.queue.from_engine import TRY_ANOTHER
from mediaman.domain.downloads.request_updates import engine_cards
from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    EngineUnavailable,
    EpisodeRef,
    QueueStatus,
    Release,
    TitleKey,
)
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.media_actions import jobs
from tests.helpers.factories import insert_download_notification, insert_settings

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


def _fill(engine: FakeEngine) -> str:
    """A film downloading, a show two of whose seasons are searched for, a film not out yet and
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

    data = build_downloads_response(conn, KEY)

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

    data = build_downloads_response(conn, KEY)

    assert data["outage"] and data["unreachable"] == []


class _Down:
    """An engine whose every read fails."""

    def __getattr__(self, name: str) -> object:
        def fail(*_a: object, **_k: object) -> object:
            raise EngineUnavailable("nothing answered")

        return fail


def test_on_an_engine_that_cannot_be_read_gives_an_empty_queue_it_names(conn, on, monkeypatch):
    monkeypatch.setattr(current, "_published", [_Down()])

    data = build_downloads_response(conn, KEY)

    assert data["hero"] is None and data["outage"] == ENGINE_DOWN and data["unreachable"]


def test_on_an_item_gone_while_the_download_client_is_paused_is_gone(conn, fake):
    _fill(fake)
    fake.pause_client()

    assert jobs.find_item(build_downloads_response(conn, KEY), "engine:dl-999") is None


def test_on_while_starting_the_queue_is_empty_and_says_the_engine_is_starting(conn, on):
    data = build_downloads_response(conn, KEY)

    assert data["hero"] is None and data["queue"] == [] and data["upcoming"] == []
    assert data["outage"] == current.STARTING
    # Not empty, so nothing waited for is taken as done.
    assert data["unreachable"]


@pytest.mark.parametrize("mode", ["off", "shadow"])
def test_with_downloads_switched_off_the_page_says_so_and_never_asks_the_engine(
    conn, monkeypatch, mode
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    monkeypatch.setattr(current, "_published", [_Boom()])

    data = build_downloads_response(conn, KEY)

    assert data["hero"] is None and data["queue"] == []
    assert data["outage"] == data["subtitle"] == current.DOWNLOADS_OFF
    with pytest.raises(jobs.JobError) as refused:
        jobs.find_item(data, "engine:dl-1")
    assert refused.value.message == current.DOWNLOADS_OFF


def test_on_the_strip_tells_the_engines_titles_by_name_and_id(conn, fake):
    _fill(fake)
    data = build_downloads_response(conn, KEY)

    # Just after the film was imported, while it is told as ready.
    items = {i.tmdb_id: i for i in strip.collect(data, (), NOW + timedelta(seconds=30))}

    assert items[SHOW.tmdb_id].state == "searching"
    assert items[SHOW.tmdb_id].title == "Salt Road"
    assert items[FILM.tmdb_id].key == f"engine::{FILM.tmdb_id}"
    assert items[DONE.tmdb_id].state == "ready"


def _notice(conn, kind, *, title="Ember Coast"):
    conn.execute(
        "INSERT INTO eviction_notices (disk_key, kind, detail, need_bytes, for_title, updated_at,"
        " reclaimable_bytes) VALUES ('/mnt/films', ?, 'for:x', 5368709120, ?, '2026-01-01', 0)",
        (kind, title),
    )
    conn.commit()


def _film_on_the_page_and_row(conn):
    data = build_downloads_response(conn, KEY)
    card = _card(data, FILM)
    (item,) = [i for i in strip.collect(data, (), LATER) if i.tmdb_id == FILM.tmdb_id]
    return card, item


def test_a_download_the_evictor_has_no_room_for_waits_for_space(conn, fake):
    _fill(fake)
    _notice(conn, "waiting")

    card, item = _film_on_the_page_and_row(conn)

    assert (card["state"], card["space"]) == ("almost_ready", "waiting")
    assert card["attention_hint"] == "Needs 5 GB on /mnt/films. Nothing there is reclaimable."
    assert (item.space, item.line) == ("waiting", "Waiting for space")


def test_a_download_the_evictor_is_making_room_for_says_so(conn, fake):
    _fill(fake)
    _notice(conn, "making_room")

    card, item = _film_on_the_page_and_row(conn)

    assert (card["state"], card["space"]) == ("almost_ready", "making_room")
    assert card["attention_hint"] == "Evicting older titles from /mnt/films, 5 GB"
    assert (item.space, item.line) == ("making_room", "Making room")


@pytest.mark.parametrize(
    ("reason", "space"), [("no_room: 5 bytes needed, 1 free", "waiting"), ("broken", None)]
)
def test_only_a_download_held_for_want_of_room_is_told_as_waiting_for_space(
    conn, fake, reason, space
):
    ref = _fill(fake)
    fake.hold(ref, reason)

    card = _card(build_downloads_response(conn, KEY), FILM)

    assert card.get("space") == space
    assert card["state"] == ("almost_ready" if space else "needs_attention")


# --- Abandon, try again, resume -----------------------------------------------------------


def test_on_abandon_stops_wanting_only_the_chosen_stuck_season(conn, fake):
    _fill(fake)
    item = jobs.find_item(build_downloads_response(conn, KEY), f"engine:search-tv-{SHOW.tmdb_id}")

    done = jobs.cancel_item(conn, item, user="admin", via="web", seasons=[1])

    assert done == {"kind": "series", "succeeded": [1], "failed": []}
    seasons = {s.number: s.wanted for s in fake.states([SHOW])[SHOW].seasons}
    assert seasons == {1: False, 2: True}


def test_on_abandon_refuses_a_season_that_is_not_stuck(conn, fake):
    _one_season_held(fake)
    fake.advance(LATER - NOW)
    item = jobs.find_item(build_downloads_response(conn, KEY), f"engine:search-tv-{SHOW.tmdb_id}")

    with pytest.raises(jobs.JobError) as refused:
        jobs.cancel_item(conn, item, user="admin", via="web", seasons=[1])

    assert refused.value.code == "invalid"
    assert all(s.wanted for s in fake.states([SHOW])[SHOW].seasons)


def test_on_try_again_has_the_engine_fetch_another_copy_of_one_that_needs_a_person(conn, fake):
    ref = _fill(fake)
    fake.offer(_release(FILM, "Ember.Coast.Other.1080p"))
    fake.hold(ref, "the download is broken")
    card = _card(build_downloads_response(conn, KEY), FILM)
    assert card["state"] == "needs_attention" and card["stopped"] == TRY_ANOTHER
    assert card["attention_hint"] == ""

    assert jobs.retry_item(card) == ref

    (again,) = [q for q in fake.queue() if q.key == FILM]
    assert again.ref != ref and again.release_name == "Ember.Coast.Other.1080p"


def test_on_resume_goes_on_with_a_download_paused_by_itself(conn, fake):
    ref = _fill(fake)
    fake.pause(ref)
    card = _card(build_downloads_response(conn, KEY), FILM)

    jobs.resume_item(card)

    assert [q.status for q in fake.queue() if q.ref == ref] == [QueueStatus.DOWNLOADING]


def test_on_while_starting_an_action_answers_that_the_engine_is_starting(conn, on):
    payload = build_downloads_response(conn, KEY)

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

    found = coming_up.soon(conn, KEY, today=NOW.date())

    assert [(c.kind, c.tmdb_id, c.date, c.season, c.episode) for c in found] == [
        ("tv", SHOW.tmdb_id, "2026-12-09", 1, 1),
        ("movie", SOON.tmdb_id, "2026-12-20", None, None),
    ]


def test_on_a_calendar_that_cannot_be_read_is_asked_again_soon(conn, on, monkeypatch):
    monkeypatch.setattr(current, "_published", [_Down()])
    clock = [0.0]

    assert coming_up.soon(conn, KEY, today=NOW.date(), clock=lambda: clock[0]) == []
    fake = FakeEngine(now=NOW)
    fake.know_movie(SOON.tmdb_id, "Far Lantern", year=2027, release_date=date(2026, 12, 20))
    fake.add_title(SOON)
    current.publish(fake)
    clock[0] = coming_up.RETRY_S + 1

    assert coming_up.soon(conn, KEY, today=NOW.date(), clock=lambda: clock[0])


def test_on_while_starting_coming_up_is_empty_and_asked_again_soon(conn, on):
    clock = [0.0]

    assert coming_up.soon(conn, KEY, today=NOW.date(), clock=lambda: clock[0]) == []
    fake = FakeEngine(now=NOW)
    fake.know_movie(SOON.tmdb_id, "Far Lantern", year=2027, release_date=date(2026, 12, 20))
    fake.add_title(SOON)
    current.publish(fake)
    clock[0] = coming_up.RETRY_S + 1

    assert [
        c.tmdb_id for c in coming_up.soon(conn, KEY, today=NOW.date(), clock=lambda: clock[0])
    ] == [SOON.tmdb_id]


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
    mailgun.send.side_effect = lambda to, subject, html: sent.append(to)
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


def test_still_looking_cards_hold_only_the_seasons_the_engine_searches_for(fake):
    fake.know_show(SHOW.tmdb_id, "Salt Road", tvdb_id=9502, seasons={1: _past(2), 2: _past(1)})
    fake.add_title(SHOW)
    # The first season downloads; the second is still searched for.
    fake.offer(_release(SHOW, "Salt.Road.S01", (EpisodeRef(1, 1), EpisodeRef(1, 2))))
    fake.run_searches()
    fake.know_movie(FILM.tmdb_id, "Ember Coast", year=2025)
    fake.add_title(FILM)

    cards = {c["tmdb_id"]: c for c in engine_cards(fake, NOW.date())}

    assert cards[SHOW.tmdb_id]["tvdb_id"] == 9502
    assert [s["number"] for s in cards[SHOW.tmdb_id]["stuck_seasons"]] == [2]
    assert cards[FILM.tmdb_id]["kind"] == "movie"
    assert cards[FILM.tmdb_id]["searching_since"] == NOW.timestamp()


def test_a_film_not_out_yet_gets_no_still_looking_card(fake):
    fake.know_movie(SOON.tmdb_id, "Far Lantern", year=2027, release_date=date(2027, 1, 15))
    fake.add_title(SOON)
    fake.advance(timedelta(hours=2))

    assert engine_cards(fake, NOW.date()) == []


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

    assert engine_cards(fake, NOW.date()) == []


def test_a_film_out_today_is_still_looked_for_not_coming_up(conn, fake):
    fake.know_movie(SOON.tmdb_id, "Far Lantern", year=NOW.year, release_date=NOW.date())
    fake.add_title(SOON)
    fake.advance(timedelta(hours=2))

    assert [c["tmdb_id"] for c in engine_cards(fake, NOW.date())] == [SOON.tmdb_id]
    data = build_downloads_response(conn, KEY)
    assert _card(data, SOON)["state"] == "searching"
    assert data["upcoming"] == []
