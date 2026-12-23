"""`now`, how a title and each of its seasons stand: true in every state, a viewer told only
what a viewer may be, and read without asking Plex or TMDB. With it, the episodes of a season
that are not there, and the search for one by its name."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.downloads import titles
from mediaman.domain.downloads.notifications import has_unsent_notification
from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    NO_ROOM,
    Asks,
    EpisodeRef,
    EpisodeState,
    QueueItem,
    QueueStatus,
    Release,
    TitleKey,
)
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.engine.library import on_disk, store
from mediaman.domain.library import catalog
from mediaman.domain.library.metadata.plex_watch import PlexError
from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.domain.library.scanner.repository.media_items import upsert_media_item
from mediaman.domain.media_actions import requests as media_requests
from mediaman.platform.rate_limit import RateLimiter
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.download.status._engine import engine_status
from mediaman.web.routes.watch import catalog_api, pages, title_now, title_preview_api
from tests.helpers.factories import (
    insert_admin_user,
    insert_download_notification,
    insert_media_item,
    insert_settings,
)
from tests.helpers.node_batch import run_node

NOW = datetime.now(UTC).replace(microsecond=0)
PAST = date(2024, 1, 1)
# Within the year the calendar looks ahead.
SOON = NOW.date() + timedelta(days=30)
FILM, SHOW = TitleKey("movie", 501), TitleKey("tv", 601)
KEY = "0" * 64

#: What TMDB was last heard to say of each title.
HELD = {
    ("movie", 501): {"title": "Quarry", "year": 2024, "release_date": "2024-01-01"},
    ("tv", 601): {
        "title": "Harbour Lights",
        "year": 2024,
        "tvdb_id": 9601,
        "tmdb_seasons": [
            {"number": n, "name": f"Season {n}", "episode_count": 4, "air_date": "2024-01-01"}
            for n in (1, 2, 3)
        ]
        + [
            {"number": 4, "name": "Season 4", "episode_count": 2, "air_date": SOON.isoformat()},
            {"number": 5, "name": "Season 5", "episode_count": 2, "air_date": "2024-01-01"},
        ],
    },
}

ITEM = {
    "key", "group", "state", "kind", "title", "href", "poster_url", "percent", "minutes", "season",
    "episode", "ready", "of", "play", "mine", "can", "looking", "told",
}  # fmt: skip
#: Every field a viewer's answer may hold, at each level.
VIEWER = {
    "now": {
        "ok", "library_ref", "tracked", "follows", "setup", "outage", "mail", "mailed", "item",
        "copy", "evicted", "airs", "comes", "comes_short", "at_home", "out_since", "seasons", "plex",
    },
    # "making" only picks between "Making room" and "Waiting for space", as a viewer's cards say.
    "item": ITEM
    | {
        "since", "day", "arriving", "at", "copy", "episodes", "stuck", "making", "left", "coming",
        "sought", "next_look", "wait",
    },
    "season": {
        "number", "status", "asked", "askable", "refusal", "have", "out", "all", "stopped", "checks",
        "unlisted", "sought", "airs", "evicted", "part", "coming",
    },
    "part": {
        "state", "percent", "minutes", "left", "several", "looking", "told", "day", "stuck",
        "making", "replacing", "sought", "next_look", "wait",
    },
}  # fmt: skip


@pytest.fixture
def fake(monkeypatch):
    # What landed counts as just landed for some minutes only, and a long run is longer.
    monkeypatch.setattr(sys.modules[__name__], "NOW", datetime.now(UTC).replace(microsecond=0))
    engine = FakeEngine(now=NOW - timedelta(minutes=5))
    engine.know_movie(FILM.tmdb_id, "Quarry", year=2024)
    engine.know_show(
        SHOW.tmdb_id, "Harbour Lights", tvdb_id=9601,
        seasons={
            1: [PAST] * 4, 2: [PAST] * 4, 3: [PAST, PAST, SOON], 4: [SOON] * 2, 5: [PAST] * 2,
        },
        titles={EpisodeRef(2, 1): "The Long Tide", EpisodeRef(3, 2): "Low Water"},
    )  # fmt: skip
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])
    monkeypatch.setattr(catalog, "held_details", lambda kind, i: HELD.get((kind, i)))
    monkeypatch.setattr(TmdbClient, "from_db", lambda *_a, **_k: None)

    def no_plex(*_a, **_k):
        raise AssertionError("Plex was asked")

    monkeypatch.setattr(pages, "PlexWatch", no_plex)
    catalog.clear_library_index()
    yield engine
    catalog.clear_library_index()


@pytest.fixture
def client(app_factory, conn, fake):
    insert_settings(conn, plex_libraries='["1"]')
    web = app_factory(title_now.router, catalog_api.router, title_preview_api.router, conn=conn)
    for name, role in (("alex", "admin"), ("mia", "viewer"), ("jo", "viewer")):
        insert_admin_user(conn, username=name, role=role)

    def as_(name: str) -> TestClient:
        made = TestClient(web)
        made.cookies.set(HOST_SESSION_COOKIE, create_session(conn, name))
        return made

    return as_


def _now(client, ref: str, who: str = "alex") -> dict:
    resp = client(who).get(f"/api/watch/title/{ref}/now")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _film(client, who: str = "alex") -> dict:
    return _now(client, "tmdb-movie-501", who)


def _seasons(client, who: str = "alex", ref: str = "tmdb-tv-601") -> dict[int, dict]:
    return {s["number"]: s for s in _now(client, ref, who)["seasons"]}


def _release(key: TitleKey, guid: str, *numbers: tuple[int, int], size: int = 8000) -> Release:
    return Release(
        key=key, guid=guid, indexer_id=1, indexer="Indexer A", name=f"Release.{guid}",
        quality="WEBDL-1080p", size_bytes=size, age_days=1,
        episodes=tuple(EpisodeRef(*n) for n in numbers),
    )  # fmt: skip


def _grab(fake, key: TitleKey, guid: str, *numbers, replace: bool = False) -> str:
    release = _release(key, guid, *numbers)
    fake.offer(release)
    return fake.grab(release, replace_existing=replace)


def _ask(conn, name: str, key: TitleKey) -> None:
    conn.execute(
        "INSERT INTO user_download_requests (user_id, media_type, tmdb_id, requested_at)"
        " SELECT id, ?, ?, ? FROM admin_users WHERE username = ?",
        (key.kind, key.tmdb_id, NOW.isoformat(), name),
    )
    conn.commit()


def _library_film(conn, **fields) -> None:
    insert_media_item(conn, id="100", plex_rating_key="100", title="Quarry", **fields)
    conn.execute("UPDATE media_items SET tmdb_id = 501 WHERE id = '100'")
    conn.commit()


# --- a film ------------------------------------------------------------------------------------


def _wanted(fake):
    fake.add_title(FILM)


def _looked(fake):
    fake.add_title(FILM)
    fake.searched(FILM, times=2, outcome="none_taken")


def _downloading(fake):
    fake.add_title(FILM)
    fake.progress(_grab(fake, FILM, "a"), 6000, bytes_per_second=100)


def _importing(fake):
    fake.add_title(FILM)
    fake.downloaded(_grab(fake, FILM, "a"))


def _held(fake):
    fake.add_title(FILM)
    fake.hold(_grab(fake, FILM, "a"), "The download is password protected")


def test_a_season_that_only_waits_for_its_day_says_the_day(client, fake):
    fake.add_title(SHOW, frozenset({4}))

    season = _seasons(client)[4]

    assert (season["status"], season["part"]["state"], season["part"]["day"]) == (
        "not_out", "coming", SOON.isoformat(),
    )  # fmt: skip


def _not_out(fake):
    fake.know_movie(FILM.tmdb_id, "Quarry", year=SOON.year, release_date=SOON)
    fake.add_title(FILM)


def _in_the_engine_alone(fake):
    fake.add_title(FILM)
    fake.finish(_grab(fake, FILM, "a"))


@pytest.mark.parametrize(
    ("go", "tracked", "item"),
    [
        (lambda fake: None, False, None),
        (_wanted, True, ("searching", None, None)),
        (_looked, True, ("searching", None, None)),
        (_downloading, True, ("downloading", 25, 1)),
        (_importing, True, ("almost_ready", 100, None)),
        (_held, True, ("needs_attention", None, None)),
        (_not_out, True, ("coming", None, None)),
        # Plex does not list it yet, so it is not there to play.
        (_in_the_engine_alone, True, ("almost_ready", 100, None)),
    ],
)
def test_a_film_is_told_as_it_stands(client, fake, go, tracked, item):
    go(fake)

    now = _film(client)

    said = now["item"] and (now["item"]["state"], now["item"]["percent"], now["item"]["minutes"])
    assert (now["tracked"], said, now["copy"], now["seasons"]) == (tracked, item, None, [])


def test_a_film_that_is_not_out_says_when_it_is_whether_asked_for_or_not(client, fake, monkeypatch):
    held = {"title": "Quarry", "release_date": SOON.isoformat()}
    monkeypatch.setitem(HELD, ("movie", 501), held)
    assert _film(client)["airs"] == SOON.isoformat()

    _not_out(fake)

    assert _film(client)["airs"] == SOON.isoformat()


def test_the_day_is_the_one_it_can_be_had_at_home_where_that_is_known(
    client, fake, conn, monkeypatch
):
    held = {"title": "Quarry", "release_date": SOON.isoformat()}
    monkeypatch.setitem(HELD, ("movie", 501), held)
    assert (_film(client)["airs"], _film(client)["at_home"]) == (SOON.isoformat(), False)

    home = SOON + timedelta(days=60)
    held["home_date"] = home.isoformat()
    assert (_film(client)["airs"], _film(client)["at_home"]) == (home.isoformat(), True)

    # Asked for, the engine holds that day, and says which of the two it is.
    fake.know_movie(FILM.tmdb_id, "Quarry", year=SOON.year, release_date=home)
    fake.add_title(FILM)
    movie = store.add_movie(conn, tmdb_id=FILM.tmdb_id, title="Quarry", now=NOW.isoformat())
    conn.execute("INSERT INTO engine_meta (key, value) VALUES (?, '1')", (f"home_release:{movie}",))
    conn.commit()
    assert (_film(client)["airs"], _film(client)["at_home"]) == (home.isoformat(), True)


def test_a_film_already_out_has_no_day_to_wait_for(client, fake):
    assert _film(client)["airs"] is None


@pytest.mark.parametrize(("ago", "told"), [(3, True), (400, False)])
def test_a_film_that_came_out_lately_keeps_its_day(client, monkeypatch, ago, told):
    out = (NOW - timedelta(days=ago)).date().isoformat()
    monkeypatch.setitem(HELD, ("movie", 501), {"title": "Quarry", "release_date": out})

    now = _film(client)

    assert (now["airs"], now["out_since"]) == (None, out if told else None)


def test_a_library_film_nothing_of_which_is_on_its_way_has_no_item(client, fake, conn):
    _library_film(conn)

    now = _now(client, "movie-100")

    assert (now["library_ref"], now["item"], now["copy"]) == ("movie-100", None, None)
    assert _film(client)["library_ref"] == "movie-100"


def test_what_has_arrived_is_no_longer_on_its_way(client, fake, conn):
    _library_film(conn)
    _in_the_engine_alone(fake)

    assert _now(client, "movie-100")["item"] is None


def test_another_copy_of_a_film_that_is_there_is_its_copy_for_whoever_downloads_shows_it(
    client, fake, conn
):
    _library_film(conn)
    _in_the_engine_alone(fake)
    fake.progress(_grab(fake, FILM, "b", replace=True), 4000)
    _ask(conn, "mia", FILM)

    for who in ("alex", "mia"):
        now = _now(client, "movie-100", who)
        assert (now["item"], now["copy"]["copy"], now["copy"]["percent"]) == (None, "another", 50)
    jos = _now(client, "movie-100", "jo")
    assert (jos["item"], jos["copy"]) == (None, None)


def test_a_chosen_copy_that_waits_for_room_is_the_films_copy(client, fake, conn):
    _library_film(conn)
    _in_the_engine_alone(fake)
    fake.make_room(100)
    chosen = _release(FILM, "b")
    fake.offer(chosen)
    fake.grab(chosen, replace_existing=True, picked=True, waits=True)

    now = _now(client, "movie-100")

    assert (now["item"], now["copy"]["state"], now["copy"]["looking"]) == (
        None, "waiting_for_space", False,
    )  # fmt: skip


def test_what_is_to_replace_a_marked_film_waits_for_room_as_its_copy(
    client, fake, conn, monkeypatch
):
    _library_film(conn)
    _in_the_engine_alone(fake)
    found = QueueItem(
        "search-movie-501", FILM, "Quarry", QueueStatus.SEARCHING, size_bytes=8000,
        searches=1, attention=NO_ROOM, outcome="no_space",
    )  # fmt: skip
    monkeypatch.setattr(fake, "queue", lambda: (found,))

    now = _now(client, "movie-100")

    assert (now["item"], now["copy"]["state"]) == (None, "waiting_for_space")
    # No title can be removed for it, so there is nothing anybody need do.
    assert "stuck" not in now["copy"] and "room" not in now["copy"]["can"]


def test_a_better_copy_nobody_asked_for_is_an_admins_alone(client, fake, conn):
    _library_film(conn)
    _in_the_engine_alone(fake)
    ref = fake._start(_release(FILM, "b"), replace_existing=True)
    fake.progress(ref, 2000)
    _ask(conn, "mia", FILM)

    admins = _now(client, "movie-100")
    assert (admins["item"], admins["copy"]["copy"], admins["copy"]["percent"]) == (
        None, "better", 75,
    )  # fmt: skip
    assert _now(client, "movie-100", "mia")["copy"] is None


def test_an_evicted_film_says_when_and_what_for_and_how_to_get_it_back(client, fake, conn):
    record_deleted_media(
        conn, log_audit(conn, "100", "evicted", "keep_free:Vault"), media_type="movie",
        tmdb_id=501, tvdb_id=None, season_number=None, title="Quarry",
    )  # fmt: skip
    conn.execute(
        "INSERT INTO pruned_progress (username, rating_key, media_item_id, file_path,"
        " position_s, duration_s, watched, updated_at, pruned_at)"
        " VALUES ('mia', '100', '100', '/media/Quarry.mkv', 2520.7, 6000, 0, :at, :at)",
        {"at": NOW.isoformat()},
    )
    conn.commit()

    admins, mias = _film(client)["evicted"], _film(client, "mia")["evicted"]

    assert "free on Vault" in admins["said"]
    assert mias == {
        "said": "Evicted today to make room.",
        "kept_place": 2520,
        "request": {"url": "/api/media/redownload", "body": {"title": "Quarry", "tmdb_id": 501}},
    }
    # The key the film had in the library leads to where it now is.
    assert _now(client, "movie-100", "mia") == {"ok": True, "library_ref": "tmdb-movie-501"}


def test_what_was_just_asked_for_shows_at_once(client, fake, conn, monkeypatch):
    # The list is built at most once in a while, however many screens read it.
    monkeypatch.setattr(titles, "HOLD_S", 60.0)
    assert _film(client, "mia")["item"] is None

    media_requests.add_title(
        conn, kind="movie", tmdb_id=501, seasons=None, user="mia", via="web", title="Quarry",
        secret_key="0" * 64,
    )  # fmt: skip

    item = _film(client, "mia")["item"]
    assert (item["state"], item["mine"], item["can"]) == ("searching", True, ["forget"])


def test_an_ask_held_only_as_a_mail_notice_is_ones_own_on_the_page_as_in_the_list(
    client, fake, conn
):
    _wanted(fake)
    insert_download_notification(
        conn, title="Quarry", tmdb_id=501, username="mia", email="mia@example.com", notified=0
    )
    [listed] = titles.items(conn, titles.built(conn, "0" * 64), "mia", admin=False)

    said = {who: _film(client, who)["item"] for who in ("mia", "jo")}

    assert listed["mine"] is True
    assert (said["mia"]["mine"], said["mia"]["can"]) == (True, listed["can"])
    assert said["jo"]["mine"] is False


@pytest.mark.parametrize("kind", ["movie", "tv"])
def test_a_mail_may_be_asked_for_while_plex_is_still_to_list_what_came(client, fake, conn, kind):
    key, name = (FILM, "Quarry") if kind == "movie" else (SHOW, "Harbour Lights")
    if kind == "movie":
        _wanted(fake)
        fake.finish(_grab(fake, key, "a"))
    else:
        fake.add_title(key, frozenset({1}))
        fake.finish(_grab(fake, key, "s1", *[(1, n) for n in (1, 2, 3, 4)]))
    ref = f"tmdb-{kind}-{key.tmdb_id}"
    item = _now(client, ref, "mia")["item"]
    assert (item["state"], item["arriving"], item["mine"]) == ("almost_ready", True, False)

    answer = media_requests.add_title(
        conn, kind=kind, tmdb_id=key.tmdb_id, user="mia", via="web", title=name,
        seasons=None if kind == "movie" else media_requests.SeasonPicks(search_seasons=[1]),
        secret_key="0" * 64, limited=False,
    )  # fmt: skip

    assert (answer.ok, answer.extra.get("joined")) == (True, True)
    assert has_unsent_notification(
        conn, email=None, username="mia", tmdb_id=key.tmdb_id, tvdb_id=None,
        service="radarr" if kind == "movie" else "sonarr",
        season_number=None if kind == "movie" else 1,
    )  # fmt: skip
    assert _now(client, ref, "mia")["item"]["mine"] is True


# --- a show ------------------------------------------------------------------------------------


def _mixed(fake):
    """Season 1 there, 2 coming whole, 3 part there with an episode coming, 4 yet to air, 5 not
    asked for."""
    fake.add_title(SHOW, frozenset({1, 2, 3, 4}))
    fake.finish(_grab(fake, SHOW, "s1", *[(1, n) for n in (1, 2, 3, 4)]))
    fake.finish(_grab(fake, SHOW, "s3e1", (3, 1)))
    fake.progress(_grab(fake, SHOW, "s2", *[(2, n) for n in (1, 2, 3, 4)]), 6000)
    fake.progress(_grab(fake, SHOW, "s3e2", (3, 2)), 2000)


def test_each_season_is_told_by_what_is_there_and_what_brings_the_rest(client, fake):
    _mixed(fake)

    seasons = _seasons(client)

    assert {
        n: (
            s["status"],
            (s["have"], s["out"], s["all"]),
            s["part"] and (s["part"]["state"], s["part"]["percent"]),
            s["coming"],
            s["askable"],
        )
        for n, s in seasons.items()
    } == {
        1: ("held", (4, 4, 4), None, [], False),
        # All of a season at once: no episode of it is counted by itself.
        2: ("downloading", (0, 4, 4), ("downloading", 25), [], False),
        # One of the two that are out has landed, and three quarters of the other.
        3: ("partly_held", (1, 2, 3), ("downloading", 87), [{"n": 2, "percent": 75}], False),
        # The list awaits one episode of a show at a time: the next, of season 3.
        4: ("not_out", (0, 0, 2), None, [], False),
        5: ("not_asked", (0, 2, 2), None, [], True),
    }
    assert (seasons[3]["airs"], seasons[4]["airs"]) == (SOON.isoformat(), SOON.isoformat())
    assert seasons[4]["asked"] is True


@pytest.mark.parametrize(
    ("go", "status", "state"),
    [
        (lambda f, ref: None, "queued", "queued"),
        (lambda f, ref: f.pause(ref), "queued", "queued"),
        (lambda f, ref: f.downloaded(ref), "downloading", "almost_ready"),
        (lambda f, ref: f.hold(ref, "It would not unpack"), "needs_attention", "needs_attention"),
        (lambda f, ref: f.fail(ref, "It would not unpack"), "asked", "searching"),
    ],
)
def test_a_seasons_word_never_disagrees_with_its_download(client, fake, go, status, state):
    fake.add_title(SHOW, frozenset({2}))
    go(fake, _grab(fake, SHOW, "s2", *[(2, n) for n in (1, 2, 3, 4)]))

    season = _seasons(client)[2]

    assert (season["status"], season["part"]["state"]) == (status, state)


def test_a_season_given_up_on_is_still_asked_for_and_says_so(client, fake):
    fake.add_title(SHOW, frozenset({2}))
    for n in range(8):
        fake.fail(_grab(fake, SHOW, f"f{n}", *[(2, e) for e in (1, 2, 3, 4)]), "bad")

    season = _seasons(client)[2]

    assert (season["status"], season["part"]["state"]) == ("asked", "given_up")


def test_a_season_all_there_is_not_on_its_way_for_an_episode_yet_to_air_or_a_new_copy(client, fake):
    fake.add_title(SHOW, frozenset({3}))
    fake.finish(_grab(fake, SHOW, "s3", (3, 1), (3, 2)))

    season = _seasons(client)[3]
    assert (season["status"], season["part"], season["airs"]) == ("held", None, SOON.isoformat())

    fake.progress(_grab(fake, SHOW, "again", (3, 1), replace=True), 100)

    season = _seasons(client)[3]
    assert (season["status"], season["part"], season["coming"]) == ("held", None, [])


def test_a_new_episode_of_a_season_that_is_all_here_so_far_is_no_copy_of_one(client, fake):
    fake.add_title(SHOW, frozenset({3}))
    fake.finish(_grab(fake, SHOW, "s3", (3, 1), (3, 2)))
    fake.progress(_grab(fake, SHOW, "early", (3, 3)), 6000, bytes_per_second=100)  # not out yet

    now = _now(client, "tmdb-tv-601")
    season = next(s for s in now["seasons"] if s["number"] == 3)
    assert (season["status"], season["part"]["replacing"]) == ("held", [])
    assert [e["n"] for e in season["coming"]] == [3]
    ran = run_node(
        Path(__file__).parents[1] / "js" / "title_words_harness.js",
        json.dumps([
            ["season", season, True, now],
            ["line", {"kind": "show", "in_library": True, "play": {"href": "/play"}}, now, True],
        ]),
    )  # fmt: skip
    assert ran.returncode == 0, ran.stderr
    row, line = json.loads(ran.stdout)
    assert row["mark"] == "dl" and "copy" not in row["text"]
    assert line["text"].startswith("Season 3 is on its way")


def _came_by_another_way(fake, *numbers: tuple[int, int]) -> None:
    """Files of these episodes, while the downloads of them go on."""
    for number in numbers:
        there = fake._start(_release(SHOW, "other", number), replace_existing=False)
        fake._import(fake._grabs.pop(there))


def test_a_season_all_there_is_not_on_its_way_though_its_episodes_download_again(client, fake):
    fake.add_title(SHOW, frozenset({1, 2}))
    for n in (1, 2, 3, 4):
        _grab(fake, SHOW, f"s1e{n}", (1, n))
    _grab(fake, SHOW, "both", (2, 1))
    _came_by_another_way(fake, *((1, n) for n in (1, 2, 3, 4)))

    seasons = _seasons(client)

    assert (seasons[1]["status"], seasons[1]["part"], seasons[1]["coming"]) == ("held", None, [])
    assert seasons[2]["part"]["state"] == "queued"


def test_every_episode_of_a_long_season_that_comes_by_itself_is_counted(client, fake):
    fake.know_show(SHOW.tmdb_id, "Harbour Lights", tvdb_id=9601, seasons={1: [PAST] * 14})
    fake.add_title(SHOW, frozenset({1}))
    for n in range(1, 13):
        _grab(fake, SHOW, f"s1e{n}", (1, n))

    assert len(_seasons(client)[1]["coming"]) == 12


def test_a_season_partly_there_counts_as_coming_only_the_episodes_it_lacks(client, fake):
    fake.add_title(SHOW, frozenset({1}))
    for n in (1, 2, 3, 4):
        _grab(fake, SHOW, f"s1e{n}", (1, n))
    _came_by_another_way(fake, (1, 1), (1, 2))

    season = _seasons(client)[1]

    assert (season["status"], season["have"]) == ("partly_held", 2)
    assert [e["n"] for e in season["coming"]] == [3, 4]


def test_a_show_not_followed_yet_lists_what_tmdb_last_said(client, fake):
    now = _now(client, "tmdb-tv-601")

    assert (now["tracked"], now["follows"], now["item"]) == (False, False, None)
    assert [(s["number"], s["status"], s["have"], s["askable"]) for s in now["seasons"]] == [
        (1, "not_asked", None, True),
        (2, "not_asked", None, True),
        (3, "not_asked", None, True),
        (4, "not_out", None, True),
        (5, "not_asked", None, True),
    ]


def test_a_library_show_known_by_its_tvdb_id_alone_is_told_the_engines_way(client, fake, conn):
    insert_media_item(
        conn, id="501", plex_rating_key="501", title="Season 1", show_title="Harbour Lights",
        media_type="tv_season", season_number=1, show_rating_key="500",
    )  # fmt: skip
    conn.execute("UPDATE media_items SET tvdb_id = 9601 WHERE id = '501'")
    conn.commit()
    fake.add_title(SHOW, frozenset({2}))

    now = _now(client, "show-500")

    assert (now["tracked"], now["item"]["key"]) == (True, "tv-601")
    assert {s["number"]: s["status"] for s in now["seasons"]}[1] == "held"


def _show_with_no_id(conn, monkeypatch) -> None:
    insert_media_item(
        conn, id="501", plex_rating_key="501", title="Season 1", show_title="Harbour Lights",
        media_type="tv_season", season_number=1, show_rating_key="500",
        file_path="/tv/Harbour Lights/Season 1",
    )  # fmt: skip
    conn.commit()

    def away(*_a, **_k):
        raise PlexError("away")

    monkeypatch.setattr(pages, "PlexWatch", away)


def test_a_show_plex_has_no_id_for_is_asked_for_by_the_engines(client, fake, conn, monkeypatch):
    _show_with_no_id(conn, monkeypatch)
    fake._roots["tv"] = "/tv"
    fake.add_title(SHOW, frozenset({1}))

    said = client("alex").get("/api/watch/title/show-500").json()

    assert any(s["askable"] for s in said["now"]["seasons"])
    assert said["seasons_request"] == {
        "url": "/api/search/download",
        "body": {"media_type": "tv", "tmdb_id": 601, "title": "Harbour Lights"},
    }


def test_a_show_nothing_has_an_id_for_offers_no_season_to_ask_for(client, fake, conn, monkeypatch):
    _show_with_no_id(conn, monkeypatch)
    record_deleted_media(
        conn, log_audit(conn, "501", "deleted", "by hand", actor="alex"), media_type="tv_season",
        tmdb_id=None, tvdb_id=None, season_number=1, title="Harbour Lights",
    )  # fmt: skip
    conn.commit()

    said = client("alex").get("/api/watch/title/show-500").json()

    assert said["seasons_request"] is None
    assert [s["number"] for s in said["now"]["seasons"] if s["askable"]] == []


def test_a_season_plex_lists_but_none_of_which_the_engine_has_is_told_by_its_search(
    client, fake, conn
):
    insert_media_item(
        conn, id="502", plex_rating_key="502", title="Season 2", show_title="Harbour Lights",
        media_type="tv_season", season_number=2, show_rating_key="500",
    )  # fmt: skip
    conn.execute("UPDATE media_items SET tmdb_id = 601 WHERE id = '502'")
    conn.commit()
    assert _seasons(client)[2]["status"] == "held"

    fake.add_title(SHOW, frozenset({2}))

    season = _seasons(client)[2]
    assert (season["status"], season["part"]["state"]) == ("asked", "searching")


def test_an_evicted_season_says_so_until_something_brings_it_again(client, fake, conn):
    fake.add_title(SHOW, frozenset({1}))
    fake.finish(_grab(fake, SHOW, "s1", *[(1, n) for n in (1, 2, 3, 4)]))
    fake.forget_files(SHOW)
    record_deleted_media(
        conn, log_audit(conn, "501", "evicted", "for:Saltmarsh"), media_type="tv_season",
        tmdb_id=601, tvdb_id=9601, season_number=1, title="Harbour Lights",
    )  # fmt: skip
    conn.commit()

    gone = _seasons(client, "mia")[1]
    assert (gone["evicted"], gone["askable"], gone["part"]) == (
        {"said": "Evicted today to make room for Saltmarsh."}, True, None,
    )  # fmt: skip

    fake.set_wanted(SHOW, True, frozenset({1}))

    back = _seasons(client, "mia")[1]
    assert (back["evicted"], back["part"]["state"]) == (None, "searching")


# --- who is told what --------------------------------------------------------------------------


def _every_state(fake):
    yield "nothing"
    _mixed(fake)
    yield "mixed"
    fake.hold(next(q.ref for q in fake.queue() if q.progress == 25), "It would not unpack")
    yield "stuck"
    fake.fail(next(q.ref for q in fake.queue() if q.progress == 75), "bad")
    fake.searched(SHOW, 3, times=3, outcome="none_found")
    yield "searched"


def _keys(now: dict) -> dict[str, set[str]]:
    rows = [now["item"], now["copy"]]
    return {
        "now": set(now),
        "item": set().union(*[set(r) for r in rows if r]),
        "season": set().union(*[set(s) for s in now["seasons"]]),
        "part": set().union(*[set(s["part"]) for s in now["seasons"] if s["part"]]),
    }


def test_a_viewer_is_told_only_what_a_viewer_may_be_in_every_state(client, fake, conn):
    _ask(conn, "jo", SHOW)
    for state in _every_state(fake):
        now = _now(client, "tmdb-tv-601", "mia")

        for level, keys in _keys(now).items():
            assert keys <= VIEWER[level], (state, level, keys - VIEWER[level])
        said = json.dumps(now)
        for hidden in ("jo", "Release.", "Indexer", "would not unpack"):
            assert f'"{hidden}"' not in said and (hidden == "jo" or hidden not in said), state
        if now["item"]:
            # Somebody else's title: it is told, and nothing of it is theirs to press.
            assert (now["item"]["mine"], now["item"]["can"]) == (False, []), state
        assert [s["part"]["stuck"] for s in now["seasons"] if s["part"] and s["part"]["stuck"]] in (
            [],
            ["admin"],
        )


@pytest.mark.parametrize(("who", "page"), [("alex", "settings/files/library-7"), ("mia", "")])
def test_a_season_of_an_empty_folder_gives_only_an_admin_the_page_that_asks(
    client, fake, monkeypatch, who, page
):
    fake.add_title(SHOW, frozenset({2}))
    fake.searched(SHOW, 2, outcome="", times=0)
    queue = fake.queue
    asks = Asks("anime", "settings/files/library-7")
    monkeypatch.setattr(fake, "queue", lambda: tuple(replace(q, asks=asks) for q in queue()))

    assert _seasons(client, who)[2]["part"]["asks"] == {
        "folder": "anime",
        "page": page,
        "unwritable": False,
    }


def _engine_rows(conn, *, follows: str = "all") -> None:
    conn.execute(
        "INSERT INTO engine_series (id, tmdb_id, tvdb_id, title, year, monitored, monitor_new,"
        " added_at) VALUES (7, 601, 9601, 'Harbour Lights', 2024, 1, ?, ?)",
        (follows, NOW.isoformat()),
    )
    conn.commit()


@pytest.mark.parametrize(("monitor_new", "follows"), [("all", True), ("none", False)])
def test_a_show_says_whether_later_seasons_come_by_themselves(
    client, fake, conn, monitor_new, follows
):
    fake.add_title(SHOW, frozenset({1}))
    _engine_rows(conn, follows=monitor_new)

    assert _film(client)["follows"] is False
    assert _now(client, "tmdb-tv-601", "mia")["follows"] is follows


@pytest.mark.parametrize("status", ["Ended", "Canceled"])
def test_no_season_is_said_to_come_of_a_show_that_has_ended(client, fake, conn, status):
    fake.add_title(SHOW, frozenset({1}))
    _engine_rows(conn)
    conn.execute("UPDATE engine_series SET status = ?", (status,))
    conn.commit()

    assert _now(client, "tmdb-tv-601")["follows"] is False


def test_a_show_is_headed_with_as_many_seasons_as_its_page_lists(client, fake, conn, monkeypatch):
    insert_media_item(
        conn, id="501", plex_rating_key="501", title="Season 1", show_title="Harbour Lights",
        media_type="tv_season", season_number=1, show_rating_key="500",
    )  # fmt: skip
    conn.execute("UPDATE media_items SET tmdb_id = 601 WHERE id = '501'")
    fake.add_title(SHOW, frozenset({1}))
    _engine_rows(conn)
    # An evicted season has no file and is listed all the same.
    conn.executemany(
        "INSERT INTO engine_seasons (series_id, season_number, evicted_at) VALUES (7, ?, ?)",
        [(0, None), (1, None), (2, NOW.isoformat())],
    )
    conn.commit()

    told = client("mia").get("/api/watch/title/show-500").json()
    preview = client("mia").get("/api/watch/preview/show-500").json()
    listed = {s["number"] for s in told["seasons"] + told["more_seasons"] + told["now"]["seasons"]}
    [show] = pages.lib.library_shows(conn, ["1"])

    assert listed - {0} == {1, 2, 3, 4, 5}
    assert (told["season_count"], preview["season_count"]) == (5, 5)
    # The downloader has two of them, and TMDB was last heard to list five.
    assert pages.show_subtitle(show) == "TV · 5 seasons"
    monkeypatch.setattr(catalog, "held_details", lambda *_a: None)
    assert pages.show_subtitle(show) == "TV · 2 seasons"


def test_an_episode_that_lands_as_the_page_is_read_is_here_and_not_still_coming(
    client, fake, conn, monkeypatch
):
    fake.add_title(SHOW, frozenset({1}))
    refs = [_grab(fake, SHOW, f"s1e{n}", (1, n)) for n in (1, 2, 3, 4)]
    before = titles.built(conn, "")
    for ref in refs[:2]:
        fake.finish(ref)
    monkeypatch.setattr(title_now.titles, "built", lambda *_a: before)

    season = _seasons(client)[1]

    assert (season["have"], [e["n"] for e in season["coming"]]) == (2, [3, 4])


def test_setup_not_done_is_said_at_every_read(client, fake, monkeypatch):
    _wanted(fake)
    monkeypatch.setattr(title_now, "setup_note", lambda _conn, role: f"Unfinished, says {role}.")

    assert _film(client)["setup"] == "Unfinished, says admin."
    assert _film(client, "mia")["setup"] == "Unfinished, says viewer."


@pytest.mark.parametrize(
    ("break_", "admins", "viewers"),
    [
        (lambda fake, mp: mp.setenv("MEDIAMAN_ENGINE", "off"), "off", "off"),
        (lambda fake, mp: mp.setattr(current, "_published", [None]), "starting", "unavailable"),
        (lambda fake, mp: fake.pause_client(), "paused", "waiting"),
        (lambda fake, mp: None, None, None),
    ],
)
def test_a_viewer_is_told_whether_asking_works_and_not_what_is_out(
    client, fake, monkeypatch, break_, admins, viewers
):
    break_(fake, monkeypatch)

    assert (_film(client)["outage"], _film(client, "mia")["outage"]) == (admins, viewers)


@pytest.mark.parametrize("what", ["title", "preview"])
def test_a_pick_saved_without_a_tmdb_id_stands_as_nothing(client, conn, what):
    conn.execute(
        "INSERT INTO user_picks (username, title, media_type, tmdb_id, reason, batch_id, created_at)"
        " VALUES ('mia', 'Old Pick', 'movie', NULL, '', 'b', ?)",
        (NOW.isoformat(),),
    )
    conn.commit()
    (pick,) = conn.execute("SELECT MAX(id) FROM user_picks").fetchone()

    now = client("mia").get(f"/api/watch/{what}/pick-{pick}").json()["now"]

    assert set(now) == VIEWER["now"]
    assert (now["item"], now["seasons"], now["outage"]) == (None, [], None)


@pytest.mark.parametrize("choice", ["on", "off"])
def test_mail_says_the_persons_choice_and_whether_a_notice_waits(
    client, fake, conn, monkeypatch, choice
):
    monkeypatch.setattr(catalog_api, "load_mailer", lambda *_a: object())
    insert_settings(conn, base_url="https://watch.example.org")
    conn.execute(
        "UPDATE admin_users SET email = 'mia@example.com', notify_ready = ? WHERE username = 'mia'",
        (int(choice == "on"),),
    )
    fake.add_title(SHOW, frozenset({2}))
    assert (_now(client, "tmdb-tv-601", "mia")["mailed"],) == (False,)
    # A season asked for by itself has a notice of its own.
    insert_download_notification(
        conn, title="Harbour Lights", tmdb_id=601, username="mia", email="mia@example.com",
        season_number=2, media_type="tv", service="sonarr", notified=0,
    )  # fmt: skip

    mias = _now(client, "tmdb-tv-601", "mia")

    assert (mias["mail"], mias["mailed"]) == (choice, True)
    assert (_film(client)["mail"], _film(client)["mailed"]) == ("none", False)


@pytest.mark.parametrize("season", [1, 2])
def test_the_mail_of_a_season_that_only_waits_for_plex_is_said_to_come(
    client, fake, conn, monkeypatch, season
):
    monkeypatch.setattr(catalog_api, "load_mailer", lambda *_a: object())
    conn.execute("UPDATE admin_users SET email = 'mia@example.com' WHERE username = 'mia'")
    fake.add_title(SHOW, frozenset({1}))
    fake.finish(_grab(fake, SHOW, "s1", *[(1, n) for n in (1, 2, 3, 4)]))
    insert_download_notification(
        conn, title="Harbour Lights", tmdb_id=601, username="mia", email="mia@example.com",
        season_number=season, media_type="tv", service="sonarr", notified=0,
    )  # fmt: skip

    assert _now(client, "tmdb-tv-601", "mia")["mailed"] is (season == 1)


def test_a_show_numbered_by_the_year_here_lists_none_of_tmdbs_seasons_beside_its_own(
    client, fake, conn, monkeypatch
):
    fake.know_show(777, "The Late Desk", tvdb_id=8777, seasons={2025: [PAST], 2026: [PAST]})
    fake.add_title(TitleKey("tv", 777), frozenset({2025, 2026}))
    listed = [{"number": n, "episode_count": 100, "air_date": "2020-01-05"} for n in (0, 1, 2)]
    told = {"title": "The Late Desk", "tmdb_seasons": listed}
    monkeypatch.setattr(title_now.catalog, "held_details", lambda *_a: told)

    assert list(_seasons(client, "mia", ref="tmdb-tv-777")) == [0, 2025, 2026]


def test_a_ref_that_is_not_there_is_404_and_a_person_who_asks_too_often_is_429(
    client, fake, monkeypatch
):
    for ref in ("movie-4", "show-4", "pick-4", "rec-4", "nonsense"):
        assert client("alex").get(f"/api/watch/title/{ref}/now").status_code == 404, ref
    monkeypatch.setattr(title_now, "_NOW_LIMITER", RateLimiter(1, 60, key="actor"))
    _film(client)

    assert client("alex").get("/api/watch/title/tmdb-movie-501/now").status_code == 429


@pytest.mark.parametrize("who", ["alex", "mia"])
def test_the_title_and_its_preview_come_with_the_same_now(client, fake, conn, monkeypatch, who):
    _mixed(fake)
    monkeypatch.setattr(
        catalog,
        "details",
        lambda _c, kind, i, **_k: {
            **catalog.tmdb_fields({}, kind), **HELD[kind, i],
        },
    )  # fmt: skip
    monkeypatch.setattr(TmdbClient, "from_db", lambda *_a, **_k: object())

    polled = _now(client, "tmdb-tv-601", who)

    assert client(who).get("/api/watch/title/tmdb-tv-601").json()["now"] == polled
    assert client(who).get("/api/watch/preview/tmdb-tv-601").json()["now"] == polled


# --- episodes not there, and one by its name ----------------------------------------------------


def test_a_season_names_the_episodes_that_are_not_there_and_where_each_stands(client, fake):
    fake.add_title(SHOW, frozenset({3}))
    fake.progress(_grab(fake, SHOW, "s3e2", (3, 2)), 100)

    def missing(who: str) -> list[dict]:
        resp = client(who).get("/api/watch/title/tmdb-tv-601/season/3")
        assert resp.json()["episodes"] == []
        return resp.json()["missing"]

    assert missing("mia") == [
        {"number": 1, "title": "", "day": "2024-01-01", "state": "looking"},
        {"number": 2, "title": "Low Water", "day": "2024-01-01", "state": "moving"},
        {"number": 3, "title": "", "day": SOON.isoformat(), "state": "later"},
    ]
    assert [e["wanted"] for e in missing("alex")] == [True, True, True]

    fake.set_episodes_wanted(SHOW, frozenset({EpisodeRef(3, 1)}), False)

    first = missing("alex")[0]
    assert (first["state"], first["wanted"]) == ("stopped", False)


def test_a_season_nobody_asked_for_lists_what_tmdb_says_and_offers_no_switch(
    client, fake, monkeypatch
):
    told = {
        "10": {"title": "Low Water", "aired": SOON.isoformat()},
        "9": {"title": "The Long Tide", "aired": "2024-01-01"},
    }
    monkeypatch.setattr(TmdbClient, "from_db", lambda *_a, **_k: object())
    monkeypatch.setattr(catalog, "season", lambda *_a, **_k: {"episodes": told})

    listed = client("alex").get("/api/watch/title/tmdb-tv-601/season/1").json()["missing"]

    assert listed == [
        {"number": 9, "title": "The Long Tide", "day": "2024-01-01", "state": "stopped"},
        {"number": 10, "title": "Low Water", "day": SOON.isoformat(), "state": "later"},
    ]


def _missing(client) -> list[dict]:
    return client("mia").get("/api/watch/title/tmdb-tv-601/season/1").json()["missing"]


def _episode_states(client) -> list[str]:
    return [e["state"] for e in _missing(client)]


@pytest.mark.parametrize(
    ("why", "state", "words"),
    [
        ("plex", "unset", "Plex isn’t set up"),
        ("disk", "away", "Disk isn’t connected"),
        ("file", "lost", "File can’t be found"),
        ("listing", "unlisted", "Not listed yet"),
        ("new", "landed", None),
    ],
)
def test_a_held_episode_waits_to_be_listed_only_where_it_has_just_arrived(
    client, fake, conn, tmp_path, why, state, words
):
    fake._roots["tv"] = str(tmp_path / "shows")
    if why != "new":
        fake.advance(timedelta(days=-2))
    _engine_show(conn, fake)
    if why in ("disk", "file", "listing"):
        insert_settings(conn, plex_url="http://plex.example:32400", plex_token="token")
    if why == "listing":
        for file in fake.files_of(SHOW, 1):
            Path(file.path).parent.mkdir(parents=True, exist_ok=True)
            Path(file.path).write_bytes(b"episode")
    if why == "file":
        (tmp_path / "shows" / "other").mkdir(parents=True)
        conn.execute("UPDATE engine_root_folders SET path = ?", (str(tmp_path / "shows"),))
        conn.commit()

    assert [(e["state"], e.get("why")) for e in _missing(client)] == [(state, words)] * 4


def test_a_held_episode_plex_files_under_another_show_says_so(client, fake, conn):
    fake.advance(timedelta(days=-2))
    _engine_show(conn, fake)
    _plex_takes_the_episode_for_another(conn)
    # The fake's path of the first episode is made the one the rows record.
    files = fake._tracked(SHOW).files
    slot = next(s for s, f in files.items() if EpisodeRef(1, 1) in f.episodes)
    files[slot] = replace(files[slot], path=EPISODE_FILE)

    assert _episode_states(client) == ["misfiled", "unset", "unset", "unset"]


def test_an_episode_that_waits_for_a_check_is_not_said_to_be_looked_for(client, fake, monkeypatch):
    _mixed(fake)
    states, episodes = fake.states, fake.episodes

    def held(keys):
        found = states(keys)
        seasons = tuple(replace(s, held=int(s.number == 1)) for s in found[SHOW].seasons)
        return {SHOW: replace(found[SHOW], seasons=seasons)}

    def listed(key, season=None):
        extra = EpisodeState(EpisodeRef(1, 5), "", PAST, True, False, False, held=True)
        return (*episodes(key, season), extra)

    monkeypatch.setattr(fake, "states", held)
    monkeypatch.setattr(fake, "episodes", listed)

    assert _seasons(client)[1]["checks"] == 1
    season = client("alex").get("/api/watch/title/tmdb-tv-601/season/1").json()
    assert [(m["number"], m["state"]) for m in season["missing"]][-1] == (5, "check")


def test_an_episode_is_found_by_three_letters_of_its_name(client, fake):
    fake.add_title(SHOW, frozenset({1}))

    def find(q: str, ref: str = "tmdb-tv-601") -> list[dict]:
        resp = client("mia").get(f"/api/watch/title/{ref}/find", params={"q": q})
        return resp.json()["items"]

    assert find("TID") == [{"season": 2, "episode": 1, "title": "The Long Tide"}]
    assert (find("ti"), find("zzz"), find("tide", "tmdb-movie-501")) == ([], [], [])


def test_a_search_for_an_episode_is_limited(client, fake, monkeypatch):
    monkeypatch.setattr(title_now, "_FIND_LIMITER", RateLimiter(1, 60, key="actor"))
    url = "/api/watch/title/tmdb-tv-601/find?q=tide"

    assert [client("mia").get(url).status_code for _ in range(2)] == [200, 429]


# --- a file the engine holds, that Plex has under no title of its own, or another's -------------

FILM_FILE = "/films/Quarry (2024)/Quarry.mkv"
EPISODE_FILE = "/tv/Harbour Lights/Season 1/one.mkv"


def _engine_film(conn, fake) -> None:
    """The engine holds the film's file, fetched just now."""
    stamp = NOW.isoformat()
    root = store.add_root_folder(conn, "movie", "/films", stamp)
    film = store.add_movie(
        conn, tmdb_id=FILM.tmdb_id, title="Quarry", now=stamp, year=2024, root_folder_id=root,
        path="Quarry (2024)",
    )  # fmt: skip
    store.add_movie_file(conn, film, "Quarry.mkv", stamp)
    conn.commit()
    fake.add_title(FILM)
    fake.finish(_grab(fake, FILM, "a"))


def _engine_show(conn, fake) -> None:
    stamp = NOW.isoformat()
    root = store.add_root_folder(conn, "tv", "/tv", stamp)
    show = store.add_series(
        conn, tmdb_id=SHOW.tmdb_id, tvdb_id=9601, title="Harbour Lights", now=stamp, year=2024,
        root_folder_id=root, path="Harbour Lights",
    )  # fmt: skip
    store.add_episode_file(conn, store.add_episode(conn, show, 1, 1), "Season 1/one.mkv", stamp)
    conn.commit()
    fake.add_title(SHOW, frozenset({1}))
    fake.finish(_grab(fake, SHOW, "s1", *[(1, n) for n in (1, 2, 3, 4)]))


def _plex_lists_film(conn, tmdb_id: int, key: str = "300") -> None:
    """Plex lists the film's file as the film of *tmdb_id*, of the same name and year."""
    upsert_media_item(
        conn,
        item={
            "plex_rating_key": key, "title": "Quarry", "year": 2024, "tmdb_id": tmdb_id,
            "file_path": FILM_FILE, "tracked_files": [{"path": FILM_FILE, "size": 1}],
        },
        library_id="1", media_type="movie", import_date=NOW.isoformat(),
    )  # fmt: skip
    conn.commit()


def test_a_film_plex_takes_for_another_says_so_until_plex_is_put_right(client, fake, conn):
    _engine_film(conn, fake)
    _plex_lists_film(conn, 999)

    admin, viewer = _film(client), _film(client, "mia")

    assert admin["library_ref"] is None
    assert admin["plex"] == {
        "note": "It’s here, but Plex has it filed as another title of that name, so it can’t be"
        " played.",
        "badge": "Can’t play yet",
    }
    assert viewer["plex"] == {
        "note": "It’s here, but it can’t be played just now.",
        "badge": "Can’t play yet",
    }

    _plex_lists_film(conn, FILM.tmdb_id)
    catalog.clear_library_index()
    titles.forget_built()

    put_right = _film(client)
    assert put_right["library_ref"] == "movie-300"
    assert put_right["plex"] is None


def test_the_downloads_list_says_what_the_page_does_of_a_film_plex_takes_for_another(
    client, fake, conn
):
    _engine_film(conn, fake)
    _ask(conn, "mia", FILM)
    before = (NOW - timedelta(days=1)).isoformat()
    conn.execute("UPDATE user_download_requests SET requested_at = ?", (before,))
    _plex_lists_film(conn, 999)

    [asked] = titles.answer(conn, KEY, "alex", admin=True)["items"]
    [seen] = titles.answer(conn, KEY, "mia", admin=False)["items"]

    assert (asked["group"], asked["state"], asked["told"]) == (
        "way", "needs_attention", "misfiled",
    )  # fmt: skip
    assert asked["percent"] is None
    assert "why" not in seen and (seen["group"], seen["told"]) == ("way", "misfiled")
    # It is here: there is no request to take back, and its mail is still to come.
    assert seen["can"] == [] and seen["arriving"]
    for person in ("alex", "mia"):
        assert _film(client, person)["item"] is None, "the page says it once"
    linked = engine_status(conn, fake, FILM, None, secret_key=KEY)
    assert (linked["state"], linked["told"], linked["attention"]) == (
        "needs_attention", "misfiled", "",
    )  # fmt: skip

    _plex_lists_film(conn, FILM.tmdb_id)
    catalog.clear_library_index()
    titles.forget_built()
    [put_right] = titles.answer(conn, KEY, "alex", admin=True)["items"]
    assert put_right["state"] == "ready"


def test_the_page_that_plays_another_films_file_tells_an_admin_alone(client, fake, conn):
    _engine_film(conn, fake)
    _plex_lists_film(conn, 999)

    note = _now(client, "movie-300")["plex"]["note"]

    assert note == "Plex plays the file of Quarry (2024) here."
    # It plays, so nothing calls for anyone on its cards.
    assert "badge" not in _now(client, "movie-300")["plex"]
    assert _now(client, "movie-300", "mia")["plex"] is None


def test_a_show_that_plays_says_nothing_of_one_episode_that_is_another_shows(client, fake, conn):
    _engine_show(conn, fake)
    episode = "/tv/Harbour Lights/Season 1/one.mkv"
    upsert_media_item(
        conn,
        item={
            "plex_rating_key": "901", "show_rating_key": "900", "title": "Season 1",
            "show_title": "Other Lights", "season_number": 1, "year": 2019, "tmdb_id": 999,
            "file_path": episode, "tracked_files": [{"path": episode, "size": 1}],
        },
        library_id="2", media_type="tv_season", import_date=NOW.isoformat(),
    )  # fmt: skip
    conn.execute("UPDATE settings SET value = '[\"1\", \"2\"]' WHERE key = 'plex_libraries'")
    conn.commit()

    now = _now(client, "show-900")

    assert now["library_ref"] == "show-900"
    assert now["plex"] is None


def test_a_film_that_has_just_arrived_is_not_warned_about(client, fake, conn):
    _engine_film(conn, fake)

    now = _film(client)

    assert now["item"]["arriving"] is True
    assert now["plex"] is None


def _on_disk(conn, fake, tmp_path) -> Path:
    """The engine's film with its file really there, a day and more after it came."""
    fake._roots["movie"] = str(tmp_path / "films")
    fake.advance(timedelta(days=-2))
    _engine_film(conn, fake)
    file = Path(fake.files_of(FILM)[0].path)
    file.parent.mkdir(parents=True)
    file.write_bytes(b"film")
    return file


def test_a_file_plex_has_still_not_listed_a_day_on_is_waited_for(client, fake, conn, tmp_path):
    _on_disk(conn, fake, tmp_path)
    insert_settings(conn, plex_url="http://plex.example:32400", plex_token="token")

    admin, viewer = _film(client), _film(client, "mia")

    assert admin["item"] is None
    assert admin["plex"]["note"] == "It’s in place, and waits for Plex to list it."
    assert viewer["plex"]["badge"] == "Not listed yet"
    assert "Plex" not in viewer["plex"]["note"]


@pytest.mark.parametrize(
    ("why", "said", "short"),
    [
        ("plex", "Plex isn’t set up", "Plex isn’t set up"),
        ("disk", "disk this title is on isn’t connected", "Disk isn’t connected"),
        ("file", "file can’t be found", "File can’t be found"),
    ],
)
def test_a_held_film_that_cannot_play_says_why_on_its_page_and_its_card(
    client, fake, conn, tmp_path, why, said, short
):
    file = _on_disk(conn, fake, tmp_path)
    if why != "plex":
        file.unlink()
        insert_settings(conn, plex_url="http://plex.example:32400", plex_token="token")
    if why == "file":
        conn.execute("UPDATE engine_root_folders SET path = ?", (str(tmp_path / "films"),))
        conn.commit()

    viewer = _film(client, "mia")

    assert said in viewer["plex"]["note"]
    assert viewer["plex"]["badge"] == short
    assert catalog.download_view().says("movie", FILM.tmdb_id)["text"] == short


def test_a_held_show_that_cannot_play_says_why_and_offers_only_the_seasons_it_lacks(
    client, fake, conn
):
    # A day and more after it came, so that it is no longer on its way.
    fake.advance(timedelta(days=-2))
    _engine_show(conn, fake)

    now = _now(client, "tmdb-tv-601")

    assert "Plex isn’t set up" in now["plex"]["note"]
    askable = {s["number"] for s in now["seasons"] if s["askable"]}
    assert 1 not in askable
    assert 2 in askable


def test_a_film_with_no_file_has_nothing_to_say_of_plex(client, fake):
    fake.add_title(FILM)

    assert _film(client)["plex"] is None


def _plex_takes_the_episode_for_another(conn) -> None:
    upsert_media_item(
        conn,
        item={
            "plex_rating_key": "200", "title": "Season 1", "show_title": "Harbour Lights",
            "season_number": 1, "show_rating_key": "2000", "year": 2024, "tmdb_id": 888,
            "tvdb_id": 9888, "file_path": EPISODE_FILE.rsplit("/", 1)[0],
            "tracked_files": [{"path": EPISODE_FILE, "size": 1}],
        },
        library_id="1", media_type="tv", import_date=NOW.isoformat(),
    )  # fmt: skip
    conn.commit()


def test_a_show_plex_takes_for_another_says_so_on_its_own_page(client, fake, conn):
    _engine_show(conn, fake)
    _plex_takes_the_episode_for_another(conn)

    ours = _now(client, "tmdb-tv-601")
    theirs = _now(client, "show-2000")

    assert "Plex has it filed as another title of that name" in ours["plex"]["note"]
    assert "Plex" not in _now(client, "tmdb-tv-601", "mia")["plex"]["note"]
    # The page it is filed on plays, so the one wrong episode is not said of the whole show.
    assert theirs["plex"] is None


def test_a_disk_that_gives_no_answer_is_not_said_to_have_lost_the_file(
    client, fake, conn, tmp_path, monkeypatch
):
    _on_disk(conn, fake, tmp_path)
    insert_settings(conn, plex_url="http://plex.example:32400", plex_token="token")
    monkeypatch.setattr(on_disk, "look_at_all", lambda *_a, **_k: {})

    viewer = _film(client, "mia")

    assert viewer["plex"] == {
        "note": "It’s here, but its disk hasn’t answered yet, so it can’t be played just now.",
        "badge": "Can’t play yet",
    }
