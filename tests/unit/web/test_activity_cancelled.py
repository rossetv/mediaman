"""Activity says what was cancelled and by whom: an admin of every press, a person only of their
own request that an admin ended. By the presses of the pages."""

# ruff: noqa: F811 - the fixtures shared from test_downloads_presses are taken as arguments

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.downloads import requested
from mediaman.domain.engine.api import EpisodeRef
from mediaman.domain.media_actions import jobs
from mediaman.shared.audit import log_audit
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes import downloads_act, history
from mediaman.web.routes.watch import manage_api
from tests.unit.web.test_downloads_presses import (  # noqa: F401 - fixtures
    FILM,
    SHOW,
    _downloading,
    _press,
    _release,
    fake,
)

TEMPLATES = Jinja2Templates(
    directory=str(Path(__file__).parents[3] / "src" / "mediaman" / "web" / "templates")
)


@pytest.fixture
def page(app_factory, conn):
    conn.executemany(
        "INSERT INTO admin_users (username, password_hash, role, created_at)"
        " VALUES (?, 'x', ?, '2026-01-01')",
        [("alex", "admin"), ("sam", "viewer"), ("maya", "viewer")],
    )
    conn.commit()
    app = app_factory(
        downloads_act.router,
        manage_api.router,
        history.router,
        conn=conn,
        state_extras={"templates": TEMPLATES},
    )

    def signed_in(name: str) -> TestClient:
        made = TestClient(app)
        made.cookies.set(HOST_SESSION_COOKIE, create_session(conn, name))
        return made

    return signed_in


def _asked(conn, name: str, *, film: bool = True, seasons=None, started: bool = True) -> None:
    """What an ask of the pages writes: its line in the log, and the request, which *started*
    what it asked for where nobody wanted that yet."""
    key, title = (FILM, "Ember Coast") if film else (SHOW, "Salt Road")
    with conn:
        log_audit(conn, title, "downloaded", f"Added '{title}' by {name}", actor=name)
    requested.record(
        conn,
        name,
        key.kind,
        key.tmdb_id,
        now_utc(),
        started=started,
        seasons=seasons,
        asked_for=seasons,
    )


def _told(page, name: str) -> list[str]:
    """Each line of *name*'s Activity in short, with what stands under it."""
    said = page(name).get("/api/history")
    assert said.status_code == 200
    rows = []
    for item in said.json()["items"]:
        if item["is_security"]:
            continue
        if "before" in item:
            words = f"{item['before']} {item['title']} {item['after']}"
        else:
            deed = {"downloaded": "asked for", "download cancelled": "cancelled"}
            label = item["action_label"]
            words = f"{item['who']['name']} {deed.get(label, label)} {item['line_title']}"
        under = "" if item["summary"] == "Added to downloads" else item["summary"]
        rows.append(" | ".join(p for p in (" ".join(words.split()), under) if p))
    return sorted(rows)


def _stop(page, conn) -> None:
    assert _press(page("alex"), "movie-501", "stop").status_code == 200


def _switch_off(page, conn) -> None:
    said = page("alex").post("/api/watch/manage/tmdb-movie-501/wanted", json={"wanted": False})
    assert said.status_code == 200


def _assistant(page, conn) -> None:
    (row,) = jobs.queue(conn, "0" * 64, user="alex", role="admin")["items"]
    jobs.cancel(conn, "0" * 64, str(row["job_ref"]), user="alex", role="admin", via="Claude")


@pytest.mark.parametrize("cancel", [_stop, _switch_off, _assistant])
def test_every_way_of_cancelling_is_told_to_the_admin_and_to_who_asked(fake, page, conn, cancel):
    # Long enough looked for to be the assistant's to cancel.
    fake.advance(-timedelta(hours=11))
    fake.add_title(FILM)
    _asked(conn, "sam")

    cancel(page, conn)

    assert _told(page, "alex") == ["alex cancelled Ember Coast", "sam asked for Ember Coast"]
    assert _told(page, "sam") == [
        "alex cancelled your request for Ember Coast",
        "sam asked for Ember Coast",
    ]
    assert _told(page, "maya") == []


def test_one_s_own_take_back_reads_as_their_own_cancel_to_them_and_to_the_admin(fake, page, conn):
    fake.add_title(FILM)
    _asked(conn, "sam")

    assert _press(page("sam"), "movie-501", "forget").status_code == 200

    both = ["sam asked for Ember Coast", "sam cancelled Ember Coast"]
    assert _told(page, "sam") == _told(page, "alex") == both


def test_an_ask_made_anew_after_a_take_back_is_told(fake, page, conn):
    fake.add_title(FILM)
    requested.record(conn, "sam", "movie", 501, now_utc())
    assert _press(page("sam"), "movie-501", "forget").status_code == 200
    fake.set_wanted(FILM, True)

    _asked(conn, "sam")

    assert _told(page, "sam") == ["sam asked for Ember Coast"]


def test_an_admin_taking_back_their_own_ask_cancels_nobody_else_s(fake, page, conn):
    fake.add_title(FILM)
    _asked(conn, "alex")
    _asked(conn, "sam")

    assert _press(page("alex"), "movie-501", "forget").status_code == 200

    assert _told(page, "sam") == ["sam asked for Ember Coast"]


def test_a_season_is_named_and_one_who_asked_for_another_hears_nothing(fake, page, conn):
    fake.add_title(SHOW)
    _asked(conn, "sam", film=False, seasons=frozenset({2}))
    _asked(conn, "maya", film=False, seasons=frozenset({1}))

    assert _press(page("alex"), "tv-601", "stop", seasons=[2]).status_code == 200

    assert "alex cancelled Salt Road | Season 2" in _told(page, "alex")
    assert _told(page, "sam") == [
        "alex cancelled your request for Salt Road | Season 2",
        "sam asked for Salt Road",
    ]
    assert _told(page, "maya") == ["maya asked for Salt Road"]


def test_a_whole_show_cancelled_at_once_names_no_season_to_who_asked_for_all(fake, page, conn):
    fake.add_title(SHOW)
    _asked(conn, "sam", film=False)

    assert _press(page("alex"), "tv-601", "stop", seasons=[1, 2]).status_code == 200

    assert "alex cancelled your request for Salt Road | Seasons 1 and 2" in _told(page, "sam")


def test_nobody_is_told_of_a_request_that_had_all_come_in(fake, page, conn):
    fake.add_title(SHOW, frozenset({1}))
    fake.finish(_downloading(fake, _release(SHOW, "one", EpisodeRef(1, 1), EpisodeRef(1, 2))))
    _asked(conn, "sam", film=False, seasons=frozenset({1}))

    said = page("alex").post(
        "/api/watch/manage/tmdb-tv-601/wanted", json={"wanted": False, "season": 1}
    )

    assert said.status_code == 200
    assert _told(page, "sam") == ["sam asked for Salt Road"]
    assert _told(page, "alex") == ["sam asked for Salt Road"]


def test_a_better_copy_stopped_is_no_cancel_of_anybody_s_request(fake, page, conn):
    fake.add_title(FILM)
    fake.finish(_downloading(fake, _release(FILM, "first")))
    _asked(conn, "sam")
    copy = _release(FILM, "better")
    fake.offer(copy)
    fake._start(copy, replace_existing=True)

    assert _press(page("alex"), "movie-501:better:copy", "stop").status_code == 200

    assert _told(page, "sam") == ["sam asked for Ember Coast"]
    assert "alex cancelled a new copy of Ember Coast" in _told(page, "alex")


def test_an_undo_takes_the_cancelled_line_away_and_a_later_cancel_is_told(fake, page, conn):
    fake.add_title(FILM)
    _asked(conn, "sam")
    _stop(page, conn)

    undone = page("alex").post("/api/watch/manage/tmdb-movie-501/wanted", json={"wanted": True})

    assert undone.status_code == 200
    assert _told(page, "sam") == ["sam asked for Ember Coast"]
    _switch_off(page, conn)
    assert "alex cancelled your request for Ember Coast" in _told(page, "sam")


def test_a_take_back_that_leaves_the_title_coming_cancels_nothing(fake, page, conn):
    fake.add_title(FILM)
    _asked(conn, "sam")
    _asked(conn, "maya", started=False)

    assert _press(page("sam"), "movie-501", "forget").status_code == 200

    assert _told(page, "alex") == ["maya asked for Ember Coast", "sam asked for Ember Coast"]


def test_a_take_back_names_the_seasons_that_stopped_alone(fake, page, conn):
    fake.add_title(SHOW)
    _asked(conn, "sam", film=False, seasons=frozenset({1, 2}))
    _asked(conn, "maya", film=False, seasons=frozenset({1}), started=False)

    assert _press(page("sam"), "tv-601", "forget").status_code == 200

    assert "sam cancelled Salt Road | Season 2" in _told(page, "alex")


def test_history_holds_one_line_of_a_cancel_and_its_undo(fake, page, conn):
    fake.add_title(FILM)
    _asked(conn, "sam")
    _stop(page, conn)
    undone = page("alex").post("/api/watch/manage/tmdb-movie-501/wanted", json={"wanted": True})
    assert undone.status_code == 200

    said = page("alex").get("/api/history").json()["items"]

    assert sorted(item["action"] for item in said) == ["download_cancelled", "downloaded"]
