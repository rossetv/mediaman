"""The library tools: browse, list, keep, delete and a fresh copy."""

from __future__ import annotations

import asyncio
import importlib
import json
from unittest.mock import MagicMock, patch

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from mediaman.domain.auth.oauth import store
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.eviction.playing import PlayingNow
from mediaman.domain.media_actions import deletion
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.web.mcp import registry
from mediaman.web.mcp.caller import McpCaller, reset_caller, set_caller
from mediaman.web.mcp.tools import library
from tests.helpers.factories import insert_media_item
from tests.unit.web.mcp.conftest import connect

SECRET = "tool-test-secret-key"
CLIENT = "Claude on iPhone"
RADARR = "mediaman.domain.media_actions.requests.build_radarr_from_db"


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
    library.media_requests.REDOWNLOAD_LIMITER.reset()
    with (
        patch.object(library, "_config", return_value=MagicMock(secret_key=SECRET)),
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


def _films(conn, count: int) -> MagicMock:
    entries = {}
    for number in range(1, count + 1):
        folder = f"/media/movies/Film {number} (2020)"
        tracked = [{"path": f"{folder}/Film {number} (2020).mkv", "size": 1000 + number}]
        insert_media_item(
            conn,
            id=f"m{number}",
            title=f"Film {number}",
            media_type="movie",
            plex_rating_key=f"rk{number}",
            file_path=tracked[0]["path"],
            file_size_bytes=1000 + number,
            radarr_id=number,
        )
        conn.execute(
            "UPDATE media_items SET tmdb_id = ?, tracked_files = ?, year = 2020 WHERE id = ?",
            (500 + number, json.dumps(tracked), f"m{number}"),
        )
        entries[number] = {
            "id": number,
            "tmdbId": 500 + number,
            "path": f"/movies/Film {number} (2020)",
            "hasFile": True,
            "movieFile": {"relativePath": f"Film {number} (2020).mkv", "size": 1000 + number},
        }
    conn.commit()
    radarr = MagicMock()
    radarr.get_movie_by_id.side_effect = lambda radarr_id: entries[radarr_id]
    return radarr


def _text(result) -> str:
    return result.content[0].text


def _exists(conn, media_id: str) -> bool:
    return (
        conn.execute("SELECT 1 FROM media_items WHERE id = ?", (media_id,)).fetchone() is not None
    )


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
    assert shows[0]["title"] == "The Show"
    assert [s["item"] for s in shows[0]["seasons"]] == ["s1"]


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


def test_a_viewer_gets_a_fresh_copy_of_an_evicted_film_recorded_through_claude(conn, viewer):
    _evicted(conn, "evicted")
    radarr = MagicMock()
    radarr.get_movie_by_tmdb.return_value = {"id": 5, "monitored": False}
    with patch(RADARR, return_value=radarr):
        result = _through_the_server("fresh_copy", title="The Lantern Keepers", tmdb_id=42)

    assert not result.is_error
    radarr.remonitor_movie.assert_called_once_with(5)
    detail = conn.execute("SELECT detail FROM audit_log WHERE action='re_downloaded'").fetchone()
    assert f"via Claude ({CLIENT})" in detail[0]


def test_a_viewer_is_refused_a_film_an_admin_deleted_and_any_season(conn, viewer):
    _evicted(conn, "deleted")
    radarr = MagicMock()
    with patch(RADARR, return_value=radarr):
        film = library.fresh_copy(title="The Lantern Keepers", tmdb_id=42)
        season = library.fresh_copy(title="The Show", tvdb_id=7, season_number=2)

    assert film.is_error and season.is_error
    radarr.remonitor_movie.assert_not_called()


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
    with pytest.raises(ToolError):
        library.keep(item="m1", duration="forever", code=code)


def test_a_keep_forever_code_is_for_the_title_it_was_shown_for(conn, admin):
    _films(conn, 2)
    code = library.keep(item="m1", duration="forever").structured_content["code"]

    result = library.keep(item="m2", duration="forever", code=code)

    assert result.is_error
    assert conn.execute("SELECT COUNT(*) FROM scheduled_actions").fetchone()[0] == 0


def test_keeping_a_title_that_is_not_there_says_so(conn, admin):
    assert "No such title" in _text(library.keep(item="nope", duration="7 days"))


# --- delete --------------------------------------------------------------------------------


def _delete(conn, radarr, **args):
    with patch.object(deletion, "build_radarr_from_db", return_value=radarr):
        return library.delete(**args)


def test_the_preview_says_what_goes_and_deletes_nothing(conn, admin):
    radarr = _films(conn, 2)

    result = _delete(conn, radarr, items=["m1", "m2"])

    data = result.structured_content
    assert [t["name"] for t in data["titles"]] == ["Film 1", "Film 2"]
    assert data["space_freed_bytes"] == 2003 and data["deletes_left_today"] == 3
    assert data["kept"] is False and data["code"]
    assert _exists(conn, "m1") and _exists(conn, "m2")


def test_the_code_deletes_once_and_is_recorded_through_claude(conn, admin):
    radarr = _films(conn, 1)
    code = _delete(conn, radarr, items=["m1"]).structured_content["code"]

    done = _delete(conn, radarr, code=code)

    assert done.structured_content["deleted"] == ["m1"] and not _exists(conn, "m1")
    audit = conn.execute("SELECT actor, detail FROM audit_log WHERE action='deleted'").fetchone()
    assert audit["actor"] == "alice" and f"via Claude ({CLIENT})" in audit["detail"]
    with pytest.raises(ToolError):
        _delete(conn, radarr, code=code)


def test_a_preview_alone_asks_for_nothing_it_does_not_show(conn, admin):
    assert library.delete().is_error
    assert library.delete(items=["nope"]).is_error


def test_another_admins_code_does_not_delete(conn, admin):
    radarr = _films(conn, 1)
    code = _delete(conn, radarr, items=["m1"]).structured_content["code"]
    create_user(conn, "carol", "correct-password-99", enforce_policy=False, role="admin")
    _, undo = _as(conn, "carol")
    try:
        with pytest.raises(ToolError):
            _delete(conn, radarr, code=code)
    finally:
        undo()
    assert _exists(conn, "m1")


def test_a_code_of_another_connection_of_the_same_user_does_not_delete(conn, admin):
    radarr = _films(conn, 1)
    code = _delete(conn, radarr, items=["m1"]).structured_content["code"]
    connect(conn, "alice", "Claude on the web")
    second = conn.execute("SELECT id, public_id FROM mcp_connections ORDER BY id DESC").fetchone()
    elsewhere = McpCaller(
        admin.user_id, "alice", "admin", second["id"], "Claude on the web", second["public_id"]
    )
    marker = set_caller(elsewhere)
    try:
        with pytest.raises(ToolError):
            _delete(conn, radarr, code=code)
    finally:
        reset_caller(marker)
    assert _exists(conn, "m1")


def test_an_expired_code_does_not_delete(conn, admin):
    radarr = _films(conn, 1)
    code = _delete(conn, radarr, items=["m1"]).structured_content["code"]
    conn.execute("UPDATE mcp_confirmations SET expires_at = '2000-01-01T00:00:00+00:00'")
    conn.commit()

    with pytest.raises(ToolError):
        _delete(conn, radarr, code=code)
    assert _exists(conn, "m1")


def test_a_changed_state_refuses_and_leaves_the_code_unspent(conn, admin):
    radarr = _films(conn, 1)
    code = _delete(conn, radarr, items=["m1"]).structured_content["code"]
    conn.execute("UPDATE media_items SET file_size_bytes = 5 WHERE id = 'm1'")
    conn.commit()

    result = _delete(conn, radarr, code=code)

    assert result.is_error and "changed" in _text(result)
    assert _exists(conn, "m1")
    conn.execute("UPDATE media_items SET file_size_bytes = 1001 WHERE id = 'm1'")
    conn.commit()
    assert _delete(conn, radarr, code=code).structured_content["deleted"] == ["m1"]


def test_a_kept_title_gets_no_code_and_a_playing_one_waits_for_a_yes(conn, admin):
    radarr = _films(conn, 2)
    library.keep(item="m1", duration="30 days")
    kept = _delete(conn, radarr, items=["m1"])
    assert kept.structured_content["kept"] is True and "code" not in kept.structured_content

    playing = PlayingNow(frozenset({"m2"}), frozenset(), True)
    with patch.object(deletion, "playing_now", return_value=playing):
        held = _delete(conn, radarr, items=["m2"])
        assert held.structured_content["playing_now"] and "code" not in held.structured_content
        code = _delete(conn, radarr, items=["m2"], even_if_playing=True).structured_content["code"]
        done = _delete(conn, radarr, code=code)

    assert done.structured_content["deleted"] == ["m2"]


def test_a_batch_of_three_titles_uses_three_slots(conn, admin):
    radarr = _films(conn, 3)
    code = _delete(conn, radarr, items=["m1", "m2", "m3"]).structured_content["code"]

    done = _delete(conn, radarr, code=code)

    assert done.structured_content["deleted"] == ["m1", "m2", "m3"]
    assert deletion._USER_DELETES_WITHOUT_PASSWORD.remaining("alice") == 0


def test_over_the_allowance_the_link_is_returned_the_code_survives_and_a_password_unlocks_it(
    conn, admin
):
    radarr = _films(conn, 2)
    code = _delete(conn, radarr, items=["m1", "m2"]).structured_content["code"]
    for _ in range(2):  # the day's other deletes use up two of the three slots
        deletion._USER_DELETES_WITHOUT_PASSWORD.reserve("alice")

    blocked = _delete(conn, radarr, code=code)

    assert blocked.is_error
    link = f"https://media.example.test/oauth/reauth?c={admin.public_id}"
    assert link in _text(blocked) and "Re-enter your password" in _text(blocked)
    assert _exists(conn, "m1") and _exists(conn, "m2")

    assert store.grant_reauth(conn, admin.user_id, admin.public_id)
    done = _delete(conn, radarr, code=code)

    assert done.structured_content["deleted"] == ["m1", "m2"]


def test_a_preview_over_the_allowance_gives_the_link_and_no_code(conn, admin):
    radarr = _films(conn, 4)

    result = _delete(conn, radarr, items=["m1", "m2", "m3", "m4"])

    assert result.is_error and "/oauth/reauth?c=" in _text(result)
    assert conn.execute("SELECT COUNT(*) FROM mcp_confirmations").fetchone()[0] == 0


# --- nothing secret ------------------------------------------------------------------------


def test_no_result_carries_a_secret(conn, admin):
    radarr = _films(conn, 1)
    results = [
        library.library_list(),
        library.keep(item="m1", duration="forever"),
        _delete(conn, radarr, items=["m1"]),
        library.delete(items=["nope"]),
    ]
    wire = " ".join(
        _text(r) + json.dumps(r.structured_content or {}, default=str) for r in results
    ).lower()

    for secret in (SECRET, "correct-password", "token", "hash"):
        assert secret.lower() not in wire
