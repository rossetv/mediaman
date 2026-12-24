"""The library tools: browse, list, keep, delete and a fresh copy."""

from __future__ import annotations

import asyncio
import dataclasses
import importlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.oauth import store
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.engine import current
from mediaman.domain.engine.api import TitleKey
from mediaman.domain.eviction.playing import PlayingNow
from mediaman.domain.media_actions import deletion
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.web.mcp import confirm, registry
from mediaman.web.mcp.caller import McpCaller, reset_caller, set_caller
from mediaman.web.mcp.tools import _shared, library
from mediaman.web.repository.library_query import fetch_library
from mediaman.web.routes.library_api import _KEEP_LIMITER
from tests.helpers.factories import insert_media_item, insert_scheduled_action
from tests.helpers.fake_engine import FakeEngine
from tests.unit.web.mcp.conftest import BASE, connect
from tests.unit.web.mcp.test_server import _app, _rpc

SECRET = "tool-test-secret-key"
CLIENT = "Claude on iPhone"
LANTERN = TitleKey("movie", 42)


@pytest.fixture(autouse=True)
def engine(tmp_path, monkeypatch):
    """The engine on, knowing the evicted film, with a delete folder that is not empty."""
    root = tmp_path / "library"
    root.mkdir()
    (root / "keep.txt").write_text("x")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    fake = FakeEngine(
        now=datetime(2026, 3, 10, 12, 0, tzinfo=UTC),
        roots={kind: str(root / kind) for kind in ("movie", "tv", "anime")},
    )
    fake.know_movie(LANTERN.tmdb_id, "The Lantern Keepers", year=2020)
    monkeypatch.setattr(current, "_published", [fake])
    return fake


@pytest.fixture(autouse=True)
def tools(conn):
    """The library tools registered afresh, with no limit used and nothing playing."""
    importlib.reload(library)
    for limiter in (
        deletion._DELETE_LIMITER,
        deletion._USER_DELETES_WITHOUT_PASSWORD,
        deletion._DELETES_WITHOUT_PASSWORD,
    ):
        limiter.reset()
    _KEEP_LIMITER.reset()
    library.media_requests.REDOWNLOAD_LIMITER.reset()
    with (
        patch.object(_shared, "config", return_value=MagicMock(secret_key=SECRET)),
        patch.object(
            deletion, "playing_now", return_value=PlayingNow(frozenset(), frozenset(), True)
        ),
    ):
        yield


def _as(conn, name):
    """Run as *name* over a live connection; returns the reset function."""
    connect(conn, name, CLIENT)
    row = conn.execute(
        "SELECT c.id, c.public_id, u.id AS uid, u.role FROM mcp_connections c"
        " JOIN admin_users u ON u.id = c.user_id WHERE u.username = ?",
        (name,),
    ).fetchone()
    caller = McpCaller(
        user_id=row["uid"],
        username=name,
        role=row["role"],
        connection_id=row["id"],
        client_name=CLIENT,
        public_id=row["public_id"],
    )
    token = set_caller(caller)
    return caller, lambda: reset_caller(token)


@pytest.fixture
def admin(conn):
    caller, undo = _as(conn, "alice")
    yield caller
    undo()


@pytest.fixture
def viewer(conn):
    caller, undo = _as(conn, "bob")
    yield caller
    undo()


def _films(conn, count: int) -> None:
    """*count* films, each with its file in the delete folder."""
    for number in range(1, count + 1):
        name = f"Film {number} (2020)"
        film = Path(os.environ["MEDIAMAN_DELETE_ROOTS"]) / name / f"{name}.mkv"
        film.parent.mkdir()
        film.write_bytes(b"x" * (1000 + number))
        tracked = [{"path": str(film), "size": 1000 + number}]
        insert_media_item(
            conn,
            id=f"m{number}",
            title=f"Film {number}",
            media_type="movie",
            plex_rating_key=f"rk{number}",
            file_path=str(film),
            file_size_bytes=1000 + number,
        )
        conn.execute(
            "UPDATE media_items SET tmdb_id = ?, tracked_files = ?, year = 2020 WHERE id = ?",
            (500 + number, json.dumps(tracked), f"m{number}"),
        )
    conn.commit()


def _text(result) -> str:
    return result.content[0].text.splitlines()[0]


def _exists(conn, media_id: str) -> bool:
    return (
        conn.execute("SELECT 1 FROM media_items WHERE id = ?", (media_id,)).fetchone() is not None
    )


def _spent(result) -> bool:
    """Whether *result* is the plain refusal for a code that is spent, expired or not the caller's."""
    return result.is_error and _text(result) == confirm.INVALID_CODE


def _through_the_server(name, **args):
    return asyncio.run(registry.TOOLS[name].handler(**args))


# --- who may call what ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("library_list", {}),
        ("keep", {"item": "m1", "duration": "7 days"}),
        ("delete", {"items": ["m1"]}),
    ],
)
def test_a_viewer_cannot_call_the_admin_tools_and_nothing_happens(conn, viewer, name, args):
    _films(conn, 1)

    result = _through_the_server(name, **args)

    assert result.is_error
    assert conn.execute("SELECT COUNT(*) FROM scheduled_actions").fetchone()[0] == 0
    assert _exists(conn, "m1")


def test_a_viewer_is_not_offered_the_admin_library_tools():
    assert {n for n, spec in registry.TOOLS.items() if spec.role == "admin"} == {
        "library_list",
        "keep",
        "delete",
    }
    assert registry.TOOLS["watch_library"].role == registry.TOOLS["fresh_copy"].role == "any"


def test_a_viewer_browses_the_library_as_themselves(conn, viewer):
    row = {"kind": "movie", "title": "Film", "library_item": "k", "poster_url": "/api/poster/k"}
    with patch.object(
        library.browse, "watch_library", return_value={"items": [row], "total": 1, "page": 1}
    ) as seam:
        result = library.watch_library(q="film")

    assert seam.call_args.kwargs["user"] == "bob"
    data = result.structured_content
    assert data["items"] == [{"kind": "movie", "title": "Film", "library_item": "k"}]
    assert data["next_page"] is None


def test_a_show_is_called_tv_in_every_input_and_output(conn, viewer):
    rows = [
        {"kind": "movie", "title": "Film", "library_item": "k"},
        {"kind": "show", "title": "Series", "library_item": "j"},
    ]
    with patch.object(
        library.browse, "watch_library", return_value={"items": rows, "total": 2, "page": 1}
    ) as seam:
        data = library.watch_library(kind="tv").structured_content
        library.watch_library(kind="show")

    assert [item["kind"] for item in data["items"]] == ["movie", "tv"]
    assert [c.kwargs["kind"] for c in seam.call_args_list] == ["show", "show"]


def test_keep_names_a_season_of_a_show_as_tv(conn, admin):
    insert_media_item(conn, id="s1", title="Season 1", media_type="season", show_title="The Show")
    conn.commit()

    result = library.keep(item="s1", duration="forever")

    assert result.structured_content["preview"]["kind"] == "tv"


def test_an_admin_lists_the_library_with_filters_and_season_ids(conn, admin):
    _films(conn, 2)
    conn.execute("UPDATE media_items SET year = 1999 WHERE id = 'm2'")
    insert_media_item(
        conn,
        id="s1",
        title="Season 1",
        media_type="season",
        show_title="The Show",
        season_number=1,
        show_rating_key="show1",
        plex_rating_key="rks1",
    )
    conn.commit()

    result = library.library_list(year_to=2000)
    assert [i["item"] for i in result.structured_content["items"]] == ["m2"]

    shows = library.library_list(kind="tv").structured_content["items"]
    assert shows[0]["title"] == "The Show" and shows[0]["kind"] == "tv"
    assert [s["item"] for s in shows[0]["seasons"]] == ["s1"]


def test_the_list_says_a_title_kept_under_another_key_is_kept(conn, admin):
    for key, show in (("s1", "show1"), ("s2", "show2")):
        insert_media_item(
            conn,
            id=key,
            title="The Show",
            show_title="The Show",
            media_type="tv_season",
            season_number=1,
            show_rating_key=show,
            plex_rating_key=f"rk-{key}",
        )
        conn.execute("UPDATE media_items SET tvdb_id = 7 WHERE id = ?", (key,))
    insert_scheduled_action(conn, media_item_id="s2", action="protected_forever", token="t-s2")
    conn.commit()

    shows = library.library_list(kind="tv").structured_content["items"]

    assert [(s["kept"], [n["kept"] for n in s["seasons"]]) for s in shows] == [(True, [True])] * 2


def test_a_bad_filter_is_explained(conn, admin):
    assert library.library_list(sort="nope").is_error
    assert "date" in _text(library.library_list(added_after="last week"))


# --- fresh copy ----------------------------------------------------------------------------


def _evicted(conn, action: str) -> None:
    audit_id = log_audit(conn, "10", action, "for:Quiet Engines")
    record_deleted_media(
        conn,
        audit_id,
        media_type="movie",
        tmdb_id=42,
        tvdb_id=None,
        season_number=None,
        title="The Lantern Keepers",
    )
    conn.commit()


def test_a_viewer_gets_a_fresh_copy_of_an_evicted_film_recorded_through_claude(
    conn, viewer, engine
):
    _evicted(conn, "evicted")

    result = _through_the_server("fresh_copy", title="The Lantern Keepers", tmdb_id=42)

    assert not result.is_error
    assert LANTERN in engine.states([LANTERN])
    detail = conn.execute("SELECT detail FROM audit_log WHERE action='re_downloaded'").fetchone()
    assert f"via Claude ({CLIENT})" in detail[0]


def test_a_viewer_is_refused_a_film_an_admin_deleted_and_any_season(conn, viewer, engine):
    _evicted(conn, "deleted")

    film = library.fresh_copy(title="The Lantern Keepers", tmdb_id=42)
    season = library.fresh_copy(title="The Show", tvdb_id=7, season_number=2)

    assert film.is_error and season.is_error
    assert LANTERN not in engine.states([LANTERN])


# --- keep ----------------------------------------------------------------------------------


@pytest.mark.parametrize("duration", ["7 days", "30 days", "90 days"])
def test_a_timed_keep_is_one_call_recorded_through_claude(conn, admin, duration):
    _films(conn, 1)

    result = library.keep(item="m1", duration=duration)

    assert not result.is_error
    row = conn.execute("SELECT action, snooze_duration FROM scheduled_actions").fetchone()
    assert (row["action"], row["snooze_duration"]) == ("snoozed", duration)
    audit = conn.execute("SELECT actor, detail FROM audit_log WHERE action='snoozed'").fetchone()
    assert audit["actor"] == "alice" and f"via Claude ({CLIENT})" in audit["detail"]


def test_keep_forever_keeps_nothing_until_the_code_comes_back(conn, admin):
    _films(conn, 1)

    first = library.keep(item="m1", duration="forever")
    code = first.structured_content["code"]
    assert conn.execute("SELECT COUNT(*) FROM scheduled_actions").fetchone()[0] == 0

    second = library.keep(item="m1", duration="forever", code=code)
    assert not second.is_error
    assert conn.execute("SELECT action FROM scheduled_actions").fetchone()[0] == "protected_forever"
    assert _spent(library.keep(item="m1", duration="forever", code=code))


def test_a_keep_forever_code_is_for_the_title_it_was_shown_for(conn, admin):
    _films(conn, 2)
    code = library.keep(item="m1", duration="forever").structured_content["code"]

    result = library.keep(item="m2", duration="forever", code=code)

    assert result.is_error
    assert conn.execute("SELECT COUNT(*) FROM scheduled_actions").fetchone()[0] == 0


def test_keeping_a_title_that_is_not_there_says_so(conn, admin):
    assert "No such title" in _text(library.keep(item="nope", duration="7 days"))


def test_a_keep_forever_for_a_title_gone_since_the_preview_says_so(conn, admin):
    _films(conn, 1)
    code = library.keep(item="m1", duration="forever").structured_content["code"]
    conn.execute("DELETE FROM media_items WHERE id = 'm1'")
    conn.commit()

    result = library.keep(item="m1", duration="forever", code=code)

    assert result.is_error and "no longer in the library" in _text(result)


# --- delete --------------------------------------------------------------------------------


def test_the_preview_says_what_goes_and_deletes_nothing(conn, admin):
    _films(conn, 2)

    result = library.delete(items=["m1", "m2"])

    data = result.structured_content
    assert [t["name"] for t in data["titles"]] == ["Film 1", "Film 2"]
    assert data["space_freed_bytes"] == 2003 and data["deletes_left_today"] == 3
    assert data["kept"] is False and data["code"]
    assert _exists(conn, "m1") and _exists(conn, "m2")


def test_the_question_says_so_where_a_link_elsewhere_means_nothing_comes_back(
    conn, admin, tmp_path
):
    _films(conn, 1)
    film = tmp_path / "film.mkv"
    film.write_bytes(b"x" * 10)
    os.link(film, tmp_path / "other-link.mkv")
    conn.execute(
        "UPDATE media_items SET tracked_files = ? WHERE id = 'm1'",
        (json.dumps([{"path": str(film)}]),),
    )
    conn.commit()

    result = library.delete(items=["m1"])

    assert "Hardlinked: removing it frees no space" in _text(result)
    assert "freeing" not in _text(result)
    assert result.structured_content["space_freed_bytes"] == 0


def test_the_code_deletes_once_and_is_recorded_through_claude(conn, admin):
    _films(conn, 1)
    code = library.delete(items=["m1"]).structured_content["code"]

    done = library.delete(code=code)

    assert done.structured_content["deleted"] == ["m1"] and not _exists(conn, "m1")
    audit = conn.execute("SELECT actor, detail FROM audit_log WHERE action='deleted'").fetchone()
    assert audit["actor"] == "alice" and f"via Claude ({CLIENT})" in audit["detail"]
    assert _spent(library.delete(code=code))


def test_a_preview_alone_asks_for_nothing_it_does_not_show(conn, admin):
    assert library.delete().is_error
    assert library.delete(items=["nope"]).is_error


def test_another_admins_code_does_not_delete(conn, admin):
    _films(conn, 1)
    code = library.delete(items=["m1"]).structured_content["code"]
    create_user(conn, "carol", "correct-password-99", enforce_policy=False, role="admin")
    _, undo = _as(conn, "carol")
    try:
        assert _spent(library.delete(code=code))
    finally:
        undo()
    assert _exists(conn, "m1")


def test_a_code_of_another_connection_of_the_same_user_does_not_delete(conn, admin):
    _films(conn, 1)
    code = library.delete(items=["m1"]).structured_content["code"]
    connect(conn, "alice", "Claude on the web")
    second = conn.execute("SELECT id, public_id FROM mcp_connections ORDER BY id DESC").fetchone()
    elsewhere = McpCaller(
        admin.user_id, "alice", "admin", second["id"], "Claude on the web", second["public_id"]
    )
    marker = set_caller(elsewhere)
    try:
        assert _spent(library.delete(code=code))
    finally:
        reset_caller(marker)
    assert _exists(conn, "m1")


def test_an_expired_code_does_not_delete(conn, admin):
    _films(conn, 1)
    code = library.delete(items=["m1"]).structured_content["code"]
    conn.execute("UPDATE mcp_confirmations SET expires_at = '2000-01-01T00:00:00+00:00'")
    conn.commit()

    assert _spent(library.delete(code=code))
    assert _exists(conn, "m1")


def test_a_changed_state_refuses_and_leaves_the_code_unspent(conn, admin):
    _films(conn, 1)
    code = library.delete(items=["m1"]).structured_content["code"]
    conn.execute("UPDATE media_items SET file_size_bytes = 5 WHERE id = 'm1'")
    conn.commit()

    result = library.delete(code=code)

    assert result.is_error and "changed" in _text(result)
    assert _exists(conn, "m1")
    conn.execute("UPDATE media_items SET file_size_bytes = 1001 WHERE id = 'm1'")
    conn.commit()
    assert library.delete(code=code).structured_content["deleted"] == ["m1"]


def test_a_kept_title_gets_no_code_and_a_playing_one_waits_for_a_yes(conn, admin):
    _films(conn, 2)
    library.keep(item="m1", duration="30 days")
    kept = library.delete(items=["m1"])
    assert kept.structured_content["kept"] is True and "code" not in kept.structured_content

    playing = PlayingNow(frozenset({"m2"}), frozenset(), True)
    with patch.object(deletion, "playing_now", return_value=playing):
        held = library.delete(items=["m2"])
        assert held.structured_content["playing_now"] and "code" not in held.structured_content
        code = library.delete(items=["m2"], even_if_playing=True).structured_content["code"]
        done = library.delete(code=code)

    assert done.structured_content["deleted"] == ["m2"]


def test_a_preview_of_more_titles_than_the_delete_limit_allows_is_refused_up_front(conn, admin):
    per_minute = deletion._DELETE_LIMITER.max_attempts
    _films(conn, per_minute + 1)

    result = library.delete(items=[f"m{n}" for n in range(1, per_minute + 2)])

    assert result.is_error
    assert _text(result) == (
        f"Delete at most {per_minute} titles at a time; split the rest into another go."
    )
    assert "code" not in (result.structured_content or {})
    assert _exists(conn, "m1")


def test_a_batch_of_three_titles_uses_three_slots(conn, admin):
    _films(conn, 3)
    code = library.delete(items=["m1", "m2", "m3"]).structured_content["code"]

    done = library.delete(code=code)

    assert done.structured_content["deleted"] == ["m1", "m2", "m3"]
    assert deletion._USER_DELETES_WITHOUT_PASSWORD.remaining("alice") == 0


def test_over_the_allowance_the_link_is_returned_the_code_survives_and_a_password_unlocks_it(
    conn, admin
):
    _films(conn, 2)
    code = library.delete(items=["m1", "m2"]).structured_content["code"]
    for _ in range(2):  # the day's other deletes use up two of the three slots
        deletion._USER_DELETES_WITHOUT_PASSWORD.reserve("alice")

    blocked = library.delete(code=code)

    assert blocked.is_error
    link = f"https://media.example.test/oauth/reauth?c={admin.public_id}"
    assert link in _text(blocked) and "Re-enter your password" in _text(blocked)
    assert _exists(conn, "m1") and _exists(conn, "m2")

    assert store.grant_reauth(conn, admin.user_id, admin.public_id)
    done = library.delete(code=code)

    assert done.structured_content["deleted"] == ["m1", "m2"]


def test_a_preview_over_the_allowance_gives_the_link_and_no_code(conn, admin):
    _films(conn, 4)

    result = library.delete(items=["m1", "m2", "m3", "m4"])

    assert result.is_error and "/oauth/reauth?c=" in _text(result)
    assert conn.execute("SELECT COUNT(*) FROM mcp_confirmations").fetchone()[0] == 0


def test_the_preview_names_each_title_and_the_seasons_of_a_show(conn, admin):
    _films(conn, 1)
    for number in (1, 2, 3, 5):
        insert_media_item(
            conn,
            id=f"s{number}",
            title="Adventure Time",
            media_type="tv_season",
            show_title="Adventure Time",
            season_number=number,
            show_rating_key="show9",
            file_size_bytes=10,
        )

    result = library.delete(items=["m1", "s1", "s2", "s3", "s5"])

    assert "Film 1 (2020) and Adventure Time (seasons 1-3, 5)" in _text(result)
    assert [t["kind"] for t in result.structured_content["titles"]] == ["movie", "tv"]
    assert "freeing" in _text(result)


def test_a_long_preview_names_ten_titles_and_counts_the_rest(conn, admin):
    _films(conn, 12)
    assert store.grant_reauth(conn, admin.user_id, admin.public_id)

    text = _text(library.delete(items=[f"m{n}" for n in range(1, 13)])).splitlines()[0]

    assert "Film 10 (2020)" in text and "Film 11" not in text and "and 2 more" in text


def test_a_show_with_more_seasons_than_the_batch_cap_is_one_title_and_previews(conn, admin):
    _films(conn, 1)
    seasons = deletion._DELETE_LIMITER.max_attempts + 2
    for number in range(1, seasons + 1):
        insert_media_item(
            conn,
            id=f"s{number}",
            title="Long Show",
            media_type="tv_season",
            show_title="Long Show",
            season_number=number,
            show_rating_key="show9",
            file_size_bytes=10,
        )

    result = library.delete(items=[f"s{n}" for n in range(1, seasons + 1)])

    assert not result.is_error and result.structured_content["code"]
    assert f"Long Show (seasons 1-{seasons})" in _text(result)


def test_a_batch_of_more_titles_than_the_limit_is_still_refused_when_seasons_are_few(conn, admin):
    per_minute = deletion._DELETE_LIMITER.max_attempts
    _films(conn, per_minute + 1)

    result = library.delete(items=[f"m{n}" for n in range(1, per_minute + 2)])

    assert result.is_error and f"at most {per_minute} titles" in _text(result)


def test_a_confirmed_batch_says_which_films_went_not_seasons_of_the_first(conn, admin):
    _films(conn, 2)
    code = library.delete(items=["m1", "m2"]).structured_content["code"]

    done = library.delete(code=code)

    assert "Film 1" in _text(done) and "Film 2" in _text(done)
    assert "seasons of" not in _text(done) and "Sonarr" not in _text(done)


def test_a_refused_title_of_several_is_named_once(conn, admin):
    _films(conn, 2)
    code = library.delete(items=["m1", "m2"]).structured_content["code"]
    conn.execute("UPDATE media_items SET tracked_files = NULL WHERE id = 'm2'")
    conn.commit()

    refused = library.delete(code=code)

    assert refused.is_error and _text(refused).count("Film 2") == 1


def test_the_over_the_limit_refusal_says_what_the_request_needs_and_what_is_left(conn, admin):
    _films(conn, 3)
    deletion._USER_DELETES_WITHOUT_PASSWORD.reserve("alice")

    refused = library.delete(items=["m1", "m2", "m3"])

    text = _text(refused)
    assert refused.is_error and text.startswith(
        "That needs 3 titles but only 2 more can be deleted today without your password."
    )
    assert f"/oauth/reauth?c={admin.public_id}" in text and "then ask again" in text


def test_the_refusal_with_none_left_says_so_plainly(conn, admin):
    _films(conn, 1)
    for _ in range(3):
        deletion._USER_DELETES_WITHOUT_PASSWORD.reserve("alice")

    text = _text(library.delete(items=["m1"]))

    assert text.startswith("No more titles can be deleted today without your password.")
    assert f"/oauth/reauth?c={admin.public_id}" in text


def test_after_the_password_the_preview_says_how_long_the_limit_is_lifted(conn, admin):
    _films(conn, 1)
    assert store.grant_reauth(conn, admin.user_id, admin.public_id)

    text = _text(library.delete(items=["m1"])).splitlines()[0]

    assert "daily limit is lifted for 5 minutes after they entered it" in text


def test_a_preview_without_a_recent_password_says_nothing_of_a_lift(conn, admin):
    _films(conn, 1)

    assert "lifted" not in _text(library.delete(items=["m1"])).splitlines()[0]


def test_a_kept_film_alone_is_refused_as_it_and_a_batch_as_a_title_here(conn, admin):
    _films(conn, 2)
    library.keep(item="m1", duration="30 days")

    one = _text(library.delete(items=["m1"])).splitlines()[0]
    many = _text(library.delete(items=["m1", "m2"])).splitlines()[0]

    assert one.startswith("Not deleted: it is kept.")
    assert many.startswith("Not deleted: a title here is kept.")


def test_a_film_alone_that_is_playing_is_refused_as_it_and_a_batch_as_a_title_here(conn, admin):
    _films(conn, 2)

    with _playing("m1", "m2"):
        one = _text(library.delete(items=["m1"]))
        many = _text(library.delete(items=["m1", "m2"]))

    assert one.startswith("It is playing now.")
    assert many.startswith("A title here is playing now.")


def test_a_film_alone_that_is_being_deleted_is_refused_as_it_and_a_batch_as_one_of_these(
    conn, admin
):
    _films(conn, 2)
    conn.execute(
        "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at, execute_at,"
        " delete_status) VALUES ('m1', 'scheduled_deletion', '2026-01-01', '2026-01-02', 'deleting')"
    )
    conn.commit()

    one = library.delete(items=["m1"])
    many = _text(library.delete(items=["m1", "m2"]))

    assert _text(one) == "Not deleted: it is already being deleted."
    assert "code" not in one.structured_content
    assert many == "Not deleted: one of these is already being deleted."


def test_after_the_password_the_preview_is_not_limited_instead_of_saying_zero_left(conn, admin):
    _films(conn, 1)
    for _ in range(3):
        deletion._USER_DELETES_WITHOUT_PASSWORD.reserve("alice")
    assert store.grant_reauth(conn, admin.user_id, admin.public_id)

    data = library.delete(items=["m1"]).structured_content

    assert data["deletes_left_today"] is None and data["daily_limit_lifted"] is True


def test_without_a_password_the_preview_still_counts_what_is_left(conn, admin):
    _films(conn, 1)

    data = library.delete(items=["m1"]).structured_content

    assert data["deletes_left_today"] == 3 and data["daily_limit_lifted"] is False


def test_keep_forever_reads_without_for(conn, admin):
    _films(conn, 1)

    result = library.keep(item="m1", duration="forever")
    done = library.keep(item="m1", duration="forever", code=result.structured_content["code"])

    assert _text(done).splitlines()[0] == "Kept Film 1 forever."
    assert "for forever" not in _text(library.keep(item="m1", duration="30 days"))


# --- nothing secret ------------------------------------------------------------------------


def test_no_result_carries_a_secret(conn, admin):
    _films(conn, 1)
    results = [
        library.library_list(),
        library.keep(item="m1", duration="forever"),
        library.delete(items=["m1"]),
        library.delete(items=["nope"]),
    ]
    wire = " ".join(
        _text(r) + json.dumps(r.structured_content or {}, default=str) for r in results
    ).lower()

    for secret in (SECRET, "correct-password", "token", "hash"):
        assert secret.lower() not in wire


# --- a title that starts playing, and refusals that can be retried ---------------------------


def _playing(*ids):
    return patch.object(
        deletion, "playing_now", return_value=PlayingNow(frozenset(ids), frozenset(), True)
    )


@pytest.mark.parametrize("said_yes_to_playing", [False, True])
def test_a_title_that_starts_playing_after_the_preview_is_not_deleted(
    conn, admin, said_yes_to_playing
):
    _films(conn, 1)
    code = library.delete(items=["m1"], even_if_playing=said_yes_to_playing).structured_content[
        "code"
    ]

    with _playing("m1"):
        result = library.delete(code=code)

    assert result.is_error and "playing" in _text(result)
    assert _exists(conn, "m1")


def test_a_playing_refusal_leaves_the_code_for_when_it_stops(conn, admin):
    _films(conn, 1)
    code = library.delete(items=["m1"]).structured_content["code"]
    with _playing("m1"):
        assert library.delete(code=code).is_error

    done = library.delete(code=code)

    assert done.structured_content["deleted"] == ["m1"]


def test_a_yes_to_playing_given_for_a_playing_title_still_deletes_it(conn, admin):
    _films(conn, 1)
    with _playing("m1"):
        code = library.delete(items=["m1"], even_if_playing=True).structured_content["code"]
        done = library.delete(code=code)

    assert done.structured_content["deleted"] == ["m1"]


def test_a_yes_for_one_playing_title_does_not_cover_another_that_starts_playing(conn, admin):
    _films(conn, 2)
    with _playing("m1"):
        code = library.delete(items=["m1", "m2"], even_if_playing=True).structured_content["code"]

    with _playing("m1", "m2"):
        result = library.delete(code=code)

    assert result.is_error and "Film 2" in _text(result)
    assert _exists(conn, "m1") and _exists(conn, "m2")
    with _playing("m1"):
        done = library.delete(code=code)
    assert done.structured_content["deleted"] == ["m1", "m2"]


def test_a_yes_for_a_playing_title_does_not_cover_plex_later_not_saying(conn, admin):
    _films(conn, 1)
    with _playing("m1"):
        code = library.delete(items=["m1"], even_if_playing=True).structured_content["code"]

    with patch.object(
        deletion, "playing_now", return_value=PlayingNow(frozenset(), frozenset(), False)
    ):
        result = library.delete(code=code)

    assert result.is_error and _exists(conn, "m1")


def test_a_yes_to_plex_not_saying_deletes_the_titles_it_was_given_for(conn, admin):
    _films(conn, 2)
    unsaid = PlayingNow(frozenset(), frozenset(), False)
    with patch.object(deletion, "playing_now", return_value=unsaid):
        held = library.delete(items=["m1", "m2"])
        assert held.structured_content["plex_unreadable"] and "code" not in held.structured_content
        code = library.delete(items=["m1", "m2"], even_if_playing=True).structured_content["code"]
        done = library.delete(code=code)

    assert done.structured_content["deleted"] == ["m1", "m2"]


def test_a_yes_given_while_plex_could_not_say_covers_a_title_found_playing_at_confirm(conn, admin):
    _films(conn, 2)
    with patch.object(
        deletion, "playing_now", return_value=PlayingNow(frozenset(), frozenset(), False)
    ):
        code = library.delete(items=["m1", "m2"], even_if_playing=True).structured_content["code"]

    with _playing("m1"):
        done = library.delete(code=code)

    assert done.structured_content["deleted"] == ["m1", "m2"]


def test_a_plex_that_stops_answering_after_the_preview_refuses_and_keeps_the_code(conn, admin):
    _films(conn, 1)
    code = library.delete(items=["m1"]).structured_content["code"]
    with patch.object(
        deletion, "playing_now", return_value=PlayingNow(frozenset(), frozenset(), False)
    ):
        assert library.delete(code=code).is_error
    assert _exists(conn, "m1")

    assert library.delete(code=code).structured_content["deleted"] == ["m1"]


def test_a_delete_rate_limit_refuses_and_leaves_the_code_unspent(conn, admin):
    _films(conn, 1)
    code = library.delete(items=["m1"]).structured_content["code"]
    while deletion._DELETE_LIMITER.check("alice"):
        pass

    blocked = library.delete(code=code)

    assert blocked.is_error and _exists(conn, "m1")
    deletion._DELETE_LIMITER.reset()
    assert library.delete(code=code).structured_content["deleted"] == ["m1"]


def test_a_batch_counts_one_slot_per_title_against_the_web_delete_limit(conn, admin):
    _films(conn, 3)
    code = library.delete(items=["m1", "m2", "m3"]).structured_content["code"]
    before = deletion._DELETE_LIMITER.remaining("alice")

    library.delete(code=code)

    assert deletion._DELETE_LIMITER.remaining("alice") == before - 3


def test_a_batch_wider_than_the_delete_limit_left_refuses_and_leaves_the_code_unspent(conn, admin):
    _films(conn, 3)
    code = library.delete(items=["m1", "m2", "m3"]).structured_content["code"]
    while deletion._DELETE_LIMITER.remaining("alice") > 2:
        deletion._DELETE_LIMITER.reserve("alice")

    blocked = library.delete(code=code)

    assert blocked.is_error and all(_exists(conn, f"m{n}") for n in (1, 2, 3))
    deletion._DELETE_LIMITER.reset()
    assert len(library.delete(code=code).structured_content["deleted"]) == 3


def test_a_title_gone_since_the_preview_says_so_and_to_preview_again(conn, admin):
    _films(conn, 2)
    code = library.delete(items=["m1", "m2"]).structured_content["code"]
    conn.execute("DELETE FROM media_items WHERE id = 'm2'")
    conn.commit()

    result = library.delete(code=code)

    assert result.is_error
    assert "no longer in the library" in _text(result) and "preview" in _text(result).lower()
    assert "Use the item ids" not in _text(result) and _exists(conn, "m1")


# --- keep: limits, and a keep that shortens protection ---------------------------------------


def test_keep_shares_the_web_limit_and_a_refusal_changes_nothing(conn, admin):
    _films(conn, 1)
    while _KEEP_LIMITER.check("alice"):
        pass

    result = library.keep(item="m1", duration="7 days")

    assert result.is_error
    assert conn.execute("SELECT COUNT(*) FROM scheduled_actions").fetchone()[0] == 0


def test_a_keep_counts_against_the_budget_the_web_keep_uses(conn, admin):
    _films(conn, 1)
    before = _KEEP_LIMITER.remaining("alice")

    library.keep(item="m1", duration="7 days")

    assert _KEEP_LIMITER.remaining("alice") == before - 1


def test_keep_forever_confirm_over_the_limit_leaves_the_code_unspent(conn, admin):
    _films(conn, 1)
    code = library.keep(item="m1", duration="forever").structured_content["code"]
    while _KEEP_LIMITER.check("alice"):
        pass

    assert library.keep(item="m1", duration="forever", code=code).is_error
    _KEEP_LIMITER.reset()

    assert not library.keep(item="m1", duration="forever", code=code).is_error


def _kept_forever(conn):
    code = library.keep(item="m1", duration="forever").structured_content["code"]
    library.keep(item="m1", duration="forever", code=code)


@pytest.mark.parametrize("duration", ["7 days", "30 days", "90 days"])
def test_a_timed_keep_over_a_forever_keep_waits_for_a_yes(conn, admin, duration):
    _films(conn, 1)
    _kept_forever(conn)

    first = library.keep(item="m1", duration=duration)

    assert not first.is_error and first.structured_content["code"]
    action = conn.execute("SELECT action FROM scheduled_actions").fetchone()[0]
    assert action == "protected_forever"
    library.keep(item="m1", duration=duration, code=first.structured_content["code"])
    action = conn.execute("SELECT action FROM scheduled_actions").fetchone()[0]
    assert action == "snoozed"


def test_a_code_for_a_shorter_keep_does_not_confirm_a_different_duration(conn, admin):
    _films(conn, 1)
    _kept_forever(conn)
    code = library.keep(item="m1", duration="7 days").structured_content["code"]

    result = library.keep(item="m1", duration="90 days", code=code)

    assert result.is_error
    assert conn.execute("SELECT action FROM scheduled_actions").fetchone()[0] == "protected_forever"


def test_a_timed_keep_over_a_timed_keep_is_one_call(conn, admin):
    _films(conn, 1)
    library.keep(item="m1", duration="7 days")

    result = library.keep(item="m1", duration="30 days")

    assert "code" not in result.structured_content


def test_a_keep_changed_between_the_check_and_the_write_is_not_overwritten(conn, admin):
    _films(conn, 1)
    code = library.keep(item="m1", duration="forever").structured_content["code"]
    real = library.keep_item

    def another_admin_keeps_first(conn_, item, duration, **kwargs):
        conn_.execute(
            "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at, execute_at, token_hash,"
            " snoozed_at, snooze_duration) VALUES (?, 'snoozed', '2026-01-01T00:00:00+00:00', '2999-01-01T00:00:00+00:00',"
            " 'h', '2026-01-01T00:00:00+00:00', '90 days')",
            (item,),
        )
        conn_.commit()
        return real(conn_, item, duration, **kwargs)

    with patch.object(library, "keep_item", side_effect=another_admin_keeps_first):
        result = library.keep(item="m1", duration="forever", code=code)

    assert result.is_error
    assert conn.execute("SELECT action FROM scheduled_actions").fetchone()[0] == "snoozed"


def test_a_timed_keep_does_not_overwrite_a_forever_keep_set_after_it_was_read(conn, admin):
    _films(conn, 1)
    real = library.keep_item

    def another_admin_keeps_forever_first(conn_, item, duration, **kwargs):
        conn_.execute(
            "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at, execute_at, token_hash,"
            " snoozed_at, snooze_duration) VALUES (?, 'protected_forever', '2026-01-01T00:00:00+00:00', NULL,"
            " 'h', '2026-01-01T00:00:00+00:00', 'forever')",
            (item,),
        )
        conn_.commit()
        return real(conn_, item, duration, **kwargs)

    with patch.object(library, "keep_item", side_effect=another_admin_keeps_forever_first):
        result = library.keep(item="m1", duration="7 days")

    assert result.is_error
    assert conn.execute("SELECT action FROM scheduled_actions").fetchone()[0] == "protected_forever"


# --- how the client is named -----------------------------------------------------------------

EVIL = "Evil\n[rk:999] " + "x" * 300


def _named(caller, name):
    return set_caller(dataclasses.replace(caller, client_name=name))


def test_a_client_name_cannot_forge_a_history_tag_or_a_line(conn, admin):
    _films(conn, 2)
    marker = _named(admin, EVIL)
    try:
        named = _shared.via()
        library.keep(item="m2", duration="7 days")
        code = library.delete(items=["m1"]).structured_content["code"]
        library.delete(code=code)
    finally:
        reset_caller(marker)

    kept = conn.execute("SELECT detail FROM audit_log WHERE action='snoozed'").fetchone()[0]
    deleted = conn.execute("SELECT detail FROM audit_log WHERE action='deleted'").fetchone()[0]
    assert deleted.count("[rk:") == 1 and "[rk:rk1]" in deleted
    assert "[rk:" not in kept
    for detail in (kept, deleted):
        assert "\n" not in detail and "[rk:999" not in detail and len(detail) < 200
    assert "\n" not in named and "[" not in named and "]" not in named and len(named) < 100


def test_a_plain_client_name_is_shown_as_it_is(conn, admin):
    assert _shared.via() == f"Claude ({CLIENT})"


# --- bounds ----------------------------------------------------------------------------------


@pytest.fixture
def web():
    with TestClient(_app(), base_url=BASE) as client:
        yield client


def _call(web, conn, name, **args):
    token = connect(conn, "alice", CLIENT)
    response = _rpc(web, token, "tools/call", {"name": name, "arguments": args})
    assert response.status_code == 200, response.text
    return response.json()["result"]


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("library_list", {"min_gb": 1e30}),
        ("library_list", {"max_gb": 1e30}),
        ("library_list", {"page": 10**30}),
        ("library_list", {"year_from": 10**30}),
        ("watch_library", {"page": 10**30}),
    ],
)
def test_a_huge_number_is_a_plain_tool_error_not_a_database_error(conn, admin, web, name, args):
    result = _call(web, conn, name, **args)

    assert result["isError"]
    text = result["content"][0]["text"].lower()
    assert "less than or equal" in text


# --- what the library list narrows and pages by ----------------------------------------


def _movie(conn, mid, year, size, added):
    insert_media_item(conn, id=mid, title=f"Movie {mid}", file_size_bytes=size, added_at=added)
    conn.execute("UPDATE media_items SET year = ? WHERE id = ?", (year, mid))


def _library(conn, **kw):
    items, total = fetch_library(conn, **kw)
    return sorted(i["title"] for i in items), total


def test_year_size_and_age_bounds_narrow_the_library(conn):
    _movie(conn, "a", 1990, 100, "2020-01-01T00:00:00+00:00")
    _movie(conn, "b", 2005, 500, "2022-01-01T00:00:00+00:00")
    _movie(conn, "c", 2020, 900, "2024-01-01T00:00:00+00:00")
    assert _library(conn)[1] == 3
    assert _library(conn, year_from=2000, year_to=2010) == (["Movie b"], 1)
    assert _library(conn, min_bytes=500)[0] == ["Movie b", "Movie c"]
    assert _library(conn, max_bytes=500)[0] == ["Movie a", "Movie b"]
    assert _library(conn, added_after="2023-01-01")[0] == ["Movie c"]
    assert _library(conn, added_before="2021-01-01")[0] == ["Movie a"]


def test_a_show_meets_the_bounds_as_a_whole(conn):
    for n, (year, size) in enumerate([(2010, 300), (2012, 400)]):
        insert_media_item(
            conn,
            id=f"s{n}",
            title=f"S{n}",
            media_type="tv_season",
            show_title="Show",
            show_rating_key="sk",
            season_number=n + 1,
            file_size_bytes=size,
        )
        conn.execute("UPDATE media_items SET year = ? WHERE id = ?", (year, f"s{n}"))
    assert _library(conn, min_bytes=600)[1] == 1
    assert _library(conn, min_bytes=800)[1] == 0
    assert _library(conn, year_to=2010)[1] == 1
    assert _library(conn, year_from=2011)[1] == 0


def test_the_library_pages_are_one_to_a_hundred_long(conn, admin):
    for m in range(101):
        _movie(conn, f"m{m}", 2000, 1, "2026-01-01T00:00:00+00:00")
    conn.commit()

    def listed(**kw):
        return library.library_list(**kw).structured_content

    assert len(listed(per_page=500)["items"]) == 100
    assert len(listed(per_page=-1)["items"]) == 1
    assert listed(page=-4)["total"] == 101
