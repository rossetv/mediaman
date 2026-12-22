"""The download queue, its actions, coming up, the mails and the arr jobs while the engine is on;
and, off or in shadow, the arr path as before with the engine never asked."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock

import pytest
import requests

from mediaman.domain import arr_or_engine
from mediaman.domain.acquisition import search_trigger, self_care
from mediaman.domain.downloads import coming_up, strip
from mediaman.domain.downloads import queue as dl_queue
from mediaman.domain.downloads.notifications import check_download_notifications
from mediaman.domain.downloads.queue import ENGINE_DOWN, build_downloads_response
from mediaman.domain.downloads.queue.from_engine import TRY_ANOTHER
from mediaman.domain.downloads.request_updates import engine_cards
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


def _refuse(*_a: object, **_k: object) -> object:
    raise AssertionError("an arr or NZBGet client was built")


def _no_arrs(monkeypatch: pytest.MonkeyPatch) -> None:
    for target in (
        "mediaman.domain.acquisition.build.build_radarr_from_db",
        "mediaman.domain.acquisition.build.build_sonarr_from_db",
        "mediaman.domain.downloads.queue.build_nzbget_from_db",
        "mediaman.domain.downloads.queue.fetch_arr_queue_result",
        "mediaman.domain.downloads.coming_up.build_radarr_from_db",
        "mediaman.domain.downloads.coming_up.build_sonarr_from_db",
        "mediaman.domain.acquisition.self_care.build_radarr_from_db",
        "mediaman.domain.acquisition.self_care.build_sonarr_from_db",
        "mediaman.domain.acquisition.search_trigger.fetch_arr_queue_result",
    ):
        monkeypatch.setattr(target, _refuse)


@pytest.fixture(autouse=True)
def _fresh():
    dl_queue._reset_previous_queue()
    coming_up.forget()
    yield
    dl_queue._reset_previous_queue()
    coming_up.forget()


@pytest.fixture
def on(monkeypatch):
    """The engine on, with nothing published yet; no arr client may be built."""
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(arr_or_engine, "_published", [None])
    monkeypatch.setattr(dl_queue, "now_utc", lambda: LATER)
    _no_arrs(monkeypatch)


@pytest.fixture
def fake(on, monkeypatch):
    engine = FakeEngine(now=NOW)
    monkeypatch.setattr(arr_or_engine, "_published", [engine])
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
    assert data["downloads_set_up"] == {"movies": True, "shows": True}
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
    monkeypatch.setattr(arr_or_engine, "_published", [_Down()])

    data = build_downloads_response(conn, KEY)

    assert data["hero"] is None and data["outage"] == ENGINE_DOWN and data["unreachable"]


def test_on_an_item_gone_while_the_download_client_is_paused_is_gone(conn, fake):
    _fill(fake)
    fake.pause_client()

    assert jobs.find_item(build_downloads_response(conn, KEY), "engine:dl-999", None) is None


def test_on_while_starting_the_queue_is_empty_and_says_the_engine_is_starting(conn, on):
    data = build_downloads_response(conn, KEY)

    assert data["hero"] is None and data["queue"] == [] and data["upcoming"] == []
    assert data["outage"] == arr_or_engine.STARTING
    # Not empty, so nothing waited for is taken as done.
    assert data["unreachable"]


@pytest.mark.parametrize("mode", [None, "shadow"])
def test_off_and_shadow_build_the_arr_queue_and_never_ask_the_engine(conn, monkeypatch, mode):
    if mode is None:
        monkeypatch.delenv("MEDIAMAN_ENGINE", raising=False)
    else:
        monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    monkeypatch.setattr(arr_or_engine, "_published", [_Boom()])
    for target in (
        "mediaman.domain.acquisition.build.build_radarr_from_db",
        "mediaman.domain.acquisition.build.build_sonarr_from_db",
        "mediaman.domain.downloads.queue.build_nzbget_from_db",
    ):
        monkeypatch.setattr(target, lambda *a, **k: None)

    data = build_downloads_response(conn, KEY)

    assert data["downloads_set_up"] == {"movies": False, "shows": False}
    assert data["hero"] is None and data["outage"] == ""


def test_on_the_strip_tells_the_engines_titles_by_name_and_id(conn, fake):
    _fill(fake)
    data = build_downloads_response(conn, KEY)

    # Just after the film was imported, while it is told as ready.
    items = {i.tmdb_id: i for i in strip.collect(data, (), NOW + timedelta(seconds=30))}

    assert items[SHOW.tmdb_id].state == "searching"
    assert items[SHOW.tmdb_id].title == "Salt Road"
    assert items[FILM.tmdb_id].key == f"engine::{FILM.tmdb_id}"
    assert items[DONE.tmdb_id].state == "ready"
    assert strip.for_viewer(_card(data, SHOW)) == {}


# --- Abandon, try again, resume -----------------------------------------------------------


def test_on_abandon_stops_wanting_only_the_chosen_stuck_season(conn, fake):
    _fill(fake)
    item = jobs.find_item(
        build_downloads_response(conn, KEY), f"engine:search-tv-{SHOW.tmdb_id}", None
    )

    done = jobs.cancel_item(conn, KEY, item, user="admin", via="web", seasons=[1])

    assert done == {"kind": "series", "succeeded": [1], "failed": []}
    seasons = {s.number: s.wanted for s in fake.states([SHOW])[SHOW].seasons}
    assert seasons == {1: False, 2: True}


def test_on_abandon_refuses_a_season_that_is_not_stuck(conn, fake):
    _one_season_held(fake)
    fake.advance(LATER - NOW)
    item = jobs.find_item(
        build_downloads_response(conn, KEY), f"engine:search-tv-{SHOW.tmdb_id}", None
    )

    with pytest.raises(jobs.JobError) as refused:
        jobs.cancel_item(conn, KEY, item, user="admin", via="web", seasons=[1])

    assert refused.value.code == "invalid"
    assert all(s.wanted for s in fake.states([SHOW])[SHOW].seasons)


def test_on_try_again_has_the_engine_fetch_another_copy_of_one_that_needs_a_person(conn, fake):
    ref = _fill(fake)
    fake.offer(_release(FILM, "Ember.Coast.Other.1080p"))
    fake.hold(ref, "the download is broken")
    card = _card(build_downloads_response(conn, KEY), FILM)
    assert card["state"] == "needs_attention" and card["stopped"] == TRY_ANOTHER
    assert card["attention_hint"] == ""

    assert jobs.retry_item(conn, card) == ref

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
        jobs.find_item(payload, "engine:dl-1", None)

    assert refused.value.code == "unavailable"
    assert refused.value.message == arr_or_engine.STARTING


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
    monkeypatch.setattr(arr_or_engine, "_published", [_Down()])
    clock = [0.0]

    assert coming_up.soon(conn, KEY, today=NOW.date(), clock=lambda: clock[0]) == []
    fake = FakeEngine(now=NOW)
    fake.know_movie(SOON.tmdb_id, "Far Lantern", year=2027, release_date=date(2026, 12, 20))
    fake.add_title(SOON)
    arr_or_engine.publish(fake)
    clock[0] = coming_up.RETRY_S + 1

    assert coming_up.soon(conn, KEY, today=NOW.date(), clock=lambda: clock[0])


def test_on_while_starting_coming_up_is_empty_and_asked_again_soon(conn, on):
    clock = [0.0]

    assert coming_up.soon(conn, KEY, today=NOW.date(), clock=lambda: clock[0]) == []
    fake = FakeEngine(now=NOW)
    fake.know_movie(SOON.tmdb_id, "Far Lantern", year=2027, release_date=date(2026, 12, 20))
    fake.add_title(SOON)
    arr_or_engine.publish(fake)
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


def test_on_the_search_job_asks_no_arr_and_mails_from_the_engines_searches(conn, fake, monkeypatch):
    fake.know_movie(FILM.tmdb_id, "Ember Coast", year=2025)
    fake.add_title(FILM)
    told: list[list] = []
    monkeypatch.setattr(
        "mediaman.domain.downloads.request_updates.send_request_updates",
        lambda _conn, _key, cards, *, now: told.append(list(cards)),
    )

    search_trigger.trigger_pending_searches(conn, KEY)

    assert [[c["tmdb_id"] for c in cards] for cards in told] == [[FILM.tmdb_id]]


def test_on_while_starting_the_search_job_mails_nobody(conn, on, monkeypatch):
    told: list[object] = []
    monkeypatch.setattr(
        "mediaman.domain.downloads.request_updates.send_request_updates",
        lambda *a, **k: told.append(a),
    )

    search_trigger.trigger_pending_searches(conn, KEY)

    assert told == []


def test_on_the_arr_care_job_asks_no_arr(conn, on):
    self_care.look_after_arrs(conn, KEY)


# --- Off and shadow: each job and reader keeps to the arr path ----------------------------


@pytest.fixture(params=[None, "shadow"])
def arr_path(request, monkeypatch):
    """The engine off or in shadow, with one published that must not be asked; each arr client
    built is noted, and none is set up."""
    if request.param is None:
        monkeypatch.delenv("MEDIAMAN_ENGINE", raising=False)
    else:
        monkeypatch.setenv("MEDIAMAN_ENGINE", request.param)
    monkeypatch.setattr(arr_or_engine, "_published", [_Boom()])
    built: list[str] = []

    def builder(name):
        def build(*_a, **_k):
            built.append(name)

        return build

    for module in (
        "mediaman.domain.acquisition.build",
        "mediaman.domain.downloads.coming_up",
        "mediaman.domain.acquisition.self_care",
        "mediaman.domain.acquisition.search_trigger",
    ):
        for name in ("radarr", "sonarr"):
            target = f"{module}.build_{name}_from_db"
            monkeypatch.setattr(target, builder(name), raising=False)
    return built


def test_off_and_shadow_the_search_job_reads_the_arr_queue(conn, arr_path, monkeypatch):
    def fetch(*_a, **_k):
        arr_path.append("queue")
        raise requests.RequestException("not answering")

    monkeypatch.setattr(search_trigger, "fetch_arr_queue_result", fetch)
    told: list[object] = []
    monkeypatch.setattr(
        "mediaman.domain.downloads.request_updates.send_request_updates",
        lambda *a, **k: told.append(a[2]),
    )

    search_trigger.trigger_pending_searches(conn, KEY)

    assert "queue" in arr_path and told == [[]]


def test_off_and_shadow_the_arr_care_job_asks_radarr_and_sonarr(conn, arr_path):
    self_care.look_after_arrs(conn, KEY)

    assert sorted(arr_path) == ["radarr", "sonarr"]


def test_off_and_shadow_coming_up_asks_radarr_and_sonarr(conn, arr_path):
    assert coming_up.soon(conn, KEY, today=NOW.date()) == []
    assert sorted(arr_path) == ["radarr", "sonarr"]


def test_off_and_shadow_the_ready_mail_asks_radarr(conn, arr_path, mailed):
    insert_download_notification(conn, title="Ember Coast", tmdb_id=FILM.tmdb_id)

    check_download_notifications(conn, KEY)

    assert "radarr" in arr_path and mailed == []
