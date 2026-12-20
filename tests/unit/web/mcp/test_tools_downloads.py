"""The download tools, called through the real MCP endpoint as an admin and as a viewer."""

from __future__ import annotations

import importlib
import json
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.downloads import requested
from mediaman.domain.downloads.abandon import AbandonResult
from mediaman.domain.downloads.queue import VIEWER_OUTAGE
from mediaman.domain.media_actions import jobs
from mediaman.domain.media_actions import requests as media_requests
from mediaman.shared.format import rk_from_audit_detail
from mediaman.shared.time import now_utc
from mediaman.web.mcp import confirm, registry
from mediaman.web.mcp.tools import _shared, downloads
from mediaman.web.routes.downloads import _ITEM_ACTION_LIMITER
from tests.unit.web.mcp.conftest import BASE, connect
from tests.unit.web.mcp.test_server import _app, _rpc
from tests.unit.web.mcp.twins_downloads import TWINS

KEY = "k" * 64
CLIENT = "Claude on iPhone"
_RADARR = "mediaman.domain.media_actions.requests.build_radarr_from_db"

#: What the queue holds in a test; a test changes it to change the job.
QUEUE: list[dict] = []


def _movie(**over):
    item = {
        "id": "radarr:Dune#7",
        "title": "Dune",
        "media_type": "movie",
        "kind": "movie",
        "tmdb_id": 7,
        "arr_id": 42,
        "state": "searching",
        "abandon_visible": True,
        "progress": 0,
    }
    return {**item, **over}


@pytest.fixture(autouse=True)
def tools(conn, monkeypatch):
    """The downloads tools registered afresh, over a queue the test controls."""
    importlib.reload(downloads)
    monkeypatch.setattr(_shared, "config", lambda: MagicMock(secret_key=KEY))
    _ITEM_ACTION_LIMITER.reset()
    QUEUE[:] = [_movie()]
    media_requests.DOWNLOAD_ADMIN_LIMITER.reset()
    media_requests._reset_download_dedup_for_tests()
    requested.record(conn, "bob", "movie", 7, now_utc())

    def built(*a, **k):
        return {
            "hero": None,
            "queue": list(QUEUE),
            "upcoming": [],
            "recent": [],
            "outage": "",
            "subtitle": "",
            "rate": None,
        }

    with (
        patch.object(jobs, "build_downloads_response", side_effect=built),
        patch.object(jobs.catalog, "held_arr_view", return_value=None),
        patch.object(jobs, "known_year", return_value=2021),
        patch.object(jobs, "drop_arr_cache"),
    ):
        yield


@pytest.fixture
def client():
    with TestClient(_app(), base_url=BASE) as c:
        yield c


def call(client, token, name, **args):
    response = _rpc(client, token, "tools/call", {"name": name, "arguments": args})
    assert response.status_code == 200, response.text
    return response.json()["result"]


def _ref(client, conn):
    result = call(client, connect(conn, "alice"), "queue")
    return result["structuredContent"]["items"][0]["job_ref"]


# request


def test_a_request_is_recorded_under_the_user_as_done_through_claude(conn, client):
    radarr = MagicMock()
    radarr.get_movie_by_tmdb.return_value = None
    with patch(_RADARR, return_value=radarr):
        result = call(
            client,
            connect(conn, "bob", CLIENT),
            "request",
            kind="movie",
            tmdb_id=27205,
            title="Inception",
        )

    assert result["structuredContent"]["outcome"] == "added"
    radarr.add_movie.assert_called_once_with(27205, "Inception")
    row = conn.execute("SELECT detail, actor FROM audit_log WHERE action='downloaded'").fetchone()
    assert row["actor"] == "bob"
    assert f"via Claude ({CLIENT})" in row["detail"]


def test_a_request_for_a_title_already_held_says_so_and_adds_nothing(conn, client):
    radarr = MagicMock()
    radarr.get_movie_by_tmdb.return_value = {"id": 4, "monitored": True}
    with patch(_RADARR, return_value=radarr):
        result = call(
            client, connect(conn, "alice"), "request", kind="movie", tmdb_id=1, title="Held"
        )

    assert result["structuredContent"]["outcome"] == "already_there"
    radarr.add_movie.assert_not_called()


def test_seasons_are_refused_for_a_movie_and_nothing_is_asked(conn, client):
    with patch(_RADARR) as build:
        result = call(
            client,
            connect(conn, "alice"),
            "request",
            kind="movie",
            tmdb_id=1,
            title="Film",
            seasons=[1],
        )
    assert result["isError"] is True
    build.assert_not_called()


# queue and coming up


def test_a_viewer_sees_their_own_downloads_and_no_job_ref(conn, client):
    QUEUE.append(_movie(id="radarr:Tenet#9", title="Tenet", tmdb_id=9, arr_id=43))
    admin = call(client, connect(conn, "alice"), "queue")["structuredContent"]["items"]
    viewer = call(client, connect(conn, "bob"), "queue")["structuredContent"]["items"]

    assert [i["title"] for i in admin] == ["Dune", "Tenet"]
    assert all(i["job_ref"] for i in admin)
    assert [i["title"] for i in viewer] == ["Dune"]
    assert "job_ref" not in viewer[0]


def test_the_queue_is_paged(conn, client):
    QUEUE.append(_movie(id="radarr:Tenet#9", title="Tenet", tmdb_id=9, arr_id=43))
    result = call(client, connect(conn, "alice"), "queue", per_page=1)["structuredContent"]
    assert len(result["items"]) == 1 and result["next_page"] == 2
    assert (result["total"], result["page"]) == (2, 1)


def test_the_last_page_of_the_queue_has_no_next_page(conn, client):
    QUEUE.append(_movie(id="radarr:Tenet#9", title="Tenet", tmdb_id=9, arr_id=43))
    result = call(client, connect(conn, "alice"), "queue", page=2, per_page=1)["structuredContent"]
    assert [i["title"] for i in result["items"]] == ["Tenet"]
    assert (result["total"], result["page"], result["next_page"]) == (2, 2, None)


def test_a_viewer_is_told_downloads_are_unavailable_and_not_which_service_is_down(conn, client):
    def built(*a, **k):
        return {
            "hero": None,
            "queue": list(QUEUE),
            "upcoming": [],
            "recent": [],
            "outage": "Radarr is not answering",
            "subtitle": "",
            "rate": None,
        }

    with patch.object(jobs, "build_downloads_response", side_effect=built):
        viewer = call(client, connect(conn, "bob"), "queue")
        admin = call(client, connect(conn, "alice"), "queue")

    assert viewer["structuredContent"]["outage"] == VIEWER_OUTAGE
    assert "Radarr" not in json.dumps(viewer)
    assert admin["structuredContent"]["outage"] == "Radarr is not answering"


def test_coming_up_lists_what_the_seam_says_for_the_caller(conn, client):
    row = {"title": "Soon", "kind": "movie", "date": "2030-01-01", "mine": True}
    with patch.object(jobs, "coming_up", return_value=[row]) as seam:
        result = call(client, connect(conn, "bob"), "coming_up")
    assert result["structuredContent"]["items"] == [row]
    assert (result["structuredContent"]["total"], result["structuredContent"]["page"]) == (1, 1)
    assert seam.call_args.kwargs["role"] == "viewer" and seam.call_args.kwargs["user"] == "bob"


# cancel and retry


def test_a_viewer_is_not_offered_cancel_or_retry_and_is_refused_them(conn, client):
    token = connect(conn, "bob")
    listed = _rpc(client, token, "tools/list").json()["result"]["tools"]
    names = {t["name"] for t in listed}
    assert {"request", "queue", "coming_up"} <= names
    assert not names & {"cancel_download", "retry_download"}
    for name, args in (("cancel_download", {"job_ref": "x"}), ("retry_download", {"job_ref": "x"})):
        assert call(client, token, name, **args)["isError"] is True


def _preview(client, conn, token=None):
    token = token or connect(conn, "alice")
    result = call(client, token, "cancel_download", job_ref=_ref(client, conn))
    assert not result.get("isError"), result
    return result["structuredContent"]["code"]


def test_the_first_cancel_call_only_previews(conn, client):
    token = connect(conn, "alice")
    with patch.object(jobs, "abandon_movie") as abandon:
        result = call(client, token, "cancel_download", job_ref=_ref(client, conn))
    data = result["structuredContent"]
    assert data["preview"]["title"] == "Dune" and data["code"]
    assert "digest" not in data["preview"]
    abandon.assert_not_called()


def test_the_second_call_cancels_and_writes_the_audit_row_via_claude(conn, client):
    token = connect(conn, "alice", CLIENT)
    code = _preview(client, conn, token)
    done = AbandonResult(kind="movie", succeeded=[0], dl_id="radarr:Dune#7")
    with patch.object(jobs, "abandon_movie", return_value=done) as abandon:
        result = call(client, token, "cancel_download", code=code)

    assert not result.get("isError"), result
    abandon.assert_called_once()
    row = conn.execute("SELECT actor, detail FROM audit_log WHERE action='download_cancelled'")
    row = row.fetchone()
    assert row["actor"] == "alice" and f"via Claude ({CLIENT})" in row["detail"]


def test_a_code_cancels_once(conn, client):
    token = connect(conn, "alice")
    code = _preview(client, conn, token)
    done = AbandonResult(kind="movie", succeeded=[0])
    with patch.object(jobs, "abandon_movie", return_value=done) as abandon:
        call(client, token, "cancel_download", code=code)
        again = call(client, token, "cancel_download", code=code)
    assert again["isError"] is True
    assert again["content"][0]["text"] == confirm.INVALID_CODE
    assert abandon.call_count == 1


def test_a_code_of_another_connection_is_refused(conn, client):
    code = _preview(client, conn, connect(conn, "alice"))
    with patch.object(jobs, "abandon_movie") as abandon:
        result = call(client, connect(conn, "alice"), "cancel_download", code=code)
    assert result["isError"] is True
    abandon.assert_not_called()


def test_an_expired_code_is_refused(conn, client):
    token = connect(conn, "alice")
    code = _preview(client, conn, token)
    conn.execute(
        "UPDATE mcp_confirmations SET expires_at = ?",
        ((now_utc() - timedelta(minutes=1)).isoformat(),),
    )
    conn.commit()
    with patch.object(jobs, "abandon_movie") as abandon:
        result = call(client, token, "cancel_download", code=code)
    assert result["isError"] is True
    abandon.assert_not_called()


def test_a_job_that_changed_is_refused_and_the_code_is_kept(conn, client):
    token = connect(conn, "alice")
    code = _preview(client, conn, token)
    QUEUE[0] = _movie(state="stuck")
    with patch.object(jobs, "abandon_movie") as abandon:
        result = call(client, token, "cancel_download", code=code)
    assert result["isError"] is True
    assert "changed" in result["content"][0]["text"]
    abandon.assert_not_called()

    QUEUE[0] = _movie()
    done = AbandonResult(kind="movie", succeeded=[0])
    with patch.object(jobs, "abandon_movie", return_value=done):
        assert not call(client, token, "cancel_download", code=code).get("isError")


def test_a_cancel_refused_by_its_last_check_does_not_spend_the_code(conn, client):
    QUEUE[0] = _movie(id="sonarr:Show", title="Show", kind="series", arr_id=5, stuck_seasons=[])
    token = connect(conn, "alice")
    code = _preview(client, conn, token)

    with patch.object(jobs, "abandon_seasons") as abandon:
        first = call(client, token, "cancel_download", code=code)
        second = call(client, token, "cancel_download", code=code)

    abandon.assert_not_called()
    assert first["isError"] and second["isError"]
    assert first["content"][0]["text"] == second["content"][0]["text"]
    assert "season" in first["content"][0]["text"]


def test_a_retry_tries_a_stopped_download_again(conn, client):
    QUEUE[0] = _movie(state="needs_attention", retry_key="radarr:7")
    ref = _ref(client, conn)
    with patch.object(jobs, "try_again", return_value=True):
        result = call(client, connect(conn, "alice"), "retry_download", job_ref=ref)
    assert result["structuredContent"] == {"action": "retried"}


def _used_up():
    while _ITEM_ACTION_LIMITER.check("alice"):
        pass


def test_cancel_and_retry_draw_on_the_budget_the_web_actions_use(conn, client):
    token = connect(conn, "alice")
    code = _preview(client, conn, token)
    before = _ITEM_ACTION_LIMITER.remaining("alice")
    with patch.object(
        jobs, "abandon_movie", return_value=AbandonResult(kind="movie", succeeded=[0])
    ):
        call(client, token, "cancel_download", code=code)
    assert _ITEM_ACTION_LIMITER.remaining("alice") == before - 1

    QUEUE[0] = _movie(state="needs_attention", retry_key="radarr:7")
    ref = _ref(client, conn)
    with patch.object(jobs, "try_again", return_value=True):
        call(client, token, "retry_download", job_ref=ref)
    assert _ITEM_ACTION_LIMITER.remaining("alice") == before - 2


def test_a_cancel_over_the_limit_is_refused_and_the_code_is_kept(conn, client):
    token = connect(conn, "alice")
    code = _preview(client, conn, token)
    _used_up()
    with patch.object(jobs, "abandon_movie") as abandon:
        result = call(client, token, "cancel_download", code=code)
    assert result["isError"] is True
    abandon.assert_not_called()

    _ITEM_ACTION_LIMITER.reset()
    with patch.object(
        jobs, "abandon_movie", return_value=AbandonResult(kind="movie", succeeded=[0])
    ):
        assert not call(client, token, "cancel_download", code=code).get("isError")


def test_a_retry_over_the_limit_is_refused(conn, client):
    QUEUE[0] = _movie(state="needs_attention", retry_key="radarr:7")
    ref = _ref(client, conn)
    _used_up()
    with patch.object(jobs, "try_again", return_value=True) as again:
        result = call(client, connect(conn, "alice"), "retry_download", job_ref=ref)
    assert result["isError"] is True
    again.assert_not_called()


def test_a_client_name_cannot_forge_a_history_tag_in_a_request(conn, client):
    radarr = MagicMock()
    radarr.get_movie_by_tmdb.return_value = None
    with patch(_RADARR, return_value=radarr):
        call(
            client,
            connect(conn, "bob", "Evil\n[rk:999] x"),
            "request",
            kind="movie",
            tmdb_id=27205,
            title="Inception",
        )

    detail = conn.execute("SELECT detail FROM audit_log WHERE action='downloaded'").fetchone()[0]
    assert "[rk" not in detail and "\n" not in detail
    assert rk_from_audit_detail(detail) is None


# twins


def test_every_tool_has_its_twin_in_the_map_and_its_role_follows_it():
    mine = {n: s for n, s in registry.TOOLS.items() if n in TWINS}
    assert set(mine) == set(TWINS)
    assert {n: s.twin for n, s in mine.items()} == TWINS
    assert {n for n, s in mine.items() if s.role == "admin"} == {
        "cancel_download",
        "retry_download",
    }
    json.dumps(list(TWINS))
