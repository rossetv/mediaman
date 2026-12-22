"""The download tools, called through the real MCP endpoint as an admin and as a viewer."""

from __future__ import annotations

import importlib
import json
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.downloads import queue as dl_queue
from mediaman.domain.downloads import requested
from mediaman.domain.downloads.queue import VIEWER_OUTAGE
from mediaman.domain.engine import current
from mediaman.domain.engine.api import QueueStatus, Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.media_actions import jobs
from mediaman.domain.media_actions import requests as media_requests
from mediaman.shared.format import rk_from_audit_detail
from mediaman.shared.time import now_utc
from mediaman.web.mcp import confirm, registry
from mediaman.web.mcp.tools import _shared, downloads
from mediaman.web.routes.downloads_act import _ITEM_ACTION_LIMITER
from tests.unit.web.mcp.conftest import BASE, connect
from tests.unit.web.mcp.test_server import _app, _rpc
from tests.unit.web.mcp.twins_downloads import TWINS

KEY = "k" * 64
CLIENT = "Claude on iPhone"
DUNE, TENET, INCEPTION = (TitleKey("movie", n) for n in (7, 9, 27205))


@pytest.fixture(autouse=True)
def engine(monkeypatch):
    """The engine on, searching for Dune and Tenet long enough that a cancel is offered."""
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    fake = FakeEngine(now=now_utc() - timedelta(hours=11))
    fake.know_movie(DUNE.tmdb_id, "Dune", year=2021)
    fake.know_movie(TENET.tmdb_id, "Tenet", year=2020)
    fake.know_movie(INCEPTION.tmdb_id, "Inception", year=2010)
    fake.add_title(DUNE)
    fake.add_title(TENET)
    monkeypatch.setattr(current, "_published", [fake])
    dl_queue._reset_previous_queue()
    yield fake
    dl_queue._reset_previous_queue()


@pytest.fixture(autouse=True)
def tools(conn, monkeypatch):
    """The downloads tools registered afresh; Dune is bob's."""
    importlib.reload(downloads)
    monkeypatch.setattr(_shared, "config", lambda: MagicMock(secret_key=KEY))
    _ITEM_ACTION_LIMITER.reset()
    media_requests.DOWNLOAD_ADMIN_LIMITER.reset()
    media_requests._reset_download_dedup_for_tests()
    requested.record(conn, "bob", "movie", DUNE.tmdb_id, now_utc())
    with patch.object(jobs, "known_year", return_value=2021):
        yield


def _listed(monkeypatch, outage: str | None = None, **changes):
    """The queue as it is built, with *changes* to every download and *outage* said of it."""
    real = jobs.build_downloads_response

    def built(*a, **k):
        data = real(*a, **k)
        hero = [data["hero"]] if data["hero"] else []
        for item in [*hero, *data["queue"], *data["upcoming"]]:
            item.update(changes)
        return data if outage is None else {**data, "outage": outage}

    monkeypatch.setattr(jobs, "build_downloads_response", built)
    return lambda: monkeypatch.setattr(jobs, "build_downloads_response", real)


def _wanted(engine, key=DUNE) -> bool:
    return engine.states([key])[key].status.value != "not_wanted"


def _held(engine, key) -> str:
    """A download of *key* that waits for a person; its ref."""
    engine.offer(Release(key, "g", 1, "Indexer A", "Release.1080p", "Bluray-1080p", 1000, 1))
    engine.run_searches()
    ref = next(
        q.ref for q in engine.queue() if q.key == key and q.status is not QueueStatus.SEARCHING
    )
    engine.hold(ref, "no video in it")
    return ref


def _refs(engine) -> list[str]:
    return [q.ref for q in engine.queue()]


@pytest.fixture
def client():
    with TestClient(_app(), base_url=BASE) as c:
        yield c


def call(client, token, name, **args):
    response = _rpc(client, token, "tools/call", {"name": name, "arguments": args})
    assert response.status_code == 200, response.text
    return response.json()["result"]


def _ref(client, conn, title="Dune"):
    result = call(client, connect(conn, "alice"), "queue")
    return next(i["job_ref"] for i in result["structuredContent"]["items"] if i["title"] == title)


# request


def test_a_request_is_recorded_under_the_user_as_done_through_claude(conn, client, engine):
    result = call(
        client,
        connect(conn, "bob", CLIENT),
        "request",
        kind="movie",
        tmdb_id=INCEPTION.tmdb_id,
        title="Inception",
    )

    assert result["structuredContent"]["outcome"] == "added"
    assert _wanted(engine, INCEPTION)
    row = conn.execute("SELECT detail, actor FROM audit_log WHERE action='downloaded'").fetchone()
    assert row["actor"] == "bob"
    assert f"via Claude ({CLIENT})" in row["detail"]


def test_a_request_for_a_title_already_held_says_so(conn, client):
    result = call(client, connect(conn, "alice"), "request", kind="movie", tmdb_id=7, title="Dune")

    assert result["structuredContent"]["outcome"] == "already_there"


def test_seasons_are_refused_for_a_movie_and_nothing_is_asked(conn, client, engine):
    result = call(
        client,
        connect(conn, "alice"),
        "request",
        kind="movie",
        tmdb_id=INCEPTION.tmdb_id,
        title="Film",
        seasons=[1],
    )
    assert result["isError"] is True
    assert INCEPTION not in engine.states([INCEPTION])


# queue and coming up


def test_a_viewer_sees_their_own_downloads_and_no_job_ref(conn, client):
    admin = call(client, connect(conn, "alice"), "queue")["structuredContent"]["items"]
    viewer = call(client, connect(conn, "bob"), "queue")["structuredContent"]["items"]

    assert sorted(i["title"] for i in admin) == ["Dune", "Tenet"]
    assert all(i["job_ref"] for i in admin)
    assert [i["title"] for i in viewer] == ["Dune"]
    assert "job_ref" not in viewer[0]


def test_the_queue_is_paged(conn, client):
    result = call(client, connect(conn, "alice"), "queue", per_page=1)["structuredContent"]
    assert len(result["items"]) == 1 and result["next_page"] == 2
    assert (result["total"], result["page"]) == (2, 1)


def test_the_last_page_of_the_queue_has_no_next_page(conn, client):
    result = call(client, connect(conn, "alice"), "queue", page=2, per_page=1)["structuredContent"]
    assert len(result["items"]) == 1
    assert (result["total"], result["page"], result["next_page"]) == (2, 2, None)


def test_a_viewer_is_told_downloads_are_unavailable_and_not_what_is_down(conn, client, monkeypatch):
    down = "The download client is not answering"
    _listed(monkeypatch, outage=down)

    viewer = call(client, connect(conn, "bob"), "queue")
    admin = call(client, connect(conn, "alice"), "queue")

    assert viewer["structuredContent"]["outage"] == VIEWER_OUTAGE
    assert down not in json.dumps(viewer)
    assert admin["structuredContent"]["outage"] == down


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


def test_the_first_cancel_call_only_previews(conn, client, engine):
    token = connect(conn, "alice")

    result = call(client, token, "cancel_download", job_ref=_ref(client, conn))

    data = result["structuredContent"]
    assert data["preview"]["title"] == "Dune" and data["code"]
    assert "digest" not in data["preview"]
    assert _wanted(engine)


def test_the_second_call_cancels_and_writes_the_audit_row_via_claude(conn, client, engine):
    token = connect(conn, "alice", CLIENT)
    code = _preview(client, conn, token)

    result = call(client, token, "cancel_download", code=code)

    assert not result.get("isError"), result
    assert not _wanted(engine) and _wanted(engine, TENET)
    row = conn.execute("SELECT actor, detail FROM audit_log WHERE action='download_cancelled'")
    row = row.fetchone()
    assert row["actor"] == "alice" and f"via Claude ({CLIENT})" in row["detail"]


def test_a_code_cancels_once(conn, client):
    token = connect(conn, "alice")
    code = _preview(client, conn, token)

    call(client, token, "cancel_download", code=code)
    again = call(client, token, "cancel_download", code=code)

    assert again["isError"] is True
    assert again["content"][0]["text"] == confirm.INVALID_CODE


def test_a_code_of_another_connection_is_refused(conn, client, engine):
    code = _preview(client, conn, connect(conn, "alice"))

    result = call(client, connect(conn, "alice"), "cancel_download", code=code)

    assert result["isError"] is True
    assert _wanted(engine)


def test_an_expired_code_is_refused(conn, client, engine):
    token = connect(conn, "alice")
    code = _preview(client, conn, token)
    conn.execute(
        "UPDATE mcp_confirmations SET expires_at = ?",
        ((now_utc() - timedelta(minutes=1)).isoformat(),),
    )
    conn.commit()

    result = call(client, token, "cancel_download", code=code)

    assert result["isError"] is True
    assert _wanted(engine)


def test_a_job_that_changed_is_refused_and_the_code_is_kept(conn, client, engine, monkeypatch):
    token = connect(conn, "alice")
    code = _preview(client, conn, token)
    restore = _listed(monkeypatch, state="upcoming")

    result = call(client, token, "cancel_download", code=code)

    assert result["isError"] is True
    assert "changed" in result["content"][0]["text"]
    assert _wanted(engine)

    restore()
    assert not call(client, token, "cancel_download", code=code).get("isError")


def test_a_cancel_refused_by_its_last_check_does_not_spend_the_code(conn, client, monkeypatch):
    token = connect(conn, "alice")
    ref = _ref(client, conn)
    _listed(monkeypatch, kind="series", media_type="series", stuck_seasons=[])
    preview = call(client, token, "cancel_download", job_ref=ref)
    code = preview["structuredContent"]["code"]

    first = call(client, token, "cancel_download", code=code)
    second = call(client, token, "cancel_download", code=code)

    assert first["isError"] and second["isError"]
    assert first["content"][0]["text"] == second["content"][0]["text"]
    assert "season" in first["content"][0]["text"]


def test_a_retry_tries_a_stopped_download_again(conn, client, engine):
    held = _held(engine, DUNE)

    result = call(client, connect(conn, "alice"), "retry_download", job_ref=_ref(client, conn))

    assert result["structuredContent"] == {"action": "retried"}
    assert held not in _refs(engine)


def _used_up():
    while _ITEM_ACTION_LIMITER.check("alice"):
        pass


def test_cancel_and_retry_draw_on_the_budget_the_web_actions_use(conn, client, engine):
    token = connect(conn, "alice")
    code = _preview(client, conn, token)
    before = _ITEM_ACTION_LIMITER.remaining("alice")

    call(client, token, "cancel_download", code=code)

    assert _ITEM_ACTION_LIMITER.remaining("alice") == before - 1
    _held(engine, TENET)
    call(client, token, "retry_download", job_ref=_ref(client, conn, "Tenet"))
    assert _ITEM_ACTION_LIMITER.remaining("alice") == before - 2


def test_a_cancel_over_the_limit_is_refused_and_the_code_is_kept(conn, client, engine):
    token = connect(conn, "alice")
    code = _preview(client, conn, token)
    _used_up()

    result = call(client, token, "cancel_download", code=code)

    assert result["isError"] is True
    assert _wanted(engine)
    _ITEM_ACTION_LIMITER.reset()
    assert not call(client, token, "cancel_download", code=code).get("isError")


def test_a_retry_over_the_limit_is_refused(conn, client, engine):
    held = _held(engine, DUNE)
    ref = _ref(client, conn)
    _used_up()

    result = call(client, connect(conn, "alice"), "retry_download", job_ref=ref)

    assert result["isError"] is True
    assert held in _refs(engine)


def test_a_kept_download_is_listed_as_one_and_cancel_removes_it_after_saying_so(
    conn, client, engine
):
    ref = _held(engine, DUNE)
    engine.fail_unplaced(ref)
    token = connect(conn, "alice")

    listed = call(client, token, "queue")["structuredContent"]["items"]
    (kept,) = [i for i in listed if i.get("kept")]
    preview = call(client, token, "cancel_download", job_ref=kept["job_ref"])["structuredContent"]
    assert preview["preview"]["deletes_video"] is True
    assert [q.ref for q in engine.kept_downloads()] == [ref]

    done = call(client, token, "cancel_download", code=preview["code"])

    assert not done.get("isError"), done
    assert engine.kept_downloads() == ()


def test_a_client_name_cannot_forge_a_history_tag_in_a_request(conn, client):
    call(
        client,
        connect(conn, "bob", "Evil\n[rk:999] x"),
        "request",
        kind="movie",
        tmdb_id=INCEPTION.tmdb_id,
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
