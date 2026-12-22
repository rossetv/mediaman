"""Asking for more seasons of a show the engine already tracks, from search and from a pick."""

# ruff: noqa: F811

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.password_hash import create_user, set_user_email
from mediaman.domain.auth.session_store import create_session
from mediaman.domain.engine import current
from mediaman.domain.engine.api import EpisodeRef, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.engine.library import store
from mediaman.domain.library.scanner.repository.audit import AuditRow
from mediaman.domain.media_actions import requests as media_requests
from mediaman.domain.media_actions import seasons as _seasons
from mediaman.platform.db import get_db
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.history import _build_item
from mediaman.web.routes.recommended import api as recommended_api
from tests.helpers.factories import (
    insert_audit_log,
    insert_media_item,
    insert_scheduled_action,
    insert_settings,
    insert_user_pick,
)
from tests.unit.domain.engine.live.test_engine import _on_engine
from tests.unit.web.test_search_download_rate_limit import (  # noqa: F401
    _setup_limiters,
    app,
    authed_client,
)

TVDB = 5500
SHOW = TitleKey("tv", 77)
NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
PAST = NOW.date() - timedelta(days=30)


@pytest.fixture(autouse=True)
def engine(monkeypatch):
    """The engine tracks Glass Coast with season 1 wanted."""
    _setup_limiters()
    fake = FakeEngine(now=NOW)
    fake.know_show(
        SHOW.tmdb_id,
        "Glass Coast",
        tvdb_id=TVDB,
        year=2020,
        seasons={n: [PAST] for n in (1, 2, 3)},
    )
    fake.add_title(SHOW, frozenset({1}))
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [fake])
    return fake


def _wanted(engine: FakeEngine) -> set[int]:
    return {s.number for s in engine.states([SHOW])[SHOW].seasons if s.wanted}


@pytest.fixture
def db(app):
    return app.state.db


@pytest.fixture
def viewer(app, authed_client):
    create_user(app.state.db, "amy", "password123", enforce_policy=False, role="viewer")
    set_user_email(app.state.db, "amy", "amy@example.com")
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(app.state.db, "amy"))
    client.headers.update({"Origin": "http://testserver"})
    return client


@pytest.fixture
def ask(db, request):
    """Ask through the route of the test: search's, or a pick's."""
    picks = []

    def post(client, seasons, **more):
        params = getattr(request.node, "callspec", None)
        if params is not None and params.params.get("route") == "pick":
            if not picks:
                picks.append(
                    insert_user_pick(db, "amy", title="Glass Coast", media_type="tv", tmdb_id=77)
                )
            url, body = f"/api/watch/picks/{picks[0]}/download", {}
        else:
            url = "/api/search/download"
            body = {"media_type": "tv", "tmdb_id": 77, "title": "Glass Coast"}
        return client.post(url, json={**body, "search_seasons": seasons, **more})

    return post


def _results(resp):
    return {s["number"]: s["result"] for s in resp.json()["seasons"]}


def _audit(db):
    return [
        tuple(r)
        for r in db.execute(
            "SELECT media_item_id, detail, actor FROM audit_log"
            " WHERE action = 'downloaded' AND detail LIKE 'Added %' ORDER BY id"
        )
    ]


def _mails(db):
    return [
        tuple(r)
        for r in db.execute(
            "SELECT username, email, season_number, tvdb_id FROM download_notifications ORDER BY id"
        )
    ]


both = pytest.mark.parametrize("route", ["search", "pick"])


def test_the_answer_is_in_words_for_someone_who_knows_nothing_of_the_engine():
    results = {n: result for n, (result, *_) in enumerate(_seasons._SAID, 2)}
    message = _seasons._answer("Glass Coast", {1: "asked", **results}).message

    assert message.startswith("Season 1 of 'Glass Coast' is asked for.")
    # The page says so itself, where it can be.
    assert "try again" not in message
    for number in results:
        assert f"eason {number} " in message


@both
def test_the_named_seasons_are_added_audited_and_mailed_for_one_by_one(
    viewer, db, ask, route, engine
):
    resp = ask(viewer, [3, 2, 1])

    assert resp.status_code == 200
    assert _results(resp) == {1: "already_asked", 2: "asked", 3: "asked"}
    assert _wanted(engine) == {1, 2, 3}
    assert _audit(db) == [
        (f"tvdb:{TVDB}:s{n}", f"Added season {n} of 'Glass Coast' by amy", "amy") for n in (2, 3)
    ]
    assert _mails(db)[-2:] == [("amy", "amy@example.com", n, TVDB) for n in (2, 3)]


@both
def test_without_search_seasons_a_tracked_show_is_still_a_409(viewer, ask, route, engine):
    for seasons in (None, []):
        assert ask(viewer, seasons, monitored_seasons=[3]).status_code == 409
    assert _wanted(engine) == {1}


def test_the_same_request_again_at_once_is_told_to_be_a_duplicate(viewer, ask):
    ask(viewer, [3])
    again = ask(viewer, [3])
    assert (again.status_code, again.json()["duplicate"]) == (429, True)


def test_sending_it_again_later_records_nothing_twice(viewer, db, ask):
    ask(viewer, [3])
    _setup_limiters()
    assert _results(ask(viewer, [3])) == {3: "already_asked"}
    assert len(_audit(db)) == 1
    assert len(_mails(db)) == 1


def test_a_season_the_show_does_not_have_is_a_422_or_told_beside_the_others(viewer, ask):
    alone = ask(viewer, [9])
    beside = ask(viewer, [9, 2])
    assert (alone.status_code, _results(alone)) == (422, {9: "not_listed"})
    assert (beside.status_code, _results(beside)) == (200, {2: "asked", 9: "not_listed"})


def _delete_season(
    db, number, *, action="deleted", actor="boss", tvdb_id=TVDB, title="Glass Coast"
):
    audit = insert_audit_log(db, media_item_id="502", action=action, actor=actor)
    db.execute(
        "INSERT INTO deleted_media (audit_id, media_type, tvdb_id, season_number, title)"
        " VALUES (?, 'tv_season', ?, ?, ?)",
        (audit, tvdb_id, number, title),
    )
    db.commit()


@both
@pytest.mark.parametrize("tvdb_id", [TVDB, None])
def test_a_viewer_cannot_bring_back_a_season_mediaman_deleted(
    viewer, db, ask, route, tvdb_id, engine
):
    _delete_season(db, 2, tvdb_id=tvdb_id)

    # The name in the request is not what the deletion is looked for by.
    more = {"title": "Another name"} if route == "search" else {}
    alone = ask(viewer, [2], **more)
    beside = ask(viewer, [2, 3], **more)

    assert (alone.status_code, _results(alone)) == (403, {2: "removed"})
    assert (beside.status_code, _results(beside)) == (200, {2: "removed", 3: "asked"})
    assert _wanted(engine) == {1, 3}


def _in_library(db, number, key="502"):
    insert_settings(db, plex_libraries='["1"]')
    insert_media_item(
        db, id=key, media_type="tv_season", season_number=number, show_title="Glass Coast"
    )
    db.execute("UPDATE media_items SET tvdb_id = ?", (TVDB,))
    db.commit()


def test_an_admin_can_bring_back_a_deleted_season_though_the_last_scan_lists_it(
    authed_client, db, ask
):
    _in_library(db, 2)
    _delete_season(db, 2)
    assert _results(ask(authed_client, [2])) == {2: "asked"}


@pytest.mark.parametrize("action", ["evicted", "re_downloaded"])
def test_a_season_evicted_or_downloaded_again_since_is_anybodys_to_ask_for(viewer, db, ask, action):
    if action == "evicted":
        _delete_season(db, 2, action="evicted", actor=None)
    else:
        _delete_season(db, 2)
        insert_audit_log(db, media_item_id=f"tvdb:{TVDB}:s2", action=action)
    assert _results(ask(viewer, [2])) == {2: "asked"}


def test_a_season_plex_holds_elsewhere_is_not_searched(viewer, db, ask, engine):
    _in_library(db, 2)
    assert _results(ask(viewer, [2])) == {2: "held"}
    assert _wanted(engine) == {1}


@pytest.mark.parametrize("how", ["pending", "deleting", "intent"])
def test_a_season_about_to_be_deleted_is_not_added_to_even_for_an_admin(
    authed_client, db, ask, how, engine
):
    _in_library(db, 2)
    if how == "intent":
        db.execute(
            "INSERT INTO delete_intents (media_item_id, target_kind, target_id, started_at)"
            " VALUES ('502', 'sonarr', '9', '2026-01-01')"
        )
        db.commit()
    else:
        insert_scheduled_action(
            db, media_item_id="502", action="scheduled_deletion", delete_status=how
        )

    resp = ask(authed_client, [2])

    assert (resp.status_code, _results(resp)) == (409, {2: "leaving"})
    assert _wanted(engine) == {1}


def test_a_deletion_that_comes_while_a_season_is_asked_for_is_not_undone_by_it(
    viewer, db, ask, engine, monkeypatch
):
    real = engine.add_title

    def add(key, seasons=None, **kwargs):
        added = real(key, seasons, **kwargs)
        _delete_season(get_db(), 2)
        return added

    monkeypatch.setattr(engine, "add_title", add)

    resp = ask(viewer, [2])

    assert _results(resp) == {2: "removed"}
    assert _wanted(engine) == {1}
    assert _audit(db) == []


def _locked(*_args, **_kwargs):
    raise sqlite3.OperationalError("database is locked")


@both
def test_once_a_record_has_failed_nothing_more_is_asked(viewer, ask, route, monkeypatch, engine):
    monkeypatch.setattr(_seasons, "record_season", _locked)

    resp = ask(viewer, [2, 3])

    assert _results(resp) == {2: "unrecorded", 3: "failed"}
    assert _wanted(engine) == {1, 2}


@pytest.mark.parametrize("route", ["pick"])
def test_a_pick_is_marked_downloaded_once_a_season_of_it_is_and_not_when_refused(
    viewer, db, ask, route
):
    _delete_season(db, 2)
    marks = []
    for seasons in ([2], [3]):
        ask(viewer, seasons)
        marks.append(db.execute("SELECT downloaded_at FROM user_picks").fetchone()[0])

    assert (marks[0], marks[1] is not None) == (None, True)


@pytest.mark.parametrize("route", ["pick"])
def test_a_pick_that_cannot_be_marked_still_tells_what_came_of_its_seasons(
    viewer, ask, route, monkeypatch
):
    monkeypatch.setattr(recommended_api.user_picks, "mark_downloaded", _locked)

    resp = ask(viewer, [3])

    assert (resp.status_code, _results(resp)) == (200, {3: "asked"})


def test_the_history_line_names_the_show():
    row = AuditRow(
        id=1,
        media_item_id=f"tvdb:{TVDB}:s3",
        action="downloaded",
        detail="Added season 3 of 'Glass Coast' to Sonarr by amy",
        space_reclaimed_bytes=None,
        created_at="2026-01-01T00:00:00+00:00",
        mi_title=None,
        plex_rating_key=None,
        ks_title=None,
        actor="amy",
    )

    assert _build_item(row)["title"] == "Glass Coast"


# What Plex calls the show the engine calls "Glass Coast".
PLEX_NAME = "The Glass Coast"


def _plex_row(db, engine, number, *, tvdb_id=None, in_folder=False, title=PLEX_NAME, year=None):
    """A season Plex lists, with its TVDB id, in the engine's folder for the show, or neither."""
    db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('plex_libraries', '[\"1\"]')")
    folder = engine.title_for("tv", tmdb_id=SHOW.tmdb_id).folder if in_folder else "/tv/elsewhere"
    insert_media_item(
        db,
        id=f"50{number}",
        media_type="tv_season",
        season_number=number,
        show_title=title,
        file_path=f"{folder}/Season {number:02d}",
    )
    db.execute(
        "UPDATE media_items SET tvdb_id = ?, year = ? WHERE id = ?",
        (tvdb_id, year, f"50{number}"),
    )
    db.commit()


@pytest.mark.parametrize("linked", ["id", "folder"])
def test_a_deletion_recorded_under_plexs_name_for_the_show_stands(viewer, db, ask, engine, linked):
    _plex_row(db, engine, 1, tvdb_id=TVDB if linked == "id" else None, in_folder=linked == "folder")
    _delete_season(db, 2, tvdb_id=None, title=PLEX_NAME)

    resp = ask(viewer, [2], title="Anything the browser likes")

    assert (resp.status_code, _results(resp)) == (403, {2: "removed"})


@pytest.mark.parametrize("linked", ["id", "folder"])
def test_a_season_leaving_under_plexs_name_for_the_show_is_not_added_to(
    authed_client, db, ask, engine, linked
):
    if linked == "id":
        _plex_row(db, engine, 1, tvdb_id=TVDB)
    _plex_row(db, engine, 2, in_folder=linked == "folder")
    insert_scheduled_action(db, media_item_id="502", action="scheduled_deletion")

    resp = ask(authed_client, [2])

    assert (resp.status_code, _results(resp)) == (409, {2: "leaving"})


@pytest.mark.parametrize(
    ("year", "result"), [(1985, "asked"), (2021, "leaving"), (None, "leaving")]
)
def test_a_namesake_stands_against_the_show_only_where_the_years_cannot_tell_them_apart(
    authed_client, db, ask, engine, year, result
):
    _plex_row(db, engine, 2, title="Glass Coast", year=year)
    insert_scheduled_action(db, media_item_id="502", action="scheduled_deletion")

    assert _results(ask(authed_client, [2])) == {2: result}


@pytest.mark.parametrize("files", [0, 1])
@pytest.mark.parametrize("door", ["ask", "history"])
def test_episodes_somebody_stopped_are_fetched_again_when_their_season_is_asked_for(
    conn, monkeypatch, door, files
):
    show = store.add_series(
        conn, tmdb_id=700, tvdb_id=7000, title="Example Show", now=NOW.isoformat()
    )
    aired, to_air = (NOW - timedelta(days=90)).isoformat(), "2099-01-01T00:00:00+00:00"
    store.refresh_episodes(
        conn,
        show,
        [
            {"tmdb_episode_id": n, "season_number": 1, "episode_number": n, "air_date_utc": at}
            for n, at in enumerate((aired, aired, aired, to_air), start=1)
        ],
        NOW.isoformat(),
    )
    if files:
        (first,) = conn.execute(
            "SELECT id FROM engine_episodes WHERE series_id = ? AND episode_number = 1", (show,)
        ).fetchone()
        store.add_episode_file(conn, first, "Season 01/e1.mkv", NOW.isoformat())
    engine = _on_engine(conn)
    monkeypatch.setattr(current, "_published", [engine])
    key = TitleKey("tv", 700)
    # What Stop does to a download held for room: its episodes are unwanted, the season is not.
    engine.set_episodes_wanted(key, frozenset(EpisodeRef(1, n) for n in range(1 + files, 5)), False)

    if door == "ask":
        tracked = engine.title_for("tv", tmdb_id=700)
        answer = _seasons.add_to_engine_show(
            conn,
            engine,
            tracked=tracked,
            title="Example Show",
            numbers=[1],
            actor="boss",
            email=None,
        )
        assert answer.extra["seasons"] == [{"number": 1, "result": "asked"}]
    else:
        item = media_requests.ItemRef(title="Example Show", tvdb_id=7000, season_number=1)
        result = media_requests.redownload(
            conn, item, user="boss", role="admin", via="web", secret_key="0123456789abcdef" * 4
        )
        assert result.ok, result.message

    wanted = {e.episode.number for e in engine.episodes(key, 1) if e.wanted}
    # Fetching the whole season again, as History does, wants what is still to air as well.
    assert wanted == ({1, 2, 3} if door == "ask" else {1, 2, 3, 4})
    assert engine._parts.runner.pressed
