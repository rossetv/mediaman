"""Letting one missing title through the setting that keeps it out, and taking that back."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.downloads import titles
from mediaman.domain.engine import config_store, current
from mediaman.domain.engine.api import TitleKey
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.engine.search import turned_down
from mediaman.platform.db import get_db
from mediaman.shared.time import now_utc
from mediaman.web.routes.settings import router

ALLOW = "/api/engine/turned-down/allow"
UNDO = "/api/engine/turned-down/undo"


@pytest.fixture
def searched():
    return []


@pytest.fixture
def api(app_factory, authed_client, conn, monkeypatch, searched):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    runner = SimpleNamespace(problems=list, waited_for=frozenset, press=searched.append)
    parts = RuntimeParts(
        mode="on", connect=get_db, runner=runner,  # type: ignore[arg-type]
        grabber=None, watcher=None, workers=None, client_for=lambda: None, mapper=PathMapper([]),
        slots={},
    )  # fmt: skip
    monkeypatch.setattr(current, "_published", [LiveEngine(parts, clock=now_utc)])
    titles.reset()
    yield authed_client(app_factory(router, conn=conn), conn)
    titles.reset()


def _rules(conn, name, **columns) -> int:
    values = {
        "name": name, "kind": "movie", "min_quality": "HDTV-720p",
        "cutoff_quality": "WEBDL-1080p", "max_quality": "Bluray-1080p", **columns,
    }  # fmt: skip
    return int(
        conn.execute(
            f"INSERT INTO engine_quality_profiles ({', '.join(values)})"
            f" VALUES ({', '.join('?' * len(values))})",
            tuple(values.values()),
        ).lastrowid
    )


@pytest.fixture
def library(conn):
    """A film library "1" with plain rules; their id."""
    profile = _rules(conn, "Example")
    conn.execute(
        "INSERT INTO engine_library_settings (plex_library_id, kind, profile_id)"
        " VALUES ('1', 'movie', ?)",
        (profile,),
    )
    return profile


def _film(conn, quality="WEBDL-2160p", *, number=1, dv=False, name="", **fields) -> int:
    now = now_utc()
    film = store.add_movie(
        conn, tmdb_id=number, title=f"Film {number}", now=now.isoformat(), plex_library_id="1",
        **fields,
    )  # fmt: skip
    conn.execute(
        "INSERT INTO turned_down VALUES ('movie', ?, -1, -1, ?, ?, 1, 100, ?, '[]', ?)",
        (film, quality, name or f"Example.{quality}-GRP", int(dv), now.isoformat()),
    )
    conn.commit()
    return film


def _stored(conn):
    """Every stored set of rules, and what each film points at."""
    return (
        config_store.list_profiles(conn),
        [
            tuple(r)
            for r in conn.execute(
                "SELECT id, profile_id, profile_overrides FROM engine_movies ORDER BY id"
            )
        ],
    )


def _press(api, rule="hi", quality="WEBDL-2160p", ref="tmdb-movie-1", words=()):
    body = {"ref": ref, "rule": rule, "quality": quality, "words": list(words)}
    return api.post(ALLOW, json=body)


def _copy(conn, film, quality, *, season=-1):
    conn.execute(
        "INSERT INTO turned_down VALUES ('movie', ?, ?, -1, ?, ?, 1, 100, 0, '[]', ?)",
        (film, season, quality, f"Example.{quality}-GRP", now_utc().isoformat()),
    )
    conn.commit()


def _own(conn, film) -> dict:
    row = conn.execute("SELECT profile_id FROM engine_movies WHERE id = ?", (film,)).fetchone()
    profile = config_store.get_profile(conn, row["profile_id"])
    assert profile is not None
    return profile


def _moved(before: dict, after: dict) -> dict:
    return {
        k: after[k] for k in after if after[k] != before[k] and k not in ("id", "name", "page_made")
    }


def test_the_press_moves_one_bound_for_that_title_alone_and_looks_at_once(
    api, conn, library, searched
):
    film, other = _film(conn), _film(conn, number=2)
    plain = config_store.get_profile(conn, library)

    answer = _press(api).json()

    assert (answer["ok"], answer["title"], answer["looking"]) == (True, "Film 1", True)
    assert _moved(plain, _own(conn, film)) == {"max_quality": "Bluray-2160p"}
    assert config_store.get_profile(conn, library) == plain
    assert (
        conn.execute("SELECT profile_id FROM engine_movies WHERE id = ?", (other,)).fetchone()[0]
        is None
    )
    assert [u.title_id for u in searched] == [film]


def test_of_two_copies_too_high_the_smallest_step_up_is_offered(api, conn, library):
    film = _film(conn)
    _copy(conn, film, "Remux-2160p")

    assert _press(api).json()["ok"] is True

    assert _own(conn, film)["max_quality"] == "Bluray-2160p"


def test_once_a_copy_can_be_taken_the_bigger_one_is_not_asked_for(api, conn, library):
    film = _film(conn)
    _copy(conn, film, "Remux-2160p")
    _press(api)
    stored = _stored(conn)

    again = _press(api, quality="Remux-2160p")

    assert again.json()["message"] == "Film 1 is allowed already."
    assert _stored(conn) == stored
    assert turned_down.kept_out(conn, now_utc())["items"] == []


def test_a_second_press_changes_nothing_and_says_so(api, conn, library, searched):
    _film(conn)
    _press(api)
    stored = _stored(conn)

    second = _press(api)

    assert (second.status_code, second.json()["message"]) == (409, "Film 1 is allowed already.")
    assert _stored(conn) == stored
    assert len(searched) == 1


def test_undo_puts_back_exactly_what_a_title_with_shared_rules_had(api, conn, library):
    shared = _rules(conn, "Shared", min_quality="WEBDL-720p")
    overrides = '{"refused_terms": ["cam"], "dolby_vision_allowed": false}'
    film = _film(conn, profile_id=shared)
    _film(conn, number=2, profile_id=shared)
    conn.execute("UPDATE engine_movies SET profile_overrides = ? WHERE id = ?", (overrides, film))
    conn.commit()
    before = _stored(conn)

    undo = _press(api).json()["undo"]
    assert _moved(config_store.get_profile(conn, shared), _own(conn, film)) == {
        "max_quality": "Bluray-2160p"
    }
    assert api.post(UNDO, json=undo).json()["ok"] is True

    assert _stored(conn) == before


def test_a_title_s_own_refusal_of_dolby_vision_is_lifted_and_comes_back(api, conn, library):
    film = _film(conn, "WEBDL-1080p", dv=True)
    conn.execute("UPDATE engine_movies SET profile_overrides = '{\"dolby_vision_allowed\": false}'")
    conn.commit()
    before = _stored(conn)

    undo = _press(api, "dv", "WEBDL-1080p").json()["undo"]

    [(_, _, overrides)] = _stored(conn)[1]
    assert overrides is None and _own(conn, film)["dolby_vision_allowed"]
    api.post(UNDO, json=undo)
    assert _stored(conn) == before


def test_every_refused_word_in_the_copy_s_name_is_let_through_and_no_other(api, conn, library):
    conn.execute(
        """UPDATE engine_quality_profiles SET refused_terms = '["hindi", "x265", "dubbed"]'"""
    )
    film = _film(conn, "WEBDL-1080p", name="Example.hindi.dubbed-GRP")

    answer = _press(api, "terms", "WEBDL-1080p", words=["hindi", "dubbed"]).json()

    assert answer["ok"] is True
    assert _own(conn, film)["refused_terms"] == ["x265"]


@pytest.mark.parametrize(
    ("quality", "dv", "words"),
    [
        ("CAM", False, "Lowest keeps Film 1 out now."),
        ("WEBDL-2160p", True, "Highest and Dolby Vision keep Film 1 out now."),
    ],
)
def test_a_title_no_one_setting_lets_in_is_told_what_keeps_it_out(
    api, conn, library, quality, dv, words
):
    _film(conn, quality, dv=dv)
    conn.execute("UPDATE engine_quality_profiles SET dolby_vision_allowed = 0")
    conn.commit()

    answer = _press(api, quality=quality)

    assert (answer.status_code, answer.json()["message"]) == (409, words)


@pytest.mark.parametrize(("state", "coming"), [("downloading", True), (None, False)])
def test_undo_says_whether_a_copy_started_meanwhile(api, conn, library, state, coming):
    film = _film(conn)
    _grab(conn, film, "imported")  # one from before the press
    undo = _press(api).json()["undo"]
    if state:
        _grab(conn, film, state)

    answer = api.post(UNDO, json=undo).json()
    assert (answer["coming"], answer["here"]) == (coming, False)


@pytest.mark.parametrize("kind", ["movie", "tv"])
def test_undo_says_whether_what_came_meanwhile_is_still_here(api, conn, library, kind):
    """Deleted since, by hand or to make room, the copy neither comes nor stays."""
    film, key = _film(conn), TitleKey("movie", 1)
    undo = _press(api).json()["undo"]
    grab = _grab(conn, film, "imported")
    now = now_utc().isoformat()
    if kind == "movie":
        store.add_movie_file(conn, film, "a.mkv", now, imported_from_grab_id=grab)
    else:
        key = TitleKey("tv", 2)
        show = store.add_series(conn, tmdb_id=2, title="Show 2", now=now, plex_library_id="1")
        episode = store.add_episode(conn, show, 1, 1)
        conn.execute("UPDATE engine_grabs SET kind = 'tv', title_id = ?", (show,))
        store.add_episode_file(conn, episode, "a.mkv", now, imported_from_grab_id=grab)
        made = undo["made"]
        store.set_title_profile(conn, "series", show, made, None)
        undo = {**undo, "ref": "tmdb-tv-2"}
    conn.commit()

    def answer(deleted):
        if deleted:
            current.engine().forget_files(key)
        said = api.post(UNDO, json=undo).json()
        return said["coming"], said["here"]

    assert answer(deleted=False) == (True, True)
    # The press is let through once more, to be taken back once the file has gone.
    table, title = ("movie", film) if kind == "movie" else ("series", show)
    undo["made"] = _rules(conn, "Once more")
    store.set_title_profile(conn, table, title, undo["made"], None)
    conn.commit()
    assert answer(deleted=True) == (False, False)


def _grab(conn, film, state):
    now = now_utc().isoformat()
    grab = conn.execute(
        "INSERT INTO engine_grabs (tracking_id, kind, title_id, release_title, origin, state,"
        " state_since, created_at, updated_at) VALUES (?, 'movie', ?, 'r', 'wanted', ?, ?, ?, ?)",
        (f"t{conn.total_changes}", film, state, now, now, now),
    ).lastrowid
    conn.execute(
        "INSERT INTO engine_grab_items (grab_id, movie_id, active) VALUES (?, ?, ?)",
        (grab, film, int(state != "imported")),
    )
    conn.commit()
    return grab


def test_undo_is_refused_once_the_title_was_changed_again(api, conn, library):
    film = _film(conn)
    undo = _press(api).json()["undo"]
    conn.execute("UPDATE engine_movies SET profile_id = ? WHERE id = ?", (library, film))
    conn.commit()
    stored = _stored(conn)

    answer = api.post(UNDO, json=undo)

    assert answer.status_code == 409 and "changed since" in answer.json()["message"]
    assert _stored(conn) == stored


@pytest.mark.parametrize(
    ("since", "ref", "status", "words"),
    [
        ("", "tmdb-movie-7", 404, "That title is gone."),
        (
            "UPDATE engine_movies SET monitored = 0",
            "tmdb-movie-1",
            409,
            "Film 1 isn’t missing any more.",
        ),
        (
            "UPDATE turned_down SET quality = 'Remux-2160p', release_title = 'Example.Remux-G'",
            "tmdb-movie-1",
            409,
            "Something else keeps Film 1 out now.",
        ),
    ],
)
def test_a_press_that_no_longer_fits_stores_nothing(
    api, conn, library, searched, since, ref, status, words
):
    _film(conn)
    if since:
        conn.execute(since)
        conn.commit()
    stored = _stored(conn)

    answer = _press(api, ref=ref)

    assert (answer.status_code, answer.json()["message"]) == (status, words)
    assert _stored(conn) == stored and searched == []


def test_with_downloads_switched_off_the_press_says_so(api, conn, library, monkeypatch):
    _film(conn)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    stored = _stored(conn)

    answer = _press(api)

    assert (answer.status_code, answer.json()["message"]) == (503, "Downloads are switched off.")
    assert _stored(conn) == stored


@pytest.mark.parametrize("path", [ALLOW, UNDO])
def test_a_visitor_without_a_session_is_refused(app_factory, conn, monkeypatch, path):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")

    assert TestClient(app_factory(router, conn=conn)).post(path, json={}).status_code == 401
