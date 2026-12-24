"""Bringing a library in during setup: the jobs, who may see them, and where the keys never go."""

from __future__ import annotations

import contextlib
import logging
import sqlite3
import threading
import time

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.reauth import grant_recent_reauth, revoke_reauth
from mediaman.domain.auth.session_store import create_session
from mediaman.domain.engine import adopt_plex, config_store, state
from mediaman.domain.engine.library import on_disk, presence, store, wanted
from mediaman.domain.engine.migrate import adopt_titles, service
from mediaman.domain.setup import adopt_run
from mediaman.platform.db import connection, write_transaction
from mediaman.platform.rate_limit import RateLimiter
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes import setup as setup_routes
from mediaman.web.routes import setup_import
from tests.helpers.factories import insert_settings
from tests.unit.domain.engine.migrate.test_service import FakeRadarr, FakeSonarr
from tests.unit.domain.setup import test_adopt_run as plex_fakes

SONARR_KEY = "sonarr-key-setup-import-5d1e"
RADARR_KEY = "radarr-key-setup-import-8c2f"
SONARR_URL = "http://192.168.1.20:8989"
RADARR_URL = "http://192.168.1.20:7878"
SERIES_APP = {"url": SONARR_URL, "key": SONARR_KEY}
FILMS_APP = {"url": RADARR_URL, "key": RADARR_KEY}
BODY = {"apps": [SERIES_APP, FILMS_APP]}


@pytest.fixture(autouse=True)
def _clean_jobs():
    setup_import._jobs.clear()
    for limiter in (setup_import._START_LIMITER, setup_import._POLL_LIMITER):
        limiter.reset()
    yield
    jobs = list(setup_import._jobs.values())
    for job in jobs:
        job.ask_to_stop()
    for job in jobs:
        _until(job, "done", "failed")
    setup_import._jobs.clear()


@pytest.fixture(autouse=True)
def _apps_tell_what_they_are(monkeypatch):
    """Stand in for asking each address what it is, which has a test of its own."""

    def identify(targets, check):
        found = {target.url: target for target in targets}
        return found.get(SONARR_URL), found.get(RADARR_URL)

    monkeypatch.setattr(service, "identify", identify)


@pytest.fixture
def app(app_factory, conn, db_path):
    return app_factory(setup_routes.router, conn=conn, state_extras={"db_path": str(db_path)})


@pytest.fixture
def client_for(app, conn):
    def build(name: str = "amy", recent: bool = True) -> TestClient:
        if conn.execute("SELECT 1 FROM admin_users WHERE username=?", (name,)).fetchone() is None:
            conn.execute(
                "INSERT INTO admin_users (username, password_hash, role, created_at)"
                " VALUES (?, 'unused', 'admin', '2026')",
                (name,),
            )
            conn.commit()
        token = create_session(conn, name)
        if recent:
            grant_recent_reauth(conn, token, name)
        client = TestClient(app, follow_redirects=False)
        client.cookies.set(HOST_SESSION_COOKIE, token)
        return client

    return build


def _job(job_id: str) -> setup_import._Job:
    return next(j for j in setup_import._jobs.values() if j.id == job_id)


def _until(job: setup_import._Job, *states: str) -> setup_import._Job:
    """Wait, a few seconds at most, for *job* to reach one of *states*; ended and held ones
    fully."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        ended = job.state not in ("done", "failed") or job.ended_at is not None
        ended = ended or (job.held and not job.stop)
        if job.state in states and ended:
            return job
        time.sleep(0.01)
    raise AssertionError(f"the job stayed {job.state}")


def _until_let_go(job: setup_import._Job) -> None:
    deadline = time.monotonic() + 10
    while job.ended_at is None and time.monotonic() < deadline:
        time.sleep(0.01)


def _start_arr(client: TestClient, body: dict | None = None) -> str:
    resp = client.post("/api/setup/import/app", json=body or BODY)
    assert resp.status_code == 202, resp.text
    return resp.json()["id"]


def _fake_readers(monkeypatch, sonarr=None, radarr=None) -> None:
    monkeypatch.setattr(
        service,
        "ArrReader",
        lambda label, url, key, **_: {"The series app": sonarr, "The films app": radarr}[label],
    )


def _setting(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return None if row is None else row["value"]


def test_an_import_brings_the_library_in_and_its_keys_are_never_answered_logged_or_kept(
    client_for, conn, tmp_path, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)
    (tmp_path / "tv").mkdir()
    (tmp_path / "movies").mkdir()
    _fake_readers(
        monkeypatch, FakeSonarr(tmp_path / "tv", 2), FakeRadarr(tmp_path / "movies", 2, 1)
    )
    client = client_for()
    answers: list[str] = []

    job_id = _start_arr(client)
    job = _until(_job(job_id), "done")
    final = client.get(f"/api/setup/import/{job_id}")
    answers += [final.text, client.get("/api/setup/import").text]

    view = final.json()
    assert (view["state"], view["kind"], view["error"]) == ("done", "arr", None)
    assert (view["summary"]["series"], view["summary"]["movies"]) == (2, 2)
    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 2
    assert _setting(conn, "setup_source") == "arr"
    audits = [tuple(row) for row in conn.execute("SELECT * FROM audit_log WHERE actor = 'amy'")]
    assert any("migrate.arr_applied" in str(row) for row in audits)
    settings = [tuple(row) for row in conn.execute("SELECT * FROM settings")]
    assert job.targets is None
    for key in (SONARR_KEY, RADARR_KEY):
        for where in (*answers, caplog.text, str(audits), str(settings)):
            assert key not in where
    assert not {"sonarr_api_key", "radarr_api_key"} & {row[0] for row in settings}


def _place(path: str, here: str, app: str = "sonarr") -> dict:
    """Where a person says that a folder of an app's is."""
    return {"path": path, "app": app, "here": here}


def _holding(client: TestClient, monkeypatch) -> setup_import._Job:
    """A move that waits to be told where a folder is, its keys held."""

    def apply(*_args, **_kwargs):
        raise service.MissingRootsError([("/srv/tv", "sonarr")])

    monkeypatch.setattr(service, "apply", apply)
    # A held move still has to look whether setup has finished: finishing before that lets it go.
    looked = threading.Event()
    real_look = setup_import._setup_finished

    def look(db_path):
        finished = real_look(db_path)
        looked.set()
        return finished

    monkeypatch.setattr(setup_import, "_setup_finished", look)
    job_id = _start_arr(client)
    assert looked.wait(5)
    return _until(_job(job_id), "failed")


def test_another_session_is_told_the_job_expired_just_as_for_an_unknown_id(client_for, monkeypatch):
    job = _holding(client_for(), monkeypatch)
    other = client_for()  # the same admin, signed in elsewhere

    unknown = other.get("/api/setup/import/not-a-job")
    for resp in (
        other.get(f"/api/setup/import/{job.id}"),
        other.post(f"/api/setup/import/{job.id}/map", json={"folders": []}),
        other.post(f"/api/setup/import/{job.id}/cancel"),
    ):
        assert (resp.status_code, resp.json()) == (unknown.status_code, unknown.json())
    assert unknown.status_code == 404 and unknown.json()["error"] == "expired"
    assert other.get("/api/setup/import").json()["job"] is None
    assert job.held and not job.stop


def _slow_apply(monkeypatch) -> tuple[threading.Event, threading.Event]:
    """An import that waits to be let go, then reports progress once."""
    started, release = threading.Event(), threading.Event()

    def apply(conn, secret_key, sonarr, radarr, progress, **_):
        started.set()
        release.wait(10)
        progress(service.ADDING_TITLES, 1, 2)
        return {"series": 1}

    monkeypatch.setattr(service, "apply", apply)
    return started, release


def test_a_second_import_while_one_runs_is_refused_as_busy(client_for, monkeypatch):
    started, release = _slow_apply(monkeypatch)
    first = client_for()
    job_id = _start_arr(first)
    assert started.wait(5)

    again = client_for("bea").post("/api/setup/import/app", json=BODY)
    plex = first.post("/api/setup/import/plex", json={"choices": []})
    release.set()

    assert (again.status_code, again.json()["error"]) == (409, "busy")
    assert plex.status_code == 409
    assert _until(_job(job_id), "done").state == "done"


def test_a_poll_is_answered_while_the_apply_holds_the_write_lock(client_for, monkeypatch):
    holding, release = threading.Event(), threading.Event()
    released_by_poller: list[bool] = []

    def apply(conn, secret_key, sonarr, radarr, progress, *, begin, **_):
        begin()
        with write_transaction(conn):
            conn.execute("DELETE FROM settings WHERE key = 'no-such-key'")
            progress(service.ADDING_TITLES, 1, 2)
            holding.set()
            released_by_poller.append(release.wait(10))
        return {"series": 1}

    monkeypatch.setattr(service, "apply", apply)
    client = client_for()
    job_id = _start_arr(client)
    assert holding.wait(5)

    view = client.get(f"/api/setup/import/{job_id}").json()
    release.set()

    assert (view["state"], view["phase"], view["done"]) == ("applying", service.ADDING_TITLES, 1)
    assert _until(_job(job_id), "done") and released_by_poller == [True]


@pytest.mark.parametrize(
    ("urls", "at"),
    [
        ((SONARR_URL, "ftp://192.168.1.20/"), 1),
        (("http://169.254.169.254/",), 0),
        (("http://admin:pw@192.168.1.20:8989",), 0),
    ],
)
def test_an_address_the_settings_refuse_is_bad_url_and_starts_nothing(client_for, urls, at):
    body = {"apps": [{"url": url, "key": "k"} for url in urls]}

    resp = client_for().post("/api/setup/import/app", json=body)

    assert (resp.status_code, resp.json()["error"], resp.json()["at"]) == (400, "bad_url", at)
    assert setup_import._jobs == {}


def test_asking_for_neither_app_starts_nothing(client_for):
    resp = client_for().post("/api/setup/import/app", json={"apps": []})

    assert resp.status_code == 422
    assert setup_import._jobs == {}


def test_a_folder_that_is_not_here_is_named_as_the_app_names_it_and_the_keys_are_held(
    client_for, conn, tmp_path, monkeypatch
):
    unseen = tmp_path / "not-mounted"
    _fake_readers(monkeypatch, FakeSonarr(unseen, 1))
    client = client_for()
    job = _until(_job(_start_arr(client, {"apps": [SERIES_APP]})), "failed")

    error = client.get(f"/api/setup/import/{job.id}").json()["error"]
    lost = [{"path": str(unseen), "app": "sonarr"}]
    assert (error["code"], error["folders"]) == ("missing_roots", lost)
    assert job.held  # the disk may yet be mounted, and the move tried again
    assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 0  # nothing written
    assert _setting(conn, "setup_source") is None


def test_cancel_stops_a_running_import_and_lets_go_of_its_keys(client_for, monkeypatch):
    started, release = _slow_apply(monkeypatch)
    client = client_for()
    job_id = _start_arr(client)
    assert started.wait(5)

    assert client.post(f"/api/setup/import/{job_id}/cancel").status_code == 204
    release.set()
    job = _until(_job(job_id), "failed")

    assert job.error["code"] == "cancelled"
    assert job.targets is None


def test_cancel_stops_a_read_of_an_app_that_keeps_failing_before_its_next_try(
    client_for, monkeypatch, tmp_path
):
    tries: list[str] = []
    retrying = threading.Event()

    class Retrying(FakeSonarr):
        def __init__(self, check):
            super().__init__(tmp_path, 1)
            self.check = check

        def blocklist(self):
            # What the reader does between tries of an app that does not answer.
            while True:
                self.check()
                # The job is read from the table: the test has not bound its own name yet.
                tries.append(next(iter(setup_import._jobs.values())).phase)
                retrying.set()
                time.sleep(0.01)

    monkeypatch.setattr(service, "ArrReader", lambda label, url, key, check, **_: Retrying(check))
    client = client_for()
    job_id = _start_arr(client, {"apps": [SERIES_APP]})
    job = _job(job_id)
    assert retrying.wait(5)

    client.post(f"/api/setup/import/{job_id}/cancel")

    assert _until(job, "failed").error["code"] == "cancelled"
    assert set(tries) == {"Reading your series"}


def test_an_unexpected_error_ends_the_job_with_a_fixed_message_and_no_key(
    client_for, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)

    def apply(conn, secret_key, sonarr, radarr, progress, **_):
        raise sqlite3.OperationalError(f"disk I/O error near {sonarr.key}")

    monkeypatch.setattr(service, "apply", apply)
    client = client_for()
    job_id = _start_arr(client)
    _until(_job(job_id), "failed")

    resp = client.get(f"/api/setup/import/{job_id}")

    assert resp.json()["error"]["code"] == "failed"
    assert "OperationalError" in caplog.text
    for where in (resp.text, caplog.text):
        assert SONARR_KEY not in where


def test_an_apply_that_breaks_part_way_leaves_the_key_out_of_every_trace(
    client_for, conn, tmp_path, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)
    (tmp_path / "tv").mkdir()

    class BreakingSonarr(FakeSonarr):
        def episodes(self, series_id):
            raise RuntimeError(f"connection reset reading with {SONARR_KEY}")

    _fake_readers(monkeypatch, BreakingSonarr(tmp_path / "tv", 2))
    client = client_for()
    job_id = _start_arr(client, {"apps": [SERIES_APP]})
    job = _until(_job(job_id), "failed")
    resp = client.get(f"/api/setup/import/{job_id}")

    assert resp.json()["error"]["code"] == "failed"
    assert job.targets is None
    audits = str([tuple(row) for row in conn.execute("SELECT * FROM audit_log")])
    settings = str([tuple(row) for row in conn.execute("SELECT * FROM settings")])
    for where in (resp.text, caplog.text, audits, settings):
        assert SONARR_KEY not in where


def test_an_import_syncs_plex_first_and_goes_on_when_plex_cannot_be_read(client_for, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(setup_import, "build_plex_from_db", lambda conn, key: object())

    def ensure_scanned(conn, plex, progress):
        calls.append("sync")
        progress("sync", 0, 1)
        raise ConnectionError("Plex went away")

    def apply(*args, **_):
        calls.append("apply")
        return {"series": 0}

    monkeypatch.setattr(adopt_run, "ensure_scanned", ensure_scanned)
    monkeypatch.setattr(service, "apply", apply)

    job = _until(_job(_start_arr(client_for())), "done")

    assert calls == ["sync", "apply"]
    assert job.error is None


@pytest.fixture
def plex_set_up(monkeypatch, conn):
    insert_settings(conn, plex_url="http://plex.example", plex_token="t")
    monkeypatch.setattr(setup_import, "build_plex_from_db", lambda conn, key: object())
    monkeypatch.setattr(service, "tmdb_client", lambda conn, key: None)


def test_adopting_from_plex_prepares_the_choices_then_records_the_answer(
    client_for, conn, plex_set_up, monkeypatch
):
    prepared: list = []
    monkeypatch.setattr(adopt_run, "prepare", lambda conn, choices: prepared.append(choices))
    summary = {
        "series": 1,
        "movies": 2,
        "wanted": 0,
        "skipped": [],
        "skipped_total": 0,
        "owed_total": 0,
    }
    monkeypatch.setattr(service, "tmdb_client", lambda conn, key: object())
    monkeypatch.setattr(adopt_run, "run", lambda conn, plex, tmdb, progress: summary)
    choice = {"plex_library": "1", "kind": "movie", "folder": "/media/films"}
    client = client_for()

    resp = client.post("/api/setup/import/plex", json={"choices": [choice]})
    _until(_job(resp.json()["id"]), "done")

    assert resp.status_code == 202
    assert prepared == [[choice]]
    assert client.get(f"/api/setup/import/{resp.json()['id']}").json()["summary"] == summary
    assert _setting(conn, "setup_source") == "plex"


def test_an_empty_folder_set_up_from_plex_is_used_at_once(
    client_for, plex_set_up, conn, tmp_path, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    summary = {
        "series": 0,
        "movies": 0,
        "wanted": 0,
        "skipped": [],
        "skipped_total": 0,
        "owed_total": 0,
    }
    monkeypatch.setattr(adopt_run, "run", lambda conn, plex, tmdb, progress: summary)
    (tmp_path / "films").mkdir()
    choice = {"plex_library": "1", "kind": "movie", "folder": str(tmp_path / "films")}
    client = client_for()

    resp = client.post("/api/setup/import/plex", json={"choices": [choice]})
    _until(_job(resp.json()["id"]), "done")

    assert presence.away(conn) == []
    assert (tmp_path / "films" / ".mediaman-root").is_file()


def test_a_plex_choice_the_engine_would_refuse_ends_the_job_in_its_words_and_frees_the_slot(
    client_for, conn, plex_set_up, tmp_path
):
    choice = {"plex_library": "1", "kind": "movie", "folder": str(tmp_path / "missing")}
    client = client_for()

    resp = client.post("/api/setup/import/plex", json={"choices": [choice]})
    job = _until(_job(resp.json()["id"]), "failed")

    error = client.get(f"/api/setup/import/{job.id}").json()["error"]
    assert error["code"] == "bad_choice"
    assert str(tmp_path / "missing") in error["message"]
    assert client.post("/api/setup/import/plex", json={"choices": [choice]}).status_code == 202
    assert conn.execute("SELECT COUNT(*) FROM engine_root_folders").fetchone()[0] == 0
    assert _setting(conn, "setup_source") is None


def test_a_plex_start_refused_for_want_of_room_writes_no_folder_or_library_setting(
    client_for, conn, plex_set_up, tmp_path
):
    for n in range(setup_import._MAX_JOBS):
        ended = setup_import._Job(username="amy", kind="arr", state="failed")
        ended.ended_at = time.monotonic()
        setup_import._jobs[f"another-session-{n}"] = ended
    choice = {"plex_library": "1", "kind": "movie", "folder": str(tmp_path)}

    resp = client_for().post("/api/setup/import/plex", json={"choices": [choice]})

    assert resp.status_code == 429
    assert conn.execute("SELECT COUNT(*) FROM engine_root_folders").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM engine_library_settings").fetchone()[0] == 0


def test_cancel_stops_a_plex_adoption_at_its_next_title(client_for, plex_set_up, monkeypatch):
    started, release = threading.Event(), threading.Event()
    monkeypatch.setattr(service, "tmdb_client", lambda conn, key: object())
    monkeypatch.setattr(adopt_run, "prepare", lambda conn, choices: None)

    def run(conn, plex, tmdb, progress):
        started.set()
        release.wait(10)
        tmdb.find_by_tvdb(1)
        return {}

    monkeypatch.setattr(adopt_run, "run", run)
    client = client_for()
    job_id = client.post("/api/setup/import/plex", json={"choices": []}).json()["id"]
    assert started.wait(5)

    client.post(f"/api/setup/import/{job_id}/cancel")
    release.set()

    assert _until(_job(job_id), "failed").error["code"] == "cancelled"


def test_plex_that_cannot_be_read_ends_the_scan_without_its_error_text(
    client_for, plex_set_up, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)

    def ensure_scanned(conn, plex, progress):
        raise ConnectionError("http://192.168.1.30:32400/library?X-Plex-Token=plex-token-9f")

    monkeypatch.setattr(adopt_run, "ensure_scanned", ensure_scanned)
    client = client_for()

    job_id = client.post("/api/setup/import/plex/scan").json()["id"]
    _until(_job(job_id), "failed")
    resp = client.get(f"/api/setup/import/{job_id}")

    assert resp.json()["error"]["code"] == "unreachable"
    for where in (resp.text, caplog.text):
        assert "plex-token-9f" not in where


def _choose_libraries(conn: sqlite3.Connection, *ids: str) -> None:
    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at) VALUES ('plex_libraries', ?, 0,"
        " '2026')",
        (str(list(ids)).replace("'", '"'),),
    )
    conn.commit()


def _scanned_item(conn: sqlite3.Connection, library: str, path: str) -> None:
    conn.execute(
        "INSERT INTO media_items (id, title, media_type, plex_library_id, plex_rating_key,"
        " added_at, file_path, file_size_bytes) VALUES (?, 'x', 'movie', ?, ?, '2026', ?, 1)",
        (f"item-{library}-{path}", library, f"key-{path}", path),
    )
    conn.commit()


def _locations(conn: sqlite3.Connection, folders: str) -> None:
    """Plex's own folders for the chosen libraries, as a scan of them keeps them."""
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('setup_plex_locations', ?, 0, '2026')",
        (folders,),
    )
    conn.commit()


def test_a_scan_reads_plex_as_a_job_and_answers_with_the_suggestions(
    client_for, conn, plex_set_up, monkeypatch
):
    _choose_libraries(conn, "1")

    def ensure_scanned(conn, plex, progress):
        progress("sync", 0, 1)
        _scanned_item(conn, "1", "/media/films/A (2020)/a.mkv")
        _locations(conn, '{"1": ["/media/films"]}')

    monkeypatch.setattr(adopt_run, "ensure_scanned", ensure_scanned)
    client = client_for()

    resp = client.post("/api/setup/import/plex/scan")
    _until(_job(resp.json()["id"]), "done")
    view = client.get(f"/api/setup/import/{resp.json()['id']}").json()

    assert resp.status_code == 202
    assert (view["kind"], view["state"], view["phase"]) == ("scan", "done", "sync")
    assert view["summary"]["libraries"][0]["folder"] == "/media/films"
    assert _setting(conn, "setup_source") is None


def test_a_scan_is_one_job_for_its_session_and_is_in_nobody_s_way(
    client_for, plex_set_up, monkeypatch
):
    started, release = threading.Event(), threading.Event()

    def ensure_scanned(conn, plex, progress):
        started.set()
        release.wait(10)

    monkeypatch.setattr(adopt_run, "ensure_scanned", ensure_scanned)
    monkeypatch.setattr(service, "apply", lambda *a, **_: {"series": 0})
    client = client_for()
    first = client.post("/api/setup/import/plex/scan").json()["id"]
    assert started.wait(5)

    again = client.post("/api/setup/import/plex/scan")
    other = client_for("bea").post("/api/setup/import/app", json=BODY)
    release.set()

    assert (again.status_code, again.json()["id"]) == (202, first)
    assert other.status_code == 202
    assert _until(_job(first), "done")
    assert _until(_job(other.json()["id"]), "done")


def test_a_plex_adoption_reports_its_phase_by_name_for_the_page_to_word(
    client_for, plex_set_up, monkeypatch
):
    reported, release = threading.Event(), threading.Event()
    monkeypatch.setattr(adopt_run, "prepare", lambda conn, choices: None)

    def run(conn, plex, tmdb, progress):
        progress("adopt", 1, 3)
        reported.set()
        release.wait(10)
        return {
            "series": 0,
            "movies": 0,
            "wanted": 0,
            "skipped": [],
            "skipped_total": 0,
            "owed_total": 0,
        }

    monkeypatch.setattr(adopt_run, "run", run)
    client = client_for()
    job_id = client.post("/api/setup/import/plex", json={"choices": []}).json()["id"]
    assert reported.wait(5)

    view = client.get(f"/api/setup/import/{job_id}").json()
    release.set()

    assert (view["phase"], view["done"], view["total"]) == ("adopt", 1, 3)
    assert _until(_job(job_id), "done")


def test_cancel_stops_a_plex_adoption_with_no_tmdb_at_the_next_library(
    client_for, conn, plex_set_up, tmp_path, monkeypatch
):
    started, release = threading.Event(), threading.Event()

    class Plex:
        def get_libraries(self):
            return [{"id": "1", "type": "movie", "title": "Films", "folders": [str(tmp_path)]}]

        def get_movie_items(self, library):
            started.set()
            release.wait(10)
            return []

    monkeypatch.setattr(setup_import, "build_plex_from_db", lambda conn, key: Plex())
    choice = {"plex_library": "1", "kind": "movie", "folder": str(tmp_path)}
    client = client_for()
    job_id = client.post("/api/setup/import/plex", json={"choices": [choice]}).json()["id"]
    assert started.wait(5)

    client.post(f"/api/setup/import/{job_id}/cancel")
    release.set()

    assert _until(_job(job_id), "failed").error["code"] == "cancelled"
    assert _setting(conn, "setup_source") is None


def test_an_install_that_finished_setup_before_the_library_step_is_not_sent_back_to_it(
    client_for, conn
):
    for key, value in (
        ("plex_url", "u"),
        ("plex_token", "t"),
        ("plex_libraries", '["1"]'),
        ("setup_finished", "true"),
    ):
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, '2026')",
            (key, value),
        )
    conn.commit()

    assert client_for().get("/setup").headers["location"] == "/"
    assert _setting(conn, "setup_source") is None


def _starts(tmp_path) -> list[tuple[str, str, dict | None]]:
    choice = {"plex_library": "1", "kind": "movie", "folder": str(tmp_path)}
    return [
        ("post", "/api/setup/import/app", BODY),
        ("post", "/api/setup/import/plex", {"choices": [choice]}),
        ("post", "/api/setup/import/plex/scan", None),
    ]


def _send(client: TestClient, how: str, url: str, body: dict | None):
    return client.get(url) if how == "get" else client.post(url, json=body)


def _nothing_written(conn: sqlite3.Connection) -> None:
    assert setup_import._jobs == {}
    assert _setting(conn, "setup_source") is None
    assert conn.execute("SELECT COUNT(*) FROM engine_root_folders").fetchone()[0] == 0


@pytest.mark.parametrize("which", range(3))
def test_a_session_without_a_recent_password_starts_nothing_and_writes_nothing(
    client_for, conn, plex_set_up, tmp_path, which
):
    how, url, body = _starts(tmp_path)[which]

    resp = _send(client_for(recent=False), how, url, body)

    assert (resp.status_code, resp.json()["error"]) == (403, "reauth_required")
    _nothing_written(conn)


def test_going_on_without_a_recent_password_is_refused_and_the_move_keeps_waiting(
    client_for, conn, monkeypatch
):
    client = client_for()
    job = _holding(client, monkeypatch)
    revoke_reauth(conn, client.cookies.get(HOST_SESSION_COOKIE))

    resp = client.post(f"/api/setup/import/{job.id}/map", json={"folders": []})

    assert (resp.status_code, resp.json()["error"]) == (403, "reauth_required")
    assert job.held and not job.go.is_set()


def test_starts_past_thirty_an_hour_are_refused_on_every_start_route(
    client_for, conn, plex_set_up, monkeypatch
):
    monkeypatch.setattr(service, "apply", lambda *a, **_: {"series": 1})
    client = client_for()
    for _ in range(30):
        _until(_job(_start_arr(client)), "done")

    over = client.post("/api/setup/import/app", json=BODY)
    scan = client.post("/api/setup/import/plex/scan")

    assert (over.status_code, scan.status_code) == (429, 429)
    assert _setting(conn, "setup_source") == "arr"


def _holds_a_file(conn: sqlite3.Connection) -> None:
    movie = store.add_movie(conn, tmdb_id=9001, title="Harbour Lights", now="2026")
    store.add_movie_file(conn, movie, "Harbour Lights (2019)/film.mkv", "2026")
    conn.commit()


def _finish_setup(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('setup_finished', 'true', 0, '2026')"
    )
    conn.commit()


def test_an_empty_folder_moved_in_from_the_apps_is_used_at_once(
    client_for, conn, monkeypatch, tmp_path
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    folder = tmp_path / "anime"
    folder.mkdir()

    def apply(own, *_args, **_kwargs):
        store.add_root_folder(own, "anime", str(folder), "2026-03-01T12:00:00+00:00")
        return {"series": 0}

    monkeypatch.setattr(service, "apply", apply)
    client = client_for()

    _until(_job(_start_arr(client)), "done")

    assert presence.away(conn) == []
    assert (folder / ".mediaman-root").is_file()


@pytest.mark.parametrize("which", range(3))
def test_once_setup_has_finished_no_import_starts_and_nothing_is_written(
    client_for, conn, plex_set_up, tmp_path, which
):
    _finish_setup(conn)
    how, url, body = _starts(tmp_path)[which]

    resp = _send(client_for(), how, url, body)

    assert (resp.status_code, resp.json()["error"]) == (409, "setup_done")
    _nothing_written(conn)


@pytest.mark.parametrize("which", range(3))
def test_an_install_set_up_before_setup_was_saved_as_finished_starts_no_import(
    client_for, conn, plex_set_up, tmp_path, which
):
    client = client_for()  # someone already has an account
    conn.execute("DELETE FROM eviction_meta")
    connection._finish_setup_once(conn)
    conn.commit()
    how, url, body = _starts(tmp_path)[which]

    resp = _send(client, how, url, body)

    assert (resp.status_code, resp.json()["error"]) == (409, "setup_done")
    _nothing_written(conn)


def test_once_setup_has_finished_a_waiting_move_does_not_go_on(client_for, conn, monkeypatch):
    client = client_for()
    job = _holding(client, monkeypatch)
    _finish_setup(conn)

    resp = client.post(f"/api/setup/import/{job.id}/map", json={"folders": []})

    assert (resp.status_code, resp.json()["error"]) == (409, "setup_done")
    assert job.held and not job.go.is_set()


def test_an_import_running_as_setup_finishes_can_still_be_watched_and_stopped(
    client_for, conn, monkeypatch
):
    started, release = _slow_apply(monkeypatch)
    client = client_for()
    job_id = _start_arr(client)
    assert started.wait(5)
    _finish_setup(conn)

    polled = client.get(f"/api/setup/import/{job_id}")
    current = client.get("/api/setup/import")
    cancelled = client.post(f"/api/setup/import/{job_id}/cancel")
    release.set()

    assert (polled.status_code, polled.json()["state"]) == (200, "running")
    assert current.json()["job"]["id"] == job_id
    assert cancelled.status_code == 204
    assert _until(_job(job_id), "failed").error["code"] == "cancelled"


def test_the_validated_import_body_never_shows_its_keys():
    body = setup_import._ArrBody.model_validate(BODY)

    for shown in (repr(body), str(body), str(body.model_dump())):
        assert SONARR_KEY not in shown and RADARR_KEY not in shown


_EVERY_ROUTE = [
    ("get", "/api/setup/import"),
    ("post", "/api/setup/import/app"),
    ("post", "/api/setup/import/plex"),
    ("post", "/api/setup/import/plex/scan"),
    ("get", "/api/setup/import/some-id"),
    ("post", "/api/setup/import/some-id/map"),
    ("post", "/api/setup/import/some-id/cancel"),
]


@pytest.mark.parametrize(("how", "url"), _EVERY_ROUTE)
def test_nobody_signed_in_is_refused_every_route_and_nothing_starts(
    app, conn, plex_set_up, how, url
):
    client_body = BODY if url.endswith("app") else {"choices": []}

    resp = _send(TestClient(app, follow_redirects=False), how, url, client_body)

    assert resp.status_code == 401
    _nothing_written(conn)


@pytest.mark.parametrize(("how", "url"), _EVERY_ROUTE)
def test_a_viewer_is_refused_every_route_and_nothing_starts(app, conn, plex_set_up, how, url):
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, role, created_at)"
        " VALUES ('vic', 'unused', 'viewer', '2026')"
    )
    conn.commit()
    token = create_session(conn, "vic")
    grant_recent_reauth(conn, token, "vic")
    client = TestClient(app, follow_redirects=False)
    client.cookies.set(HOST_SESSION_COOKIE, token)
    client_body = BODY if url.endswith("app") else {"choices": []}

    resp = _send(client, how, url, client_body)

    assert resp.status_code == 403
    _nothing_written(conn)


def test_two_scans_asked_at_once_by_one_session_are_one_job(
    app, client_for, plex_set_up, monkeypatch
):
    release = threading.Event()
    monkeypatch.setattr(adopt_run, "ensure_scanned", lambda *a: release.wait(10))
    # Both asks look for a running scan before either has kept one.
    both_looked = threading.Barrier(2, timeout=2)
    find = setup_import._find

    def find_then_wait(*args):
        found = find(*args)
        with contextlib.suppress(threading.BrokenBarrierError):
            both_looked.wait()
        return found

    monkeypatch.setattr(setup_import, "_find", find_then_wait)
    first = client_for()
    second = TestClient(app, follow_redirects=False)
    second.cookies.set(HOST_SESSION_COOKIE, first.cookies.get(HOST_SESSION_COOKIE))
    answers: list = [None, None]

    def ask(n, client):
        answers[n] = client.post("/api/setup/import/plex/scan")

    asks = [threading.Thread(target=ask, args=(n, c)) for n, c in enumerate((first, second))]
    for t in asks:
        t.start()
    for t in asks:
        t.join(10)
    release.set()

    assert [a.status_code for a in answers] == [202, 202]
    assert answers[0].json()["id"] == answers[1].json()["id"]
    assert len(setup_import._jobs) == 1


def test_asking_again_for_a_running_scan_is_not_counted_as_a_start(
    client_for, plex_set_up, monkeypatch
):
    release = threading.Event()
    monkeypatch.setattr(adopt_run, "ensure_scanned", lambda *a: release.wait(10))
    monkeypatch.setattr(
        setup_import,
        "_START_LIMITER",
        RateLimiter(max_attempts=1, window_seconds=3600, key="actor"),
    )
    client = client_for()

    asks = [client.post("/api/setup/import/plex/scan") for _ in range(3)]
    release.set()

    assert [a.status_code for a in asks] == [202, 202, 202]
    assert len({a.json()["id"] for a in asks}) == 1


def test_a_start_refused_as_busy_is_not_counted(client_for, monkeypatch):
    started, release = _slow_apply(monkeypatch)
    monkeypatch.setattr(
        setup_import,
        "_START_LIMITER",
        RateLimiter(max_attempts=2, window_seconds=3600, key="actor"),
    )
    first = client_for()
    job = _job(_start_arr(first))
    assert started.wait(5)
    other = client_for("bea")

    busy = [other.post("/api/setup/import/app", json=BODY) for _ in range(3)]
    release.set()
    _until(job, "done")

    assert [b.json()["error"] for b in busy] == ["busy"] * 3
    assert other.post("/api/setup/import/app", json=BODY).status_code == 202


def test_cancel_is_not_held_back_by_the_polling_limit(client_for, monkeypatch):
    started, release = _slow_apply(monkeypatch)
    client = client_for()
    job_id = _start_arr(client)
    assert started.wait(5)
    while setup_import._POLL_LIMITER.check("amy"):
        pass

    cancelled = client.post(f"/api/setup/import/{job_id}/cancel")
    release.set()

    assert cancelled.status_code == 204
    assert _until(_job(job_id), "failed").error["code"] == "cancelled"


def test_a_folder_map_that_is_not_two_folders_starts_nothing(client_for, monkeypatch):
    client = client_for()
    job = _holding(client, monkeypatch)

    resp = client.post(
        f"/api/setup/import/{job.id}/map", json={"folders": [_place("/tv", "media/tv")]}
    )

    assert resp.status_code == 400 and resp.json()["error"] == "bad_root_map"
    assert job.held and not job.go.is_set()


def test_a_folder_map_the_library_refuses_ends_the_job_in_its_words(client_for, monkeypatch):
    from mediaman.domain.engine.migrate.reroot import RootMapRefused

    def apply(*a, **_):
        raise RootMapRefused("Nothing is under /tv.")

    monkeypatch.setattr(service, "apply", apply)

    job = _until(_job(_start_arr(client_for())), "failed")

    assert job.error == {"code": "bad_root_map", "message": "Nothing is under /tv."}


def _finish(app, client: TestClient) -> str | None:
    """What finishing setup does with the library, as its route calls it."""
    conn = app.state.db
    if not config_store.list_library_settings(conn):
        root = store.add_root_folder(conn, "movie", "/media/films", "2026")
        config_store.set_library_settings(conn, "1", kind="movie", root_folder_id=root)
        conn.commit()
    return setup_import.start_reading(
        app, "amy", client.cookies.get(HOST_SESSION_COOKIE), "192.168.1.5"
    )


def test_finishing_lets_a_waiting_move_s_keys_go_and_reads_plex(
    app, client_for, conn, plex_set_up, monkeypatch
):
    monkeypatch.setattr(service, "tmdb_client", lambda conn, key: object())
    summary = {
        "series": 1,
        "movies": 2,
        "wanted": 0,
        "skipped": [],
        "skipped_total": 0,
        "owed_total": 0,
    }
    monkeypatch.setattr(adopt_run, "run", lambda conn, plex, tmdb, progress: summary)
    waiting = _holding(client_for("bea"), monkeypatch)
    client = client_for()

    job_id = _finish(app, client)

    assert _until(_job(job_id), "done").summary == summary
    assert _until(waiting, "failed").targets is None
    assert _setting(conn, "setup_source") == "plex"


def test_a_reading_without_tmdb_or_cut_short_stays_owed(
    app, client_for, conn, plex_set_up, monkeypatch
):
    summary = {
        "series": 0,
        "movies": 2,
        "wanted": 0,
        "skipped": [],
        "skipped_total": 0,
        "owed_total": 0,
    }
    monkeypatch.setattr(adopt_run, "run", lambda conn, plex, tmdb, progress: summary)
    client = client_for()

    _until(_job(_finish(app, client)), "done")
    assert _setting(conn, "setup_source") == "plex_pending"

    def broken(*_):
        raise ConnectionError("Plex went away")

    monkeypatch.setattr(service, "tmdb_client", lambda conn, key: object())
    monkeypatch.setattr(adopt_run, "run", broken)
    _until(_job(_finish(app, client)), "failed")
    assert _setting(conn, "setup_source") == "plex_pending"


def test_finishing_while_a_move_is_applied_leaves_it_be_and_starts_nothing_beside_it(
    app, client_for, conn, plex_set_up, monkeypatch
):
    applying, release = threading.Event(), threading.Event()

    def apply(*_a, **_k):
        applying.set()
        release.wait(10)
        return {"series": 1}

    monkeypatch.setattr(service, "apply", apply)
    client = client_for()
    move = _job(_start_arr(client))
    assert applying.wait(5)

    assert _finish(app, client) is None
    assert _setting(conn, "setup_source") == "plex_pending"
    release.set()

    assert _until(move, "done").summary == {"series": 1}
    assert _setting(conn, "setup_source") == "arr"


class _RenamedSonarr(FakeSonarr):
    """A Sonarr that calls the folder its files are in /srv/tv."""

    def root_folders(self):
        return [{"path": "/srv/tv"}]

    def series(self):
        return [{**s, "path": f"/srv/tv/{s['title']}"} for s in super().series()]


def test_a_folder_that_is_none_of_ours_is_typed_without_the_keys_being_sent_again(
    client_for, conn, tmp_path, monkeypatch
):
    (tmp_path / "tv").mkdir()
    _fake_readers(monkeypatch, _RenamedSonarr(tmp_path / "tv", 2))
    client = client_for()
    job = _job(_start_arr(client, {"apps": [SERIES_APP]}))
    url = f"/api/setup/import/{job.id}"
    lost = [{"path": "/srv/tv", "app": "sonarr"}]
    assert _until(job, "failed").error["folders"] == lost

    # A folder that is not there first, then the right one.
    wrong = client.post(f"{url}/map", json={"folders": [_place("/srv/tv", "/not/there")]})
    assert wrong.status_code == 202
    assert _until(job, "failed").error["folders"] == lost
    client.post(f"{url}/map", json={"folders": [_place("/srv/tv", str(tmp_path / "tv"))]})

    assert _until(job, "done").summary["series"] == 2
    assert [r["path"] for r in conn.execute("SELECT path FROM engine_root_folders")] == [
        str(tmp_path / "tv")
    ]


def test_an_import_under_other_names_goes_into_the_library_s_own_folders_unasked(
    client_for, conn, tmp_path, monkeypatch
):
    for name, kind in (("tv", "tv"), ("other", "tv"), ("films", "movie")):
        (tmp_path / name).mkdir()
        store.add_root_folder(conn, kind, str(tmp_path / name), "2026")
    conn.commit()
    _fake_readers(monkeypatch, _RenamedSonarr(tmp_path / "tv", 2))

    job = _until(_job(_start_arr(client_for(), {"apps": [SERIES_APP]})), "done", "failed")

    assert job.state == "done", job.error
    held = conn.execute(
        "SELECT r.path, COUNT(*) FROM engine_episode_files f JOIN engine_series s"
        " ON s.id = f.series_id JOIN engine_root_folders r ON r.id = s.root_folder_id GROUP BY 1"
    ).fetchall()
    assert [tuple(row) for row in held] == [(str(tmp_path / "tv"), 4)]
    assert conn.execute("SELECT COUNT(*) FROM engine_root_folders").fetchone()[0] == 3


class _RenamedRadarr(FakeRadarr):
    """A films app that calls its folder what the series app calls its own."""

    def root_folders(self):
        return [{"path": "/srv/tv"}]

    def movies(self):
        return [{**m, "path": f"/srv/tv/{m['title']}"} for m in super().movies()]


def test_two_folders_of_one_name_that_are_both_lost_are_each_asked_for_and_each_taken(
    client_for, conn, tmp_path, monkeypatch
):
    (tmp_path / "tv").mkdir()
    (tmp_path / "films").mkdir()
    _fake_readers(
        monkeypatch, _RenamedSonarr(tmp_path / "tv", 2), _RenamedRadarr(tmp_path / "films", 2, 2)
    )
    client = client_for()
    job = _job(_start_arr(client))

    lost = _until(job, "failed").error["folders"]
    places = [_place("/srv/tv", str(tmp_path / "tv"))]
    places.append(_place("/srv/tv", str(tmp_path / "films"), "radarr"))
    client.post(f"/api/setup/import/{job.id}/map", json={"folders": places})

    assert [(f["path"], f["app"]) for f in lost] == [("/srv/tv", "sonarr"), ("/srv/tv", "radarr")]
    assert _until(job, "done").summary["skipped_total"] == 0
    assert dict(conn.execute("SELECT kind, path FROM engine_root_folders").fetchall()) == {
        "tv": str(tmp_path / "tv"),
        "movie": str(tmp_path / "films"),
    }


def test_a_folder_not_found_once_setup_has_finished_is_not_waited_for_and_plex_is_read(
    client_for, conn, tmp_path, monkeypatch
):
    read, looking, finished = threading.Event(), threading.Event(), threading.Event()

    def reading(job, *_args):
        _ends_at_once(job)
        read.set()

    monkeypatch.setattr(setup_import, "_run_plex", reading)

    def apply(*_args, **_kwargs):
        looking.set()
        finished.wait(10)
        raise service.MissingRootsError([("/srv/tv", "sonarr")])

    monkeypatch.setattr(service, "apply", apply)
    client = client_for()
    move = _job(_start_arr(client, {"apps": [SERIES_APP]}))
    assert looking.wait(5)
    _owed(conn, tmp_path, monkeypatch, tmdb_read_token="t")
    finished.set()
    _until_let_go(move)

    assert read.wait(5)
    assert (move.held, move.targets, move.error["code"]) == (False, None, "failed")
    assert client.get("/api/setup/import").json()["job"]["kind"] == "plex"


def test_a_map_for_a_move_that_no_longer_waits_is_expired(client_for, monkeypatch):
    client = client_for()
    job = _holding(client, monkeypatch)
    client.post(f"/api/setup/import/{job.id}/cancel")
    _until_let_go(job)

    body = {"folders": [_place("/srv/tv", "/media/tv")]}
    resp = client.post(f"/api/setup/import/{job.id}/map", json=body)

    assert (resp.status_code, resp.json()["error"]) == (404, "expired")
    assert job.targets is None


def test_a_page_learns_of_an_import_of_another_sign_in_that_is_in_the_way(client_for, monkeypatch):
    started, release = _slow_apply(monkeypatch)
    job = _job(_start_arr(client_for()))
    assert started.wait(5)
    other = client_for("bea")

    during = other.get("/api/setup/import").json()
    release.set()
    _until(job, "done")
    after = other.get("/api/setup/import").json()

    assert during["job"] is None and during["elsewhere"] == {"kind": "arr", "state": "running"}
    assert after["elsewhere"] is None


def test_a_reading_still_owed_may_start_after_setup_finished_and_uses_the_saved_folders(
    client_for, conn, plex_set_up, tmp_path, monkeypatch
):
    monkeypatch.setattr(service, "tmdb_client", lambda conn, key: object())
    summary = {
        "series": 1,
        "movies": 0,
        "wanted": 0,
        "skipped": [],
        "skipped_total": 0,
        "owed_total": 0,
    }
    monkeypatch.setattr(adopt_run, "run", lambda conn, plex, tmdb, progress: summary)
    insert_settings(conn, setup_finished="true", setup_source="plex_pending")
    client = client_for()

    early = _until(_job(client.post("/api/setup/import/plex", json={}).json()["id"]), "failed")
    adopt_run.prepare(conn, [{"plex_library": "1", "kind": "tv", "folder": str(tmp_path)}])
    late = _until(_job(client.post("/api/setup/import/plex", json={}).json()["id"]), "done")

    assert early.error["code"] == "bad_choice"  # no library has a folder yet
    assert late.summary == summary and _setting(conn, "setup_source") == "plex"
    _holds_a_file(conn)
    assert client.post("/api/setup/import/plex", json={}).json()["error"] == "setup_done"


def test_a_move_of_one_app_that_ends_after_setup_finished_leaves_the_reading_owed(
    app, client_for, conn, plex_set_up, monkeypatch
):
    applying, release = threading.Event(), threading.Event()

    def apply(*_a, **_k):
        applying.set()
        release.wait(10)
        return {"movies": 1}

    monkeypatch.setattr(service, "apply", apply)
    client = client_for()
    move = _job(_start_arr(client, {"apps": [FILMS_APP]}))
    assert applying.wait(5)
    _finish(app, client)
    release.set()

    _until(move, "done")
    assert _setting(conn, "setup_source") == "plex_pending"


def test_finishing_with_a_plex_that_does_not_answer_holds_nobody_up_and_leaves_the_reading_owed(
    app, client_for, conn, monkeypatch
):
    asked, release = threading.Event(), threading.Event()

    def silent(_conn, _key):
        asked.set()
        release.wait(10)
        raise ConnectionError("http://192.168.1.20:32400?X-Plex-Token=secret timed out")

    monkeypatch.setattr(setup_import, "build_plex_from_db", silent)
    client = client_for()

    job = _job(_finish(app, client))
    assert asked.wait(5)
    # Plex is still silent: both answer, and only the one reading is there.
    assert setup_import._jobs_lock.acquire(timeout=1)
    setup_import._jobs_lock.release()
    assert client.get(f"/api/setup/import/{job.id}").json()["state"] == "running"
    assert _finish(app, client) == job.id
    release.set()

    assert _until(job, "failed").error["code"] == "unreachable"
    assert "secret" not in client.get(f"/api/setup/import/{job.id}").text
    assert _setting(conn, "setup_source") == "plex_pending"


def test_a_library_read_from_plex_wants_nothing_old_and_no_better_copy_but_a_new_episode(
    app, client_for, conn, tmp_path, monkeypatch
):
    films, tv = tmp_path / "films", tmp_path / "tv"
    film = plex_fakes._touch(f"{films}/Film (2020)/Film.2020.720p.WEB-DL.mkv")
    first = plex_fakes._touch(f"{tv}/Show/Season 01/Show.S01E01.720p.WEB-DL.mkv")
    plex = plex_fakes.FakePlex(
        movies={"1": [plex_fakes._movie("Film", 50, film)]},
        seasons={"2": [plex_fakes._season("Show", "s", 1, 7, 70, first)]},
        locations={"1": [str(films)], "2": [str(tv)]},
    )
    monkeypatch.setattr(setup_import, "build_plex_from_db", lambda *_: plex)
    # Season one has a second episode, long aired, that Plex lacks.
    tmdb = plex_fakes.FakeTmdb({70: plex_fakes._info(7, 70, "Show")})
    monkeypatch.setattr(service, "tmdb_client", lambda *_: tmdb)
    adopt_run.prepare(
        conn,
        [
            {"plex_library": "1", "kind": "movie", "folder": str(films)},
            {"plex_library": "2", "kind": "tv", "folder": str(tv)},
        ],
    )

    done = _until(_job(_finish(app, client_for())), "done").summary

    assert (done["movies"], done["series"], done["skipped_total"]) == (1, 1, 0)
    assert wanted.wanted_movies(conn, lambda *_: True) == []
    assert wanted.wanted_episodes(conn, lambda *_: True) == []
    show = conn.execute("SELECT id FROM engine_series").fetchone()[0]
    listed = [
        {"season_number": 1, "episode_number": n, "tmdb_episode_id": 70 + n, "air_date_utc": aired}
        for n, aired in ((1, "2020-01-01"), (2, "2020-01-08"), (3, "2030-01-01"))
    ]
    store.refresh_episodes(conn, show, listed, "2026-01-02T00:00:00+00:00")
    assert [e["episode_number"] for e in wanted.wanted_episodes(conn, lambda *_: True)] == [3]


def _two_film_libraries(conn, tmp_path) -> plex_fakes.FakePlex:
    """Two libraries of one film each, with their folders saved."""
    listed = {}
    for library in ("1", "2"):
        folder = f"{tmp_path}/films{library}"
        path = plex_fakes._touch(f"{folder}/Film {library} (2020)/film.mkv")
        listed[library] = [plex_fakes._movie(f"Film {library}", int(library), path)]
        root = store.add_root_folder(conn, "movie", folder, "2026")
        config_store.set_library_settings(
            conn, library, kind="movie", root_folder_id=root, monitor_new="none"
        )
    conn.commit()
    return plex_fakes.FakePlex(movies=listed)


def test_a_reading_that_plex_cut_short_can_be_done_again_after_setup_finished(
    app, client_for, conn, tmp_path, monkeypatch
):
    plex = _two_film_libraries(conn, tmp_path)
    insert_settings(conn, plex_url="http://plex.example", plex_token="t")
    second = plex.movies.pop("2")  # listing it fails
    monkeypatch.setattr(setup_import, "build_plex_from_db", lambda *_: plex)
    monkeypatch.setattr(service, "tmdb_client", lambda *_: plex_fakes.FakeTmdb({}))
    client = client_for()

    part = _until(_job(_finish(app, client)), "done").summary
    _finish_setup(conn)
    assert (part["movies"], part["owed_total"]) == (1, 1)
    assert _setting(conn, "setup_source") == "plex_pending"

    plex.movies["2"] = second
    again = client.post("/api/setup/import/plex", json={})
    rest = _until(_job(again.json()["id"]), "done").summary

    assert (rest["movies"], rest["owed_total"]) == (2, 0)  # those the first reading took too
    assert _setting(conn, "setup_source") == "plex"


def test_a_disk_that_does_not_answer_ends_the_reading_and_frees_the_next(
    app, client_for, conn, tmp_path, monkeypatch
):
    plex = _two_film_libraries(conn, tmp_path)
    monkeypatch.setattr(setup_import, "build_plex_from_db", lambda *_: plex)
    monkeypatch.setattr(service, "tmdb_client", lambda *_: plex_fakes.FakeTmdb({}))
    back, real = threading.Event(), on_disk._size
    monkeypatch.setattr(
        on_disk, "_size", lambda path: real(path) if "films1" in path else back.wait(10) and None
    )
    monkeypatch.setattr(on_disk, "LOOK_SECONDS", 0.2)
    client = client_for()

    done = _until(_job(_finish(app, client)), "done").summary

    assert (done["movies"], done["owed_total"]) == (1, 1)
    assert _setting(conn, "setup_source") == "plex_pending" and not setup_import.bringing_in()
    back.set()


@pytest.mark.parametrize("path", ["/api/setup/import/plex", "/api/setup/import/plex/scan"])
def test_starting_a_reading_does_not_wait_for_a_plex_that_never_answers(
    client_for, conn, monkeypatch, path
):
    release = threading.Event()

    class Silent:
        def __init__(self, *_):
            release.wait(5)
            raise ConnectionError("gone")

    insert_settings(conn, plex_url="http://plex.example", plex_token="t")
    monkeypatch.setattr("mediaman.domain.library.metadata.plex.PlexClient", Silent)
    client = client_for()
    started = time.monotonic()

    answer = client.post(path, json={})

    took = time.monotonic() - started
    release.set()
    assert answer.status_code == 202, answer.text
    assert took < 3


def test_a_reading_takes_nothing_from_a_server_the_libraries_were_not_chosen_on(
    client_for, conn, plex_set_up, monkeypatch
):
    plex = plex_fakes.FakePlex()
    identity = type("Identity", (), {"machineIdentifier": "shed-id"})()
    plex.server = type("Server", (), {"identity": lambda _: identity})()
    insert_settings(conn, plex_libraries='["1"]', setup_plex_server="attic-id")
    ran: list = []
    monkeypatch.setattr(setup_import, "build_plex_from_db", lambda *_: plex)
    monkeypatch.setattr(service, "tmdb_client", lambda *_: object())
    monkeypatch.setattr(adopt_run, "prepare", lambda *_: None)
    monkeypatch.setattr(adopt_run, "run", lambda *a: ran.append(a))
    client = client_for()

    started = client.post("/api/setup/import/plex", json={"choices": []}).json()
    job = _until(_job(started["id"]), "done", "failed")

    assert (job.state, ran) == ("failed", [])
    assert job.error["code"] == "other_server"


def _stopped_move(client, monkeypatch, failure) -> tuple[str, setup_import._Job]:
    """A move whose apply fails with *failure*, waited for until it has."""

    def broken(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(service, "apply", broken)
    job_id = _start_arr(client)
    return job_id, _until(_job(job_id), "failed")


def _silent_disk() -> Exception:
    failure = service.MigrationError("The disk does not answer.")
    failure.__cause__ = on_disk.DiskSilent("/media/tv")
    return failure


@pytest.mark.parametrize(
    ("failure", "given_up"),
    [
        (service.FilesMissing(["one file is missing"]), "cancel"),
        (service.MissingRootsError([("/media/tv", "sonarr")]), "finish"),
        (_silent_disk(), "wait"),
    ],
    ids=["missing files", "missing folders", "silent disk"],
)
def test_a_move_a_disk_stopped_keeps_its_keys_to_try_again_until_it_is_given_up(
    client_for, monkeypatch, caplog, failure, given_up
):
    caplog.set_level(logging.DEBUG)
    client = client_for()
    job_id, job = _stopped_move(client, monkeypatch, failure)

    shown = client.get(f"/api/setup/import/{job_id}")
    assert shown.json()["held"] is True
    assert SONARR_KEY not in shown.text + caplog.text and RADARR_KEY not in shown.text + caplog.text

    if given_up == "wait":
        # Only now: the wait before this one must outlast a slow machine.
        monkeypatch.setattr(setup_import, "_HELD_SECONDS", 0.5)
    again = client.post(f"/api/setup/import/{job_id}/map", json={"folders": []})

    assert again.status_code == 202, again.text
    assert _until(job, "failed").error is not None
    if given_up == "cancel":
        client.post(f"/api/setup/import/{job_id}/cancel")
    elif given_up == "finish":
        setup_import.let_waiting_moves_go()
    _until_let_go(job)
    assert job.targets is None
    assert client.get(f"/api/setup/import/{job_id}").json().get("held") is None


def test_a_move_an_app_broke_off_keeps_no_keys(client_for, monkeypatch):
    client = client_for()

    job_id, job = _stopped_move(client, monkeypatch, service.ArrUnreachable("Sonarr is gone."))

    _until(job, "failed")
    assert job.targets is None
    assert client.get(f"/api/setup/import/{job_id}").json().get("held") is None


def _ends_at_once(job, *_args) -> None:
    """Stands in for a job's own work: it is done as soon as it starts."""
    job.state = "done"
    setup_import._end(job)


def test_after_setup_plex_may_be_read_again_while_files_it_did_not_find_are_left(
    client_for, conn, monkeypatch
):
    insert_settings(conn, plex_url="http://plex.example", plex_token="t", setup_source="plex")
    _finish_setup(conn)
    monkeypatch.setattr(setup_import, "_run_plex", _ends_at_once)
    _holds_a_file(conn)
    client = client_for()
    assert client.post("/api/setup/import/plex", json={}).json()["error"] == "setup_done"
    conn.execute(
        "INSERT INTO engine_meta (key, value) VALUES ('plex_reading_missing', '{\"1\": 2}')"
    )
    conn.commit()

    assert client.post("/api/setup/import/plex", json={}).status_code == 202


def _read_once(conn, tmp_path, monkeypatch, *, source="plex"):
    """A finished install whose reading held library 1 alone, over two libraries of films."""
    plex = _two_film_libraries(conn, tmp_path)
    insert_settings(
        conn,
        plex_url="http://plex.example",
        plex_token="t",
        plex_libraries='["1", "2"]',
        setup_read_libraries='["1"]',
        setup_source=source,
    )
    _finish_setup(conn)
    monkeypatch.setattr(setup_import, "build_plex_from_db", lambda *_: plex)
    monkeypatch.setattr(service, "tmdb_client", lambda *_: plex_fakes.FakeTmdb({}))
    return plex


def test_a_library_switched_on_after_setup_can_be_read_and_keeps_what_was_chosen_for_it(
    client_for, conn, tmp_path, monkeypatch
):
    _read_once(conn, tmp_path, monkeypatch)
    for library in ("1", "2"):
        settings = config_store.get_library_settings(conn, library)
        config_store.set_library_settings(
            conn, library, kind="movie", root_folder_id=settings["root_folder_id"],
            monitor_new="all",
        )  # fmt: skip
    client = client_for()

    resp = client.post("/api/setup/import/plex", json={})

    assert resp.status_code == 202, resp.text
    _until(_job(resp.json()["id"]), "done")
    follows = {
        library: config_store.get_library_settings(conn, library)["monitor_new"]
        for library in ("1", "2")
    }
    assert follows == {"1": "all", "2": "all"}
    monitored = dict(conn.execute("SELECT title, monitored FROM engine_movies"))
    assert monitored["Film 2"] == 1


def test_a_reading_that_found_nothing_can_be_run_again_until_something_is_there(
    client_for, conn, tmp_path, monkeypatch
):
    _read_once(conn, tmp_path, monkeypatch)
    conn.execute("UPDATE settings SET value = '[\"1\", \"2\"]' WHERE key = 'setup_read_libraries'")
    conn.commit()
    client = client_for()

    again = client.post("/api/setup/import/plex", json={})
    assert again.status_code == 202, again.text
    _until(_job(again.json()["id"]), "done")

    assert conn.execute("SELECT COUNT(*) FROM engine_movie_files").fetchone()[0] == 2
    refused = client.post("/api/setup/import/plex", json={})
    assert (refused.status_code, refused.json()["error"]) == (409, "setup_done")


@pytest.mark.parametrize(
    ("finished", "source", "mode", "starts"),
    [
        (True, "plex_pending", "on", True),
        (False, "plex_pending", "on", False),
        (True, "plex", "on", False),
        (True, "plex_pending", "off", False),
    ],
)
def test_a_reading_still_owed_starts_by_itself(
    app, conn, tmp_path, monkeypatch, finished, source, mode, starts
):
    plex = _two_film_libraries(conn, tmp_path)
    insert_settings(
        conn,
        plex_url="http://plex.example",
        plex_token="t",
        plex_libraries='["1", "2"]',
        tmdb_read_token="t",
        setup_source=source,
    )
    if finished:
        _finish_setup(conn)
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    monkeypatch.setattr(setup_import, "build_plex_from_db", lambda *_: plex)
    monkeypatch.setattr(service, "tmdb_client", lambda *_: None)
    started = []
    monkeypatch.setattr(setup_import, "_run_plex", _ends_at_once)
    monkeypatch.setattr(
        setup_import,
        "_start",
        lambda work, job, *args: (started.append(job.kind), work(job, *args)),
    )

    setup_import.read_if_owed(app, "amy", "")

    assert started == (["plex"] if starts else [])


def test_saving_the_tmdb_token_starts_a_reading_that_was_waiting_for_it(
    app_factory, authed_client, conn, monkeypatch
):
    from mediaman.web.routes.settings import router as settings_router

    admin = authed_client(app_factory(settings_router, conn=conn), conn, with_reauth=True)
    asked = []
    monkeypatch.setattr(setup_import, "read_if_owed", lambda app, actor, ip: asked.append(actor))

    assert admin.put("/api/settings", json={"base_url": "http://mediaman.example"}).is_success
    assert asked == []
    assert admin.put("/api/settings", json={"tmdb_read_token": "a-made-up-token"}).is_success
    assert len(asked) == 1


def test_a_start_reads_what_is_still_owed(app, monkeypatch):
    from mediaman import app as app_module

    asked = []
    monkeypatch.setattr(setup_import, "read_at_start", lambda app: asked.append(app))
    monkeypatch.setattr(app_module.threading, "Thread", lambda **_: _NoThread())
    app.state.config = type("Config", (), {"secret_key": "a" * 64})()

    app_module._run_startup_reconciliation(app)

    assert len(asked) == 1


class _NoThread:
    def start(self) -> None:
        pass


def _owed(conn, tmp_path, monkeypatch, **more):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    plex = _two_film_libraries(conn, tmp_path)
    insert_settings(
        conn,
        plex_url="http://plex.example",
        plex_token="t",
        plex_libraries='["1", "2"]',
        setup_source="plex_pending",
        **more,
    )
    _finish_setup(conn)
    monkeypatch.setattr(setup_import, "build_plex_from_db", lambda *_: plex)
    monkeypatch.setattr(service, "tmdb_client", lambda *_: None)


def test_an_owed_reading_waits_for_the_tmdb_token(app, conn, tmp_path, monkeypatch):
    _owed(conn, tmp_path, monkeypatch)
    monkeypatch.setattr(setup_import, "_start", lambda *a: pytest.fail("a reading started"))

    assert setup_import.read_if_owed(app, "amy", "") is None


@pytest.mark.parametrize(("failures", "tries"), [(0, 1), (2, 3), (9, 4)])
def test_a_reading_at_a_start_is_tried_again_a_few_times_while_plex_is_not_up(
    app, conn, tmp_path, monkeypatch, failures, tries
):
    _owed(conn, tmp_path, monkeypatch, tmdb_read_token="t")
    ran = []

    def run(job, *_args):
        ran.append(job)
        if len(ran) <= failures:
            setup_import._fail(job, setup_import._PLEX_UNREADABLE)
        else:
            job.state = "done"
        setup_import._end(job)

    monkeypatch.setattr(setup_import, "_run_plex", run)
    monkeypatch.setattr(setup_import, "_start", lambda work, *args: work(*args))
    monkeypatch.setattr(setup_import, "_AGAIN_AFTER", (0, 0, 0))

    setup_import._read_at_start(app)

    assert len(ran) == tries


def _readings_with_a_download_slipping_in(conn, tmp_path, monkeypatch, times):
    """An owed reading under which a film's download starts again after each of the first
    *times* stoppings; holds the film, the grabs and the readings run."""
    _owed(conn, tmp_path, monkeypatch, tmdb_read_token="t")
    monkeypatch.setattr(service, "tmdb_client", lambda *_: plex_fakes.FakeTmdb({}))
    # With a size, Plex's file is known to be whole, so a download of the film is stopped.
    setup_import.build_plex_from_db().movies["1"][0]["tracked_files"][0]["size"] = 1
    (root,) = [r["id"] for r in store.list_root_folders(conn) if r["path"].endswith("films1")]
    film = store.add_movie(
        conn, tmdb_id=1, title="Film 1", now="2026-03-01", root_folder_id=root, path="Film 1"
    )
    conn.commit()
    stop, grabs, read = adopt_plex.stop_downloads, [], []

    def stop_then_press(own, now, **items):
        stopped = stop(own, now, **items)
        if len(grabs) < times:
            grab = state.begin_grab(
                own, tracking_id=f"late{len(grabs)}", kind="movie", title_id=film,
                release_title="R", origin="press", now=now, movie_id=film,
            )  # fmt: skip
            grabs.append(grab)
        return stopped

    run = setup_import._run_plex
    monkeypatch.setattr(adopt_plex, "stop_downloads", stop_then_press)
    monkeypatch.setattr(setup_import, "_run_plex", lambda *args: (read.append(1), run(*args)))
    monkeypatch.setattr(setup_import, "_start", lambda work, *args: work(*args))
    monkeypatch.setattr(setup_import, "_AGAIN_AFTER", (0, 0, 0))
    return film, grabs, read


@pytest.mark.parametrize("at_a_start", [False, True])
def test_a_title_owed_for_a_download_gets_a_reading_of_its_own(
    app, conn, tmp_path, monkeypatch, at_a_start
):
    film, grabs, read = _readings_with_a_download_slipping_in(
        conn, tmp_path, monkeypatch, adopt_plex.TRIES
    )

    if at_a_start:
        setup_import._read_at_start(app)
    else:
        setup_import.read_if_owed(app, "amy", "")

    assert len(read) == 2
    assert store.get_movie(conn, film)["file_id"] is not None
    assert {state.get_grab(conn, g)["state"] for g in grabs} == {"cancelled"}
    assert _setting(conn, "setup_source") == "plex"


def test_a_download_that_never_stops_slipping_in_is_read_for_only_a_few_times(
    app, conn, tmp_path, monkeypatch
):
    _, _, read = _readings_with_a_download_slipping_in(conn, tmp_path, monkeypatch, 99)

    setup_import.read_if_owed(app, "amy", "")

    assert len(read) == 1 + len(setup_import._AGAIN_AFTER)
    assert _setting(conn, "setup_source") == "plex_pending"  # so the next start reads it


def test_a_reading_mediaman_started_is_the_admins_own_and_not_another_sign_ins(
    app, client_for, conn, tmp_path, monkeypatch
):
    _owed(conn, tmp_path, monkeypatch, tmdb_read_token="t")
    monkeypatch.setattr(setup_import, "_start", lambda *a: None)
    job = setup_import.read_if_owed(app, "mediaman", "")
    client = client_for()

    told = client.get("/api/setup/import").json()

    assert (told["job"]["id"], told["elsewhere"]) == (job.id, None)
    assert client.get(f"/api/setup/import/{job.id}").json()["state"] == "running"
    setup_import._end(job)
    job.state = "done"


def test_no_scan_takes_the_place_of_a_move_that_waits_to_go_on(client_for, conn, monkeypatch):
    insert_settings(conn, plex_url="http://plex.example", plex_token="t")
    monkeypatch.setattr(setup_import, "_start", lambda *a: None)
    monkeypatch.setattr(setup_import, "plex_connector", lambda *a: object())
    client = client_for()
    move = _job(_start_arr(client))
    move.state, move.held = "failed", True

    resp = client.post("/api/setup/import/plex/scan")

    assert (resp.status_code, resp.json()["error"]) == (409, "busy")
    assert client.get("/api/setup/import").json()["job"]["id"] == move.id
    assert not move.stop
    move.state, move.held = "done", False
    setup_import._end(move)


def test_a_reading_that_was_stopped_at_a_start_is_not_tried_again(app, conn, tmp_path, monkeypatch):
    _owed(conn, tmp_path, monkeypatch, tmdb_read_token="t")
    ran = []

    def run(job, *_args):
        ran.append(job)
        setup_import._fail(job, setup_import._CANCELLED)
        setup_import._end(job)

    monkeypatch.setattr(setup_import, "_run_plex", run)
    monkeypatch.setattr(setup_import, "_start", lambda work, *args: work(*args))
    monkeypatch.setattr(setup_import, "_AGAIN_AFTER", (0, 0, 0))

    setup_import._read_at_start(app)

    assert len(ran) == 1


def test_a_reading_by_hand_takes_away_the_ended_one_mediaman_started(
    app, client_for, conn, monkeypatch, tmp_path
):
    _owed(conn, tmp_path, monkeypatch, tmdb_read_token="t")
    monkeypatch.setattr(setup_import, "_run_plex", _ends_at_once)
    monkeypatch.setattr(setup_import, "_start", lambda work, *args: work(*args))
    own = setup_import.read_if_owed(app, "mediaman", "")
    setup_import._fail(own, setup_import._PLEX_UNREADABLE)

    assert client_for().post("/api/setup/import/plex", json={}).status_code == 202

    assert client_for().get("/api/setup/import").json()["job"] is None


@pytest.mark.parametrize("finished_first", [False, True])
def test_episodes_an_import_left_out_are_looked_for_again_once_no_import_can_follow(
    client_for, conn, monkeypatch, tmp_path, finished_first
):
    folder = tmp_path / "tv"
    folder.mkdir()
    _fake_readers(monkeypatch, sonarr=FakeSonarr(folder, 2))
    # The second episode of each series is not on disk, so the import stops partway.
    real = on_disk._size
    monkeypatch.setattr(on_disk, "_size", lambda p: None if p.endswith("E02.mkv") else real(p))
    client = client_for()

    def not_wanted() -> int:
        return conn.execute(
            "SELECT COUNT(*) FROM engine_episodes WHERE file_id IS NULL AND NOT monitored"
        ).fetchone()[0]

    if finished_first:
        # Setup finishes while the import is being applied.
        apply = service.apply

        def apply_as_setup_finishes(own, *args, **kwargs):
            with write_transaction(own):
                _finish_setup(own)
            return apply(own, *args, **kwargs)

        monkeypatch.setattr(service, "apply", apply_as_setup_finishes)
        _until(_job(_start_arr(client, {"apps": [SERIES_APP]})), "failed")
    else:
        _until(_job(_start_arr(client, {"apps": [SERIES_APP]})), "failed")
        assert not_wanted() == 2  # the import can still be tried again
        assert client.post("/api/setup/finish", json={}).status_code == 200

    assert not_wanted() == 0


def test_a_good_import_is_not_shown_as_failed_when_looking_again_fails(
    client_for, conn, monkeypatch, tmp_path
):
    folder = tmp_path / "tv"
    folder.mkdir()
    _fake_readers(monkeypatch, sonarr=FakeSonarr(folder, 1))
    apply = service.apply

    def apply_as_setup_finishes(own, *args, **kwargs):
        with write_transaction(own):
            _finish_setup(own)
        return apply(own, *args, **kwargs)

    def unable(_conn):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(service, "apply", apply_as_setup_finishes)
    monkeypatch.setattr(adopt_titles, "want_left_out", unable)
    job = _job(_start_arr(client_for(), {"apps": [SERIES_APP]}))

    assert _until(job, "done", "failed").state == "done"


@pytest.mark.parametrize("finished", [True, False])
def test_a_start_wants_again_what_an_import_left_out_once_setup_is_finished(
    app, conn, monkeypatch, finished
):
    from mediaman import app as app_module

    series = store.add_series(conn, tmdb_id=1, title="Series 1", now="2026-01-01")
    store.add_season(conn, series, 1)
    was_wanted, never_wanted, since_come = (
        store.add_episode(conn, series, 1, number, monitored=False) for number in (1, 2, 3)
    )
    store.add_episode_file(conn, since_come, "Season 1/E03.mkv", "2026-01-02")
    with write_transaction(conn):
        adopt_titles._keep_left_out(
            conn, series, {was_wanted: True, never_wanted: False, since_come: True}
        )
    if finished:
        _finish_setup(conn)
    monkeypatch.setattr(app_module.threading, "Thread", lambda **_: _NoThread())
    app.state.config = type("Config", (), {"secret_key": "a" * 64})()

    def wanted_now() -> list[bool]:
        ids = (was_wanted, never_wanted, since_come)
        return [bool(store.get_episode(conn, e)["monitored"]) for e in ids]

    app_module._run_startup_reconciliation(app)

    assert wanted_now() == [finished, False, False]

    # A person who stops wanting it after that is not overruled by the next start.
    store.set_episodes_monitored(conn, [was_wanted], False)
    app_module._run_startup_reconciliation(app)

    assert wanted_now() == [False, False, False]


class _Killed(BaseException):
    """mediaman ends here, as a restart ends it."""


def test_a_restart_during_an_import_is_told_and_what_it_left_out_is_wanted_once_setup_ends(
    client_for, conn, monkeypatch, tmp_path
):
    (tmp_path / "tv").mkdir()
    _fake_readers(monkeypatch, sonarr=FakeSonarr(tmp_path / "tv", 4))
    # The second episode of the first two series is not on disk.
    real, away = on_disk._size, ("Show 1/Season 01/E02.mkv", "Show 2/Season 01/E02.mkv")
    monkeypatch.setattr(on_disk, "_size", lambda p: None if p.endswith(away) else real(p))
    client = client_for()
    assert client.get("/api/setup/import").json()["last"]["cut_short"] is False

    def killed(phase, done, total):
        if phase == service.ADDING_TITLES and done == 3:
            raise _Killed

    monkeypatch.setattr(service, "BATCH_TITLES", 1)
    with pytest.raises(_Killed):
        service.apply(conn, "a" * 64, service.ArrTarget(SONARR_URL, SONARR_KEY), None, killed)

    def left_out() -> int:
        return conn.execute(
            "SELECT COUNT(*) FROM engine_episodes WHERE file_id IS NULL AND NOT monitored"
        ).fetchone()[0]

    assert client.get("/api/setup/import").json()["last"]["cut_short"] is True
    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 3
    assert left_out() == 2
    assert client.post("/api/setup/finish", json={}).status_code == 200
    assert left_out() == 0


def test_after_a_restart_the_titles_an_ended_import_left_behind_are_still_counted(
    client_for, conn, monkeypatch, tmp_path
):
    (tmp_path / "films").mkdir()
    _fake_readers(monkeypatch, radarr=FakeRadarr(tmp_path / "films", 3, 0, tmdb=False))
    client = client_for()
    job = _until(_job(_start_arr(client, {"apps": [FILMS_APP]})), "done")
    summary = (job.summary["skipped_total"], job.summary["skipped_why"])
    setup_import._jobs.clear()  # a restart forgets the job

    assert summary == (3, "match")
    last = client.get("/api/setup/import").json()["last"]
    assert last["cut_short"] is False
    assert (last["moved"]["skipped_total"], last["moved"]["skipped_why"]) == (3, "match")


def test_after_a_restart_titles_that_came_without_all_their_files_are_still_counted(
    client_for, conn, monkeypatch, tmp_path
):
    (tmp_path / "tv").mkdir()
    _fake_readers(monkeypatch, FakeSonarr(tmp_path / "tv", 12))
    real = on_disk._size
    lost = "Show 1/Season 01/E02.mkv"
    monkeypatch.setattr(on_disk, "_size", lambda p: None if p.endswith(lost) else real(p))
    client = client_for()
    job = _until(_job(_start_arr(client, {"apps": [SERIES_APP]})), "done")
    setup_import._jobs.clear()

    assert job.summary["partial_total"] == 1
    assert client.get("/api/setup/import").json()["last"]["moved"]["partial_total"] == 1


def test_an_import_stopped_part_way_is_told_as_stopped_now_and_after_a_restart(
    client_for, conn, monkeypatch, tmp_path
):
    (tmp_path / "tv").mkdir()
    _fake_readers(monkeypatch, FakeSonarr(tmp_path / "tv", 4))
    monkeypatch.setattr(service, "BATCH_TITLES", 1)
    note = setup_import._Job.note

    def stopped_at_the_third(job, phase, done, total):
        if phase == service.ADDING_TITLES and done == 2:
            job.ask_to_stop()
        note(job, phase, done, total)

    monkeypatch.setattr(setup_import._Job, "note", stopped_at_the_third)
    client = client_for()
    _until(_job(_start_arr(client, {"apps": [SERIES_APP]})), "failed")
    now = client.get("/api/setup/import").json()
    setup_import._jobs.clear()
    later = client.get("/api/setup/import").json()

    assert (now["job"]["error"]["code"], now["job"]["error"]["begun"]) == ("cancelled", True)
    assert (later["last"]["stopped"], later["last"]["cut_short"]) == (True, False)
    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 2


def test_after_a_restart_what_a_reading_of_plex_left_out_is_still_counted(
    client_for, conn, plex_set_up, tmp_path, monkeypatch
):
    monkeypatch.setattr(service, "tmdb_client", lambda conn, key: object())
    left = {"skipped_total": 38, "skipped_libraries": 1}
    summary = {"series": 0, "movies": 0, "owed_total": 0, **left}
    monkeypatch.setattr(adopt_run, "run", lambda conn, plex, tmdb, progress: summary)
    adopt_run.prepare(conn, [{"plex_library": "1", "kind": "movie", "folder": str(tmp_path)}])
    client = client_for()
    _until(_job(client.post("/api/setup/import/plex", json={}).json()["id"]), "done")
    setup_import._jobs.clear()

    assert client.get("/api/setup/import").json()["last"]["read"] == left
