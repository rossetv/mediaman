"""Settings, Downloading: the read, the check, putting a notice away and switching NZBGet.

NZBGet and the indexers are stand-ins at the HTTP layer; every name, address and secret here
is made up.
"""

from __future__ import annotations

import json
import logging
import threading
import time

import pytest
import requests
from fastapi.testclient import TestClient

from mediaman.domain.engine import config_store, health_check, news_server, read_cache, state
from mediaman.domain.engine.clients import checks, nzbget_setup
from mediaman.domain.engine.indexers import search
from mediaman.domain.engine.indexers.search import IndexerOutcome
from mediaman.domain.engine.indexers.status import IndexerStatusService
from mediaman.domain.engine.library import presence, store
from mediaman.domain.engine.live.config import DbStatusStore
from mediaman.domain.library import activity
from mediaman.platform.rate_limit.instances import SETTINGS_WRITE_LIMITER
from mediaman.platform.storage import disk_reads
from mediaman.platform.storage.disk_reads import DiskReads
from mediaman.web.routes.settings import engine_downloading
from mediaman.web.routes.settings import router as settings_router
from tests.helpers.factories import insert_settings

KEY = "indexer-secret-0123"
PASSWORD = "client-secret-0123"
NEWS_PASSWORD = "news-secret-0123"
NOW = "2026-01-01T12:00:00+00:00"

CAPS = (
    '<caps><searching><search available="yes" supportedParams="q"/>'
    '<tv-search available="yes" supportedParams="q"/>'
    '<movie-search available="yes" supportedParams="q"/></searching></caps>'
)
EMPTY = "<rss><channel></channel></rss>"


class StandIns:
    """What answers on the network: one NZBGet, and indexers by host."""

    def __init__(self, fake_response, downloads):
        self._response = fake_response
        self.asked: list[str] = []
        self.version = "25.4"
        self.status: dict[str, object] = {"DownloadPaused": False}
        self.config = {
            "ControlPassword": PASSWORD,
            "Server1.Password": NEWS_PASSWORD,
            "KeepHistory": "30",
            "Category1.Name": "mm-movies",
            "Category1.DestDir": f"{downloads}/films",
            "Category2.Name": "mm-tv",
            "Category2.DestDir": f"{downloads}/tv",
        }
        #: Set to make every NZBGet call raise it.
        self.broken: BaseException | None = None
        #: Set to make NZBGet's settings come back as this text.
        self.garbled: str | None = None
        #: The kind of search each indexer was asked for.
        self.searched: list[str] = []
        #: Hosts of indexers that refuse their key, and of those that never answer.
        self.refusing: set[str] = set()
        self.hanging: set[str] = set()
        #: Hosts nothing can be reached at, and hosts whose limit is used up.
        self.gone: set[str] = set()
        self.limited: set[str] = set()
        #: Set to make NZBGet refuse the login.
        self.turned_away = False
        self.release = threading.Event()

    def __call__(self, method, url, **kwargs):
        if url.endswith("/jsonrpc"):
            return self._nzbget(kwargs["json"]["method"])
        host = url.split("/")[2]
        self.asked.append(host)
        if host in self.hanging:
            self.release.wait(30)
            # It never answers: an answer once the test is over would be followed by a request
            # that nothing stands in for any more.
            raise RuntimeError("the indexer hung")
        if host in self.gone:
            raise requests.ConnectionError("unreachable")
        if host in self.limited:
            said = '<error code="500" description="Request limit reached"/>'
        elif host in self.refusing:
            said = f'<error code="100" description="bad key {kwargs["params"]["apikey"]}"/>'
        else:
            if kwargs["params"]["t"] != "caps":
                self.searched.append(kwargs["params"]["t"])
            said = CAPS if kwargs["params"]["t"] == "caps" else EMPTY
        response = self._response(content=said.encode())
        # A request with a deadline reads the socket itself.
        response.raw.read1.side_effect = [said.encode(), b""]
        return response

    def _nzbget(self, method):
        self.asked.append(method)
        if self.turned_away:
            return self._response(status=401)
        if self.broken is not None:
            raise self.broken
        if method == "config" and self.garbled is not None:
            return self._response(content=self.garbled.encode(), text=self.garbled)
        if method == "resumedownload":
            self.status["DownloadPaused"] = False
            return self._response(json_data={"result": True})
        options = [{"Name": name, "Value": value} for name, value in self.config.items()]
        results = {
            "status": self.status,
            "version": self.version,
            "history": [],
            "editqueue": False,
        }
        return self._response(json_data={"result": results.get(method, options)})


@pytest.fixture(autouse=True)
def _engine_on(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    read_cache.forget_all()


@pytest.fixture
def folders(tmp_path, monkeypatch):
    """The library folders and the folders NZBGet puts finished downloads in."""
    for name in ("films", "tv", "downloads/films", "downloads/tv"):
        (tmp_path / name).mkdir(parents=True)
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    return tmp_path


@pytest.fixture
def net(fake_http, fake_response, folders):
    stand_ins = StandIns(fake_response, folders / "downloads")
    fake_http.handler(stand_ins)
    yield stand_ins
    stand_ins.release.set()


class _Running:
    """A running engine, as far as the page asks it."""

    def indexer_answered(self, *answer):
        IndexerStatusService(DbStatusStore()).answered(*answer)

    def indexers_changed(self):
        pass

    def client_read_at(self):
        return None

    def client_resumed(self):
        self.resumed = True


@pytest.fixture
def api(app_factory, authed_client, conn, net):
    app = app_factory(settings_router, conn=conn, state_extras={"engine": _Running()})
    return authed_client(app, conn, with_reauth=True)


def _indexer(conn, secret_key, host="one.example", **kw):
    return config_store.add_indexer(
        conn,
        secret_key,
        name=host,
        base_url=f"https://{host}",
        api_key=KEY,
        now=NOW,
        **kw,
    )


def _client(conn, secret_key, **kw):
    fields = {"name": "NZBGet", "url": "http://nzbget.example:6789", "username": "mediaman"} | kw
    return config_store.add_client(conn, secret_key, kind="nzbget", password=PASSWORD, **fields)


def _library(conn, folders, kind, name):
    root = store.add_root_folder(conn, kind, str(folders / name), NOW)
    config_store.set_library_settings(conn, name, kind=kind, root_folder_id=root)


@pytest.fixture
def working(conn, secret_key, folders):
    """One indexer, NZBGet and a library of films and of TV."""
    insert_settings(conn, tmdb_read_token="tmdb-token")
    ids = {"indexer": _indexer(conn, secret_key), "client": _client(conn, secret_key)}
    _library(conn, folders, "movie", "films")
    _library(conn, folders, "tv", "tv")
    return ids


def _read(api):
    response = api.get("/api/engine/downloading")
    assert response.status_code == 200, response.text
    return response.json()


def _check(api, **body):
    response = api.post("/api/engine/downloading/check", json=body or {"what": "all"})
    assert response.status_code == 200, response.text
    return response.json()


def _codes(body):
    return [p["code"] for p in body["problems"]]


def _libraries(body):
    return {lib["kind"]: lib for lib in body["libraries"]}


def _fail(conn, indexer_id, reason):
    IndexerStatusService(DbStatusStore(lambda: conn)).record_failure(indexer_id, reason)


def _grab(conn, client_id, tracking_id="t1", held=None):
    show = store.add_series(conn, tmdb_id=9, title="Harbour Lights", now=NOW)
    episode = store.add_episode(conn, show, 1, 3)
    conn.commit()
    state.begin_grab(
        conn, tracking_id=tracking_id, kind="tv", title_id=show,
        release_title="Harbour.Lights.S01E03-GRP", origin="press", now=NOW,
        episode_ids=[episode], client_id=client_id, client_job_id="7",
    )  # fmt: skip
    if held:
        conn.execute(
            "UPDATE engine_grabs SET state = 'held', our_fault = 1, last_error = ?", (held,)
        )
        conn.commit()


# --- the door ---


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/engine/downloading"),
        ("post", "/api/engine/downloading/check"),
        ("post", "/api/engine/downloading/reread"),
        ("post", "/api/engine/downloading/put-away"),
        ("post", "/api/engine/downloading/resume"),
        ("post", "/api/engine/downloading/categories"),
        ("post", "/api/engine/downloading/stop-renaming"),
        ("post", "/api/engine/clients/1/use"),
    ],
)
def test_the_routes_refuse_a_stranger_and_are_absent_with_the_engine_off(
    api, app_factory, conn, monkeypatch, method, path
):
    stranger = TestClient(app_factory(settings_router, conn=conn))
    assert getattr(stranger, method)(path).status_code == 401
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    assert getattr(api, method)(path).status_code == 404


# --- the read ---


def test_a_working_setup_has_no_problems(api, working, folders):
    body = _read(api)
    assert body["problems"] == []
    assert (body["nzbget"]["state"], body["indexers"][0]["state"]) == ("ok", "new")
    assert {kind: lib["state"] for kind, lib in _libraries(body).items()} == {
        "movie": "ok",
        "tv": "ok",
        "anime": "with_tv",
    }
    assert _libraries(body)["tv"]["dest_dir"] == f"{folders}/tv/.mediaman-incoming/mm-tv"


def test_the_read_writes_nothing_asks_no_indexer_and_reads_nzbgets_settings_once(
    api, working, conn, net, folders
):
    (folders / "downloads" / "tv").rmdir()
    written = conn.total_changes
    _read(api)
    _read(api)
    assert net.asked == ["status", "config", "status"]
    assert conn.total_changes == written
    assert not (folders / "downloads" / "tv").exists()


def test_a_person_back_from_nzbget_has_its_settings_read_afresh(api, working, net):
    assert _codes(_read(api)) == []
    net.config["RenameAfterUnpack"] = "yes"
    assert _codes(_read(api)) == []  # still remembered
    assert api.post("/api/engine/downloading/reread").status_code == 200
    assert _codes(_read(api)) == ["nzbget_renames"]


def test_reading_afresh_has_a_limit_of_its_own_that_going_between_tabs_never_meets(api, working):
    while SETTINGS_WRITE_LIMITER.check("admin"):
        pass

    answers = [api.post("/api/engine/downloading/reread").status_code for _ in range(61)]

    assert answers == [200] * 60 + [429]


def test_nothing_is_said_fine_while_there_is_no_nzbget(api, conn, secret_key):
    body = _read(api)
    assert body["nzbget"] is None and body["state"] != "ready"
    assert _libraries(body)["movie"]["state"] == "no_folder"
    assert "no_folders" in _codes(body)


def test_an_nzbget_that_never_answered_is_told_apart_from_one_that_stopped(api, working, conn, net):
    net.broken = requests.ConnectionError("refused")
    assert _codes(_read(api)) == ["nzbget_never"]
    _grab(conn, working["client"])
    body = _read(api)
    assert (body["state"], _codes(body)) == ("stop", ["nzbget_down"])
    assert _libraries(body)["tv"]["state"] == "unknown"


def test_an_nzbget_that_hangs_holds_no_page_and_is_asked_once(
    api, working, net, monkeypatch, fake_http
):
    monkeypatch.setattr(health_check, "PROBE_SECONDS", 0.05)
    calls = []

    def hang(method, url, **kwargs):
        calls.append(url)
        net.release.wait(5)
        raise requests.ConnectionError("gone")

    fake_http.handler(hang)
    assert _codes(_read(api)) == ["nzbget_never"]
    assert _codes(_read(api)) == ["nzbget_never"]
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda net: net.status.update(DownloadPaused=True), "nzbget_paused"),
        (lambda net: net.config.update(KeepHistory="0"), "nzbget_no_history"),
    ],
)
def test_an_nzbget_that_answers_and_still_cannot_download_is_told(api, working, net, change, code):
    change(net)
    body = _read(api)
    assert (body["state"], _codes(body), body["nzbget"]["state"]) == ("stop", [code], code)


def test_a_password_that_cannot_be_opened_is_told_and_nzbget_is_not_asked(api, working, conn, net):
    conn.execute("UPDATE engine_download_clients SET password = 'damaged'")
    conn.commit()
    body = _read(api)
    assert _codes(body) == ["nzbget_password_unreadable"]
    assert net.asked == []


def test_a_library_is_told_by_what_is_wrong_with_it(api, working, conn, net, folders):
    net.config["Category1.Name"] = "something-else"
    net.config["Category2.DestDir"] = "/elsewhere/tv"
    body = _read(api)
    libraries = _libraries(body)
    assert libraries["movie"]["state"] == "category_missing"
    assert libraries["tv"]["state"] == "folder_unseen"
    unseen = next(p for p in body["problems"] if p["code"] == "folder_unseen")
    assert unseen["path"] == "/elsewhere/tv"
    assert body["state"] == "stop"


def test_folder_names_turn_nzbgets_folder_into_ours_and_ours_into_nzbgets(
    api, working, conn, net, folders
):
    net.config["Category2.DestDir"] = "/theirs/downloads/tv"
    config_store.add_path_mapping(conn, working["client"], "/theirs", str(folders))
    body = _read(api)
    assert body["problems"] == []
    assert _libraries(body)["tv"]["dest_dir"] == "/theirs/tv/.mediaman-incoming/mm-tv"


def test_a_library_folder_that_is_gone_or_may_not_be_deleted_from_is_told(
    api, working, folders, monkeypatch
):
    (folders / "films").rmdir()
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(folders / "downloads"))
    body = _read(api)
    assert _libraries(body)["movie"]["state"] == "library_away"
    refused = next(p for p in body["problems"] if p["code"] == "may_not_delete")
    assert refused["kinds"] == ["movie", "tv"]


def test_an_indexer_row_says_what_it_used_and_what_stops_it(api, working, conn, secret_key):
    full = _indexer(conn, secret_key, "two.example", daily_query_limit=1, priority=1)
    IndexerStatusService(DbStatusStore(lambda: conn)).record_query(full)
    _fail(conn, working["indexer"], "NewznabIndexerError: it broke")
    body = _read(api)
    rows = {row["id"]: row for row in body["indexers"]}
    assert [row["id"] for row in body["indexers"]] == [full, working["indexer"]]
    assert rows[full]["state"] == "indexer_used_up"
    assert rows[full]["used"] == {"searches": 1, "downloads": 0}
    assert rows[working["indexer"]]["state"] == "indexer_fault"
    assert rows[working["indexer"]]["since"] is not None


def test_an_indexer_whose_key_cannot_be_opened_is_told(api, working, conn):
    conn.execute("UPDATE engine_indexers SET api_key = 'damaged'")
    conn.commit()
    assert _read(api)["indexers"][0]["state"] == "indexer_key_unreadable"


def test_held_downloads_say_their_kind(api, working, conn):
    _grab(conn, working["client"], held="no room")
    assert _read(api)["held"] == [
        {"kind": "tv", "title": "Harbour Lights", "episodes": ["S01E03"], "reason": "no room"}
    ]


def test_an_engine_that_did_not_start_is_told(app_factory, authed_client, conn, working, net):
    app = app_factory(settings_router, conn=conn, state_extras={"engine": None})
    body = _read(authed_client(app, conn))
    assert (body["state"], _codes(body)) == ("stop", ["not_started"])


def test_a_library_whose_files_would_be_copied_is_told_from_the_last_check(
    api, working, monkeypatch
):
    slower = checks.CheckResult(checks.Level.SLOWER, "copied", "mm-tv")
    monkeypatch.setattr(checks, "check_nzbget", lambda *_args: [slower])
    assert _libraries(_read(api))["tv"]["state"] == "ok"
    body = _check(api, what="nzbget")
    assert (_libraries(body)["tv"]["state"], _libraries(body)["movie"]["state"]) == ("slow", "ok")
    assert _libraries(_read(api))["tv"]["state"] == "slow"

    def gives_up(*_args):
        raise OSError("the disk went away")

    monkeypatch.setattr(checks, "check_nzbget", gives_up)
    assert _libraries(_check(api, what="nzbget"))["tv"]["state"] == "slow"


@pytest.mark.parametrize(
    ("version", "password", "offered"),
    [("25.4", PASSWORD, True), ("21.1", PASSWORD, False), ("25.4", "***", False)],
)
def test_changing_nzbgets_settings_is_offered_only_where_it_can_be_done(
    api, working, net, version, password, offered
):
    net.version = version
    net.config["ControlPassword"] = password
    net.config["Category2.Name"] = "something-else"
    nzbget = _read(api)["nzbget"]
    assert (nzbget["can_add_categories"], nzbget["can_stop_renaming"]) == (offered, False)
    net.config["RenameAfterUnpack"] = "yes"
    read_cache.forget_all()
    assert _read(api)["nzbget"]["can_stop_renaming"] is offered


@pytest.mark.parametrize("value", ["yes", "no", None])
def test_an_nzbget_that_renames_what_it_unpacks_is_told_from_the_settings_already_read(
    api, working, net, value
):
    if value is not None:
        net.config["RenameAfterUnpack"] = value
    body = _read(api)
    assert net.asked.count("config") == 1
    if value == "yes":
        assert (body["state"], _codes(body)) == ("care", ["nzbget_renames"])
        assert body["nzbget"]["state"] == "nzbget_renames"
    else:
        assert (body["state"], _codes(body)) == ("ready", [])


# --- secrets ---


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "garbled",
        "broken",
    ],
)
def test_no_key_and_nothing_of_nzbgets_settings_reaches_an_answer_a_log_or_the_memory(
    api, working, net, conn, caplog, fault
):
    caplog.set_level(logging.DEBUG)
    net.refusing.add("one.example")
    if fault == "garbled":
        net.garbled = f"not json: {PASSWORD} {NEWS_PASSWORD}"
    elif fault == "broken":
        net.broken = requests.ConnectionError(f"{PASSWORD} {NEWS_PASSWORD}")
    said = json.dumps([_check(api), _read(api)])
    kept = "".join(str(row[0]) for row in conn.execute("SELECT value FROM engine_meta"))
    everywhere = said + caplog.text + repr(read_cache._kept) + kept
    for secret in (KEY, PASSWORD, NEWS_PASSWORD):
        assert secret not in everywhere


# --- the check ---


def test_a_check_keeps_a_refusal_as_a_search_would(api, working, net, conn):
    net.refusing.add("one.example")
    body = _check(api)
    assert body["checked"] == ["nzbget", f"indexer-{working['indexer']}"]
    assert body["indexers"][0]["state"] == "indexer_key"
    kept = config_store.get_indexer_status(conn, working["indexer"])
    assert (kept["last_failure_reason"], kept["query_count"]) == ("credentials refused", 1)


@pytest.mark.parametrize(
    ("categories", "kind"), [([2000, 2040], "movie"), ([2000, 5000], "tvsearch"), ([], "tvsearch")]
)
def test_a_check_searches_an_indexer_for_the_kind_its_categories_are(
    api, working, conn, secret_key, net, categories, kind
):
    config_store.update_indexer(conn, secret_key, working["indexer"], categories=categories)
    _check(api, what="indexer", id=working["indexer"])
    assert net.searched == [kind]


@pytest.mark.parametrize("noted", [True, False])
def test_a_check_reaches_an_inside_address_only_for_an_indexer_noted_as_inside(
    api, working, conn, secret_key, net, noted
):
    indexer = working["indexer"]
    config_store.update_indexer(conn, secret_key, indexer, base_url="http://10.0.0.5:9117")
    conn.execute("UPDATE engine_indexers SET inside_address = ?", (noted,))
    conn.commit()

    _check(api, what="indexer", id=indexer)

    assert ("10.0.0.5:9117" in net.asked) is noted


def test_a_passed_check_ends_the_rest_and_keeps_the_days_counts(api, working, conn):
    status = IndexerStatusService(DbStatusStore(lambda: conn))
    status.record_query(working["indexer"])
    _fail(conn, working["indexer"], "timeout")
    body = _check(api, what="indexer", id=working["indexer"])
    assert body["problems"] == []
    assert body["indexers"][0]["used"]["searches"] == 2
    kept = status.get(working["indexer"])
    assert (kept.failure_count, kept.disabled_until, kept.initial_failure) == (0, None, None)


def test_a_passed_check_of_nzbget_is_remembered_as_having_worked(api, working, net):
    body = _check(api, what="nzbget")
    assert body["checked"] == ["nzbget"]
    assert body["nzbget"]["worked"] and body["nzbget"]["answered_at"]
    net.broken = requests.ConnectionError("refused")
    assert _codes(_read(api)) == ["nzbget_down"]


def test_a_check_leaves_out_an_indexer_that_is_used_up_or_switched_off(
    api, working, conn, secret_key, net
):
    full = _indexer(conn, secret_key, "full.example", daily_query_limit=1)
    IndexerStatusService(DbStatusStore(lambda: conn)).record_query(full)
    _indexer(conn, secret_key, "off.example", enabled=False)
    _check(api)
    assert [host for host in net.asked if "." in host] == ["one.example", "one.example"]


def test_a_check_right_after_a_new_key_says_the_key_is_wrong_not_that_the_site_changed_it(
    api, working, conn, secret_key, net
):
    _grab(conn, working["client"])
    conn.execute("UPDATE engine_grabs SET indexer_id = ?", (working["indexer"],))
    conn.commit()
    config_store.update_indexer(conn, secret_key, working["indexer"], api_key="typo", enabled=False)
    net.refusing.add("one.example")
    body = _check(api, what="indexer", id=working["indexer"])
    [failed] = body["failed"]
    assert (failed["code"], failed["worked"], failed["id"]) == (
        "indexer_key",
        False,
        working["indexer"],
    )
    assert body["problems"] != body["failed"]


def test_a_passed_check_proves_a_new_address_again(api, working, conn, secret_key):
    config_store.update_indexer(
        conn, secret_key, working["indexer"], base_url="https://moved.example"
    )
    assert not _read(api)["indexers"][0]["worked"]
    assert _check(api, what="indexer", id=working["indexer"])["indexers"][0]["worked"]


def test_an_indexer_that_asked_to_be_left_alone_is_not_asked_and_says_until_when(
    api, working, conn, net
):
    IndexerStatusService(DbStatusStore(lambda: conn)).record_rate_limited(working["indexer"], 7200)
    body = _check(api, what="indexer", id=working["indexer"])
    assert "one.example" not in net.asked
    assert body["unchecked"] == [f"indexer-{working['indexer']}"]
    [failed] = body["failed"]
    assert failed["code"] == "indexer_limited" and failed["until"] > body["now"]


@pytest.mark.parametrize(
    "why", ["cut off by the search's deadline", "search not supported by this indexer"]
)
def test_an_ask_that_was_skipped_is_not_kept_as_the_indexers_failure(
    api, working, conn, monkeypatch, why
):
    def skipped(slot, categories):
        return IndexerOutcome(slot.id, slot.name, "skipped", error=why)

    monkeypatch.setattr(engine_downloading, "_ask_indexer", skipped)
    body = _check(api, what="indexer", id=working["indexer"])
    assert body["unchecked"] == [f"indexer-{working['indexer']}"] and body["checked"] == []
    kept = config_store.get_indexer_status(conn, working["indexer"])
    assert (kept["failure_count"], kept["query_count"]) == (0, 0)


def test_a_check_of_everything_gets_round_to_every_silent_indexer(
    api, working, conn, secret_key, net, monkeypatch
):
    monkeypatch.setattr(engine_downloading, "_INDEXER_S", 0.5)
    monkeypatch.setattr(engine_downloading, "_CHECK_S", 1.2)
    for n in range(11):
        _indexer(conn, secret_key, f"silent{n}.example")
        net.hanging.add(f"silent{n}.example")
    body = _check(api)
    assert (len(body["checked"]), body["unchecked"]) == (13, [])


def test_what_a_check_did_not_get_to_is_named(api, working, net, monkeypatch):
    monkeypatch.setattr(engine_downloading, "_CHECK_S", 0.1)
    net.hanging.add("one.example")
    body = _check(api)
    assert body["unchecked"] == [f"indexer-{working['indexer']}"]


def test_one_indexer_that_hangs_does_not_hold_the_others(
    api, working, conn, secret_key, net, monkeypatch
):
    # The first asked hangs, and its time runs out only once the second has answered: asked
    # one after the other, the second could not answer first. No time of the machine's decides.
    other = _indexer(conn, secret_key, "two.example")
    net.hanging.add("one.example")
    answered = threading.Event()
    in_order: list[bool] = []
    ask, wait_for = engine_downloading._ask_indexer, search.wait

    def told(slot, categories):
        outcome = ask(slot, categories)
        if slot.id == other:
            answered.set()
        return outcome

    def deadline(futures, timeout):
        give_up = time.monotonic() + 10
        while True:
            done, rest = wait_for(futures, timeout=0.01)
            if not rest or answered.is_set() or time.monotonic() > give_up:
                in_order.append(not rest or answered.is_set())
                return done, rest

    monkeypatch.setattr(engine_downloading, "_ask_indexer", told)
    monkeypatch.setattr(search, "wait", deadline)

    body = _check(api)

    rows = {row["id"]: row for row in body["indexers"]}
    assert in_order == [True, True]
    assert rows[other]["state"] == "ok"
    status = config_store.get_indexer_status(conn, working["indexer"])
    assert status["last_failure_reason"] == "timeout"


def test_checking_nzbget_again_looks_at_its_news_server_afresh(api, working, conn):
    news_server.stalled(conn, now=NOW)
    assert "nzbget_news_server" in _codes(_read(api))

    body = _check(api, what="nzbget")

    # Nothing is proven yet: not the all-green state until an article has got through.
    assert _codes(body) == ["nzbget_news_unproven"] and body["state"] != "ready"
    news_server.got_through(conn, now=NOW)
    assert _codes(_read(api)) == []


def test_many_indexers_cost_one_try_of_the_limit(api, working, conn, secret_key):
    for n in range(11):
        _indexer(conn, secret_key, f"n{n}.example")
    assert len(_check(api)["checked"]) == 13
    for _ in range(9):
        _check(api, what="nzbget")
    over = api.post("/api/engine/downloading/check", json={"what": "all"})
    assert over.status_code == 429
    assert over.json()["message"].startswith("Too many checks. Try again in ")


@pytest.mark.parametrize(
    ("body", "status"),
    [({"what": "indexer", "id": 99}, 404), ({"what": "indexer"}, 422), ({"what": "x"}, 422)],
)
def test_a_check_of_what_is_not_there_is_refused(api, working, body, status):
    assert api.post("/api/engine/downloading/check", json=body).status_code == status


# --- resuming and adding categories ---


def test_resume_ends_the_pause_and_answers_as_the_read_does(api, working, net):
    net.status["DownloadPaused"] = True
    assert _codes(_read(api)) == ["nzbget_paused"]
    body = api.post("/api/engine/downloading/resume").json()
    assert (body["state"], body["problems"]) == ("ready", [])
    assert api.app.state.engine.resumed


def test_a_resume_nzbget_turns_away_is_said(api, working, net, fake_http, fake_response):
    fake_http.handler(lambda *_args, **_kwargs: fake_response(status=401))
    refused = api.post("/api/engine/downloading/resume")
    assert (refused.status_code, refused.json()["error"]) == (409, "nzbget_login")


@pytest.mark.parametrize(
    ("path", "body"),
    [("resume", None), ("check", {"what": "nzbget"})],
)
def test_a_press_nzbget_answers_has_activity_ask_it_anew(
    path, body, api, working, net, monkeypatch
):
    pressed = []
    monkeypatch.setattr(activity.SAMPLER, "ask_again", pressed.append)

    assert api.post(f"/api/engine/downloading/{path}", json=body).status_code == 200

    assert pressed == ["nzbget"]


def test_a_resume_that_hangs_holds_no_page(api, working, net, fake_http, monkeypatch):
    monkeypatch.setattr(health_check, "PROBE_SECONDS", 0.05)

    def hang(*_args, **_kwargs):
        net.release.wait(5)
        raise requests.ConnectionError("gone")

    fake_http.handler(hang)
    started = time.monotonic()
    refused = api.post("/api/engine/downloading/resume")
    assert (refused.status_code, refused.json()["error"]) == (504, "nzbget_slow")
    assert "Check again" in refused.json()["message"]
    assert time.monotonic() - started < 2


def test_paused_post_processing_is_told_apart_as_a_resume_cannot_end_it(api, working, net):
    net.status.update(DownloadPaused=True, PostPaused=True)
    [problem] = _read(api)["problems"]
    assert (problem["code"], problem["what"]) == ("nzbget_paused", "post")


def _add(api, *kinds):
    return api.post("/api/engine/downloading/categories", json={"kinds": list(kinds)})


def test_the_categories_of_the_kinds_named_are_added_on_a_thread_of_their_own(
    api, working, folders, monkeypatch
):
    seen = []

    def add(client, wanted):
        seen.append((wanted, threading.current_thread().name))
        return list(wanted)

    monkeypatch.setattr(nzbget_setup, "add_categories", add)
    assert _add(api, "tv").status_code == 200
    assert _add(api, "tv").status_code == 200  # the first left nothing held
    wanted, thread = seen[0]
    assert wanted == {"mm-tv": f"{folders}/tv/.mediaman-incoming/mm-tv"}
    assert thread.startswith("nzbget-settings")


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("nzbget_start_options", 409),
        ("nzbget_busy", 409),
        ("nzbget_old", 409),
        ("nzbget_refused", 502),
        ("nzbget_restart", 502),
    ],
)
def test_why_the_categories_were_not_added_reaches_the_page(
    api, working, monkeypatch, code, status
):
    def add(client, wanted):
        raise nzbget_setup.SetupNotDone(code, "Said in plain words.")

    monkeypatch.setattr(nzbget_setup, "add_categories", add)
    for _ in range(2):
        refused = _add(api, "movie", "tv")
        assert (refused.status_code, refused.json()["error"]) == (status, code)
        assert refused.json()["message"] == "Said in plain words."


def test_a_second_press_while_nzbgets_settings_change_is_told_so(api, working):
    assert engine_downloading._changing.acquire(blocking=False)
    try:
        presses = [_add(api, "tv"), api.post("/api/engine/downloading/stop-renaming")]
    finally:
        engine_downloading._changing.release()
    said = [(p.status_code, p.json()["error"]) for p in presses]
    assert said == [(409, "nzbget_adding")] * 2


def test_the_renaming_is_switched_off_and_the_answer_is_the_read_after_it(
    api, working, net, monkeypatch
):
    net.config["RenameAfterUnpack"] = "yes"
    assert _codes(_read(api)) == ["nzbget_renames"]

    def stop(client):
        net.config["RenameAfterUnpack"] = "no"

    monkeypatch.setattr(nzbget_setup, "stop_renaming", stop)
    done = api.post("/api/engine/downloading/stop-renaming")
    assert (done.status_code, _codes(done.json())) == (200, [])


def test_a_renaming_that_could_not_be_switched_off_says_why(api, working, monkeypatch):
    def stop(client):
        raise nzbget_setup.SetupNotDone("nzbget_busy", "Said in plain words.")

    monkeypatch.setattr(nzbget_setup, "stop_renaming", stop)
    refused = api.post("/api/engine/downloading/stop-renaming")
    assert (refused.status_code, refused.json()["error"]) == (409, "nzbget_busy")


def test_the_renaming_is_not_switched_off_with_no_nzbget_connected(api):
    refused = api.post("/api/engine/downloading/stop-renaming")
    assert (refused.status_code, refused.json()["error"]) == (409, "no_nzbget")


@pytest.mark.parametrize("kinds", [["anime"], [], ["shows"]])
def test_categories_are_added_only_for_a_library_that_has_a_folder(
    api, working, monkeypatch, kinds
):
    added = []
    monkeypatch.setattr(nzbget_setup, "add_categories", lambda *a: added.append(a))
    assert _add(api, *kinds).status_code == 422
    assert added == []


@pytest.mark.parametrize(
    ("damage", "code"),
    [
        ("UPDATE engine_download_clients SET enabled = 0", "nzbget_off"),
        (
            "UPDATE engine_download_clients SET password = 'damaged'",
            "nzbget_password_unreadable",
        ),
        ("DELETE FROM engine_download_clients", "no_nzbget"),
    ],
)
def test_a_check_of_an_nzbget_that_cannot_be_asked_says_so(api, working, conn, net, damage, code):
    conn.execute(damage)
    conn.commit()
    body = _check(api, what="nzbget")
    assert (body["checked"], body["unchecked"]) == ([], ["nzbget"])
    assert [p["code"] for p in body["failed"]] == [code]
    assert net.asked == []


def test_a_check_names_the_folder_whose_disk_did_not_answer(api, working, folders, monkeypatch):
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.1)
    monkeypatch.setattr(health_check, "SECOND_LOOK_S", 0.3)
    monkeypatch.setattr(health_check, "SLOW_AFTER_S", 0.0, raising=False)
    health_check._folder_reads.reset()
    health_check._unanswering.clear()
    released = threading.Event()
    look = health_check._look

    def hang(delete_roots, path):
        if path.endswith("/films"):
            released.wait(10)
        return look(delete_roots, path)

    monkeypatch.setattr(health_check, "_look", hang)
    try:
        body = _check(api)
    finally:
        released.set()
    assert [(p["code"], p["kinds"]) for p in body["failed"]] == [("folder_slow", ["movie"])]
    assert _libraries(body)["movie"]["state"] == "folder_slow"


# --- putting a notice away ---


def test_a_notice_put_away_comes_back_only_when_it_says_something_else(api, working, monkeypatch):
    said = ["Rows are not moved over: one."]
    monkeypatch.setattr(health_check, "not_moved_over", lambda conn: said[0])
    assert _codes(_read(api)) == ["not_moved_over"]
    put = api.post("/api/engine/downloading/put-away", json={"code": "not_moved_over"})
    assert _codes(put.json()) == []
    assert _codes(_read(api)) == []
    said[0] = "Rows are not moved over: two."
    assert _codes(_read(api)) == ["not_moved_over"]


# --- switching NZBGet ---


def _enabled(conn):
    rows = conn.execute("SELECT id FROM engine_download_clients WHERE enabled ORDER BY id")
    return [row[0] for row in rows]


def test_using_the_other_nzbget_switches_the_one_in_use_off(api, working, conn, secret_key):
    other = _client(conn, secret_key, name="Old", url="http://old.example:6789", enabled=False)
    assert _read(api)["second"] == {"id": other, "url": "http://old.example:6789"}
    body = api.post(f"/api/engine/clients/{other}/use").json()
    assert _enabled(conn) == [other]
    assert body["nzbget"]["id"] == other


def test_nzbget_is_not_switched_while_downloads_are_under_way(api, working, conn, secret_key):
    other = _client(conn, secret_key, name="Old", enabled=False)
    _grab(conn, working["client"])
    refused = api.post(f"/api/engine/clients/{other}/use")
    assert (refused.status_code, refused.json()["error"], refused.json()["count"]) == (
        409,
        "under_way",
        1,
    )
    assert _enabled(conn) == [working["client"]]


def test_switching_nzbget_needs_a_recent_password_check_and_a_client_that_is_there(
    api, app_factory, authed_client, conn, secret_key, working
):
    other = _client(conn, secret_key, name="Old", enabled=False)
    app = app_factory(settings_router, conn=conn)
    unproven = authed_client(app, conn, username="second")
    assert unproven.post(f"/api/engine/clients/{other}/use").status_code == 403
    assert api.post("/api/engine/clients/999/use").status_code == 404
    assert _enabled(conn) == [working["client"]]


def test_the_read_says_when_a_download_last_went_through_the_whole_way(
    api, working, conn, secret_key
):
    assert _read(api)["proven_at"] is None
    _grab(conn, working["client"])
    assert _read(api)["proven_at"] is None  # taken by NZBGet, not yet imported
    conn.execute(
        "UPDATE engine_grabs SET state = 'imported', state_since = '2026-01-02T09:00:00+00:00'"
    )
    conn.commit()
    assert _read(api)["proven_at"] == "2026-01-02T09:00:00+00:00"

    # What went through an NZBGet at another address proves nothing of this one.
    config_store.update_client(conn, secret_key, working["client"], url="http://other.example:6789")
    assert _read(api)["proven_at"] is None


def test_what_is_known_is_answered_without_asking_nzbget(api, working, net):
    body = api.get("/api/engine/downloading", params={"known": "true"}).json()

    assert net.asked == []
    assert body["checking"] is True
    assert [i["name"] for i in body["indexers"]] == ["one.example"]
    assert body["nzbget"]["url"] == "http://nzbget.example:6789"
    # Nothing is made of folders that were not looked at, or of categories NZBGet was not asked for.
    assert {lib["state"] for lib in body["libraries"] if lib["folder"]} == {"unknown"}
    assert "checking" not in _read(api)


def _known(api):
    return api.get("/api/engine/downloading", params={"known": "true"}).json()


def test_what_is_known_tells_of_what_nzbget_last_answered(api, working, net):
    net.broken = requests.ConnectionError("refused")
    asked = _codes(_read(api))
    net.asked.clear()

    known = _codes(_known(api))

    assert net.asked == []
    assert "nzbget_never" in asked and "nzbget_never" in known


def test_what_nzbget_last_said_is_still_known_after_a_restart(api, working, net, conn):
    net.config["RenameAfterUnpack"] = "yes"
    assert "nzbget_renames" in _codes(_read(api))
    net.asked.clear()

    known = _codes(_known(api))

    assert net.asked == []
    assert "nzbget_renames" in known
    # It is told from the database alone, which is all that a restart leaves.
    with conn:
        conn.execute("DELETE FROM engine_meta WHERE key LIKE 'client_answer:%'")
    assert "nzbget_renames" not in _codes(_known(api))


def test_an_answer_to_another_login_is_not_told_as_known(api, working, net, conn, secret_key):
    net.broken = requests.ConnectionError("refused")
    _read(api)
    config_store.update_client(conn, secret_key, working["client"], password="another one")

    assert "nzbget_never" not in _codes(_known(api))


def test_what_is_known_waits_on_no_disk(api, working, net, monkeypatch):
    looked: list[object] = []
    for name in ("read", "read_all"):
        real = getattr(DiskReads, name)
        monkeypatch.setattr(DiskReads, name, lambda *a, real=real: looked.append(a[1]) or real(*a))

    _known(api)

    assert looked == []


def test_an_emptied_library_is_told_once_though_its_folder_is_still_there(
    api, working, conn, folders, monkeypatch
):
    films = folders / "films"
    (films / "Harbour Lights (2019)").mkdir()
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, '1')",
            (f"library_seen:{films}",),
        )
    (films / "Harbour Lights (2019)").rmdir()
    monkeypatch.setattr(presence, "SILENT_S", 0)

    (told,) = [p for p in _read(api)["problems"] if p.get("path") == str(films)]

    assert (told["code"], told["asks"]["folder"]) == ("library_away", "films")
    assert told["kinds"] == ["movie"]
    assert told["text"] == presence.why_away(conn, str(films))


def test_an_empty_folder_waiting_for_a_yes_is_told_with_the_page_that_asks(
    api, working, conn, folders
):
    presence.note_seen(conn, lambda _: True)
    shows = str(folders / "tv")
    _grab(conn, working["client"], held=f"the root folder {shows} is not mounted")
    root = conn.execute("SELECT id FROM engine_root_folders WHERE path = ?", (shows,)).fetchone()
    conn.execute("UPDATE engine_series SET root_folder_id = ?", (root["id"],))
    conn.commit()

    body = _read(api)

    # Once, though the folder is both missing from the disks and the library's own trouble.
    [told] = [p for p in body["problems"] if p.get("path") == shows]
    assert (told["code"], told["asks"]) == (
        "library_away",
        {"folder": "TV", "page": "settings/files/library-tv", "unwritable": False},
    )
    assert [h["reason"] for h in body["held"]] == [
        "The TV folder is empty. Say whether its disk is connected."
    ]


# --- saved only once it works ---


def _add_indexer(api, host="two.example", **body):
    body = {"name": "Two", "base_url": f"https://{host}", "api_key": KEY} | body
    return api.post("/api/engine/indexers", json=body)


def _saved(conn, secret_key):
    return config_store.list_indexers(conn, secret_key, with_secret=True)


def test_a_wrong_key_saves_nothing_and_a_retry_leaves_one_indexer(api, conn, secret_key, net):
    net.refusing.add("two.example")

    refused = _add_indexer(api)

    assert refused.status_code == 422
    assert refused.json()["field"] == "key"
    assert "refuses your key, so nothing was saved" in refused.json()["message"]
    assert KEY not in refused.text
    assert _saved(conn, secret_key) == []

    net.refusing.clear()
    first = _add_indexer(api)
    again = _add_indexer(api, name="Two 2", base_url="https://Two.example/")
    assert (first.status_code, again.status_code) == (201, 200)
    assert [row["name"] for row in _saved(conn, secret_key)] == ["Two"]


def test_an_indexer_that_cannot_be_reached_is_not_saved(api, conn, secret_key, net):
    net.gone.add("two.example")

    refused = _add_indexer(api)

    assert refused.json()["field"] == "address"
    assert "isn’t answering right now" in refused.json()["message"]
    assert _saved(conn, secret_key) == []


def test_an_indexer_over_its_limit_for_now_is_saved(api, conn, secret_key, net):
    net.limited.add("two.example")

    assert _add_indexer(api).status_code == 201
    assert len(_saved(conn, secret_key)) == 1


@pytest.mark.parametrize("trouble", ["gone", "refusing"])
def test_a_change_that_fails_its_check_keeps_every_old_value(api, conn, secret_key, net, trouble):
    indexer_id = _indexer(conn, secret_key, "two.example", daily_query_limit=100)
    getattr(net, trouble).add("two.example")

    refused = api.put(
        f"/api/engine/indexers/{indexer_id}",
        json={"api_key": "another-key", "daily_query_limit": 5},
    )

    assert refused.status_code == 422
    assert "so nothing was changed" in refused.json()["message"]
    (row,) = _saved(conn, secret_key)
    assert (row["api_key"], row["daily_query_limit"]) == (KEY, 100)


def test_what_needs_no_check_is_saved_while_the_indexer_is_away(api, conn, secret_key, net):
    indexer_id = _indexer(conn, secret_key, "two.example")
    net.gone.add("two.example")
    body = {"enabled": False, "api_key": KEY, "base_url": "https://two.example"}

    assert api.put(f"/api/engine/indexers/{indexer_id}", json=body).status_code == 200
    assert not _saved(conn, secret_key)[0]["enabled"]
    assert net.asked == []


def test_nzbget_is_saved_once_its_login_is_taken_and_only_once(api, conn, secret_key, net):
    body = {"name": "NZBGet", "url": "http://nzbget.example:6789", "password": PASSWORD}
    net.turned_away = True

    refused = api.post("/api/engine/clients", json=body)

    assert refused.json()["field"] == "password"
    assert PASSWORD not in refused.text
    assert config_store.list_clients(conn, secret_key) == []

    net.turned_away = False
    assert api.post("/api/engine/clients", json=body).status_code == 201
    assert api.post("/api/engine/clients", json=body).status_code == 200
    assert len(config_store.list_clients(conn, secret_key)) == 1
