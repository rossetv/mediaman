"""The download queue and its cancel and retry, as an admin and a viewer see them."""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from mediaman.domain.downloads import queue as dl_queue
from mediaman.domain.downloads import requested, titles
from mediaman.domain.downloads.queue import VIEWER_OUTAGE
from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineError, QueueStatus, Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.media_actions import jobs
from mediaman.domain.media_actions.jobs import JobError
from mediaman.shared.time import now_utc
from tests.helpers.factories import insert_admin_user

KEY = "k" * 64
DUNE, TENET, SHOW = TitleKey("movie", 7), TitleKey("movie", 9), TitleKey("tv", 5)


@pytest.fixture(autouse=True)
def _no_services():
    with patch.object(jobs, "known_year", return_value=2021):
        yield


@pytest.fixture
def engine(monkeypatch):
    """The engine on, searching for Dune and Tenet long enough that Abandon is offered."""
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    fake = FakeEngine(now=now_utc() - timedelta(hours=11))
    fake.know_movie(DUNE.tmdb_id, "Dune", year=2021)
    fake.know_movie(TENET.tmdb_id, "Tenet", year=2020)
    fake.add_title(DUNE)
    fake.add_title(TENET)
    monkeypatch.setattr(current, "_published", [fake])
    dl_queue._reset_previous_queue()
    yield fake
    dl_queue._reset_previous_queue()


@pytest.fixture
def people(conn):
    insert_admin_user(conn, username="root", role="admin")
    insert_admin_user(conn, username="amy", role="viewer")
    requested.record(conn, "amy", "movie", DUNE.tmdb_id, now_utc())


def _ref(conn, title="Dune"):
    items = jobs.queue(conn, KEY, user="root", role="admin")["items"]
    return next(i["job_ref"] for i in items if i["title"] == title)


def _wanted(engine, key):
    return engine.states([key])[key].status.value


def _download(engine):
    engine.offer(Release(DUNE, "g", 1, "Indexer A", "Dune.1080p", "1080p", 1000, 1))
    engine.run_searches()
    return next(q.ref for q in engine.queue() if q.status is not QueueStatus.SEARCHING)


def _audits(conn):
    return conn.execute(
        "SELECT actor FROM audit_log WHERE action = 'download_cancelled'"
    ).fetchall()


def _outage(monkeypatch, line):
    real = jobs.build_downloads_response
    monkeypatch.setattr(
        jobs, "build_downloads_response", lambda *a, **k: {**real(*a, **k), "outage": line}
    )


def test_an_admin_sees_every_download_with_a_job_ref_and_a_viewer_only_their_own(
    conn, people, engine
):
    admin = jobs.queue(conn, KEY, user="root", role="admin")
    viewer = jobs.queue(conn, KEY, user="amy", role="viewer")

    assert sorted(i["title"] for i in admin["items"]) == ["Dune", "Tenet"]
    assert all(str(i["job_ref"]).startswith("job_") for i in admin["items"])
    assert next(i for i in admin["items"] if i["title"] == "Dune")["asked_by"] == ["amy"]
    assert [i["title"] for i in viewer["items"]] == ["Dune"]
    assert viewer["items"][0]["job_ref"] is None
    assert viewer["items"][0]["year"] == 2021


def test_a_viewer_is_told_only_that_downloads_are_unavailable_and_an_admin_what_is_down(
    conn, people, engine, monkeypatch
):
    _outage(monkeypatch, "The download client is not answering")

    admin = jobs.queue(conn, KEY, user="root", role="admin")
    viewer = jobs.queue(conn, KEY, user="amy", role="viewer")

    assert admin["outage"] == "The download client is not answering"
    assert viewer["outage"] == VIEWER_OUTAGE


def test_a_viewer_cannot_cancel_preview_or_retry(conn, people):
    ref = "job_x"
    with pytest.raises(JobError) as caught:
        jobs.cancel(conn, KEY, ref, user="amy", role="viewer", via="web")
    assert caught.value.code == "not_allowed"
    with pytest.raises(JobError) as caught:
        jobs.cancel_preview(conn, KEY, ref, user="amy", role="viewer")
    assert caught.value.code == "not_allowed"
    with pytest.raises(JobError) as caught:
        jobs.retry(conn, ref, user="amy", role="viewer", via="web", secret_key=KEY)
    assert caught.value.code == "not_allowed"


def test_a_cancel_stops_wanting_the_film_and_writes_an_audit_row_naming_who(conn, people, engine):
    result = jobs.cancel(conn, KEY, _ref(conn), user="root", role="admin", via="claude")

    assert result == {"kind": "movie", "succeeded": [0], "failed": []}
    assert [q.key for q in engine.queue()] == [TENET]
    assert [r["actor"] for r in _audits(conn)] == ["root"]


def test_a_cancel_of_a_stuck_series_stops_wanting_its_stuck_seasons(conn, people, engine):
    past = [date(2025, 1, 1)]
    engine.know_show(SHOW.tmdb_id, "Salt Road", tvdb_id=50, seasons={1: past, 2: past})
    engine.add_title(SHOW)
    engine.advance(timedelta(minutes=1))

    result = jobs.cancel(conn, KEY, _ref(conn, "Salt Road"), user="root", role="admin", via="x")

    assert result["succeeded"] == [1, 2]
    assert all(not s.wanted for s in engine.states([SHOW])[SHOW].seasons)


def test_a_cancel_refuses_what_started_downloading_and_touches_nothing(conn, people, engine):
    ref = _ref(conn)
    _download(engine)

    with pytest.raises(JobError) as caught:
        jobs.cancel(conn, KEY, ref, user="root", role="admin", via="x")

    assert caught.value.code in ("gone", "not_cancellable")
    assert DUNE in {q.key for q in engine.queue()}


def test_a_cancel_of_a_job_that_is_gone_is_refused(conn, people, engine):
    ref = _ref(conn)
    engine.set_wanted(DUNE, False)

    with pytest.raises(JobError) as caught:
        jobs.cancel(conn, KEY, ref, user="root", role="admin", via="x")

    assert caught.value.code == "gone"


def test_a_cancel_the_engine_failed_raises_and_writes_no_audit_row(
    conn, people, engine, monkeypatch
):
    ref = _ref(conn)

    def fail(*_a, **_k):
        raise EngineError("no")

    monkeypatch.setattr(engine, "set_wanted", fail)
    with pytest.raises(JobError) as caught:
        jobs.cancel(conn, KEY, ref, user="root", role="admin", via="x")

    assert caught.value.code == "failed"
    assert _audits(conn) == []


def test_the_preview_digest_changes_when_the_state_it_was_read_in_changes(conn, people, engine):
    ref = _ref(conn)
    seen = jobs.cancel_preview(conn, KEY, ref, user="root", role="admin")["digest"]
    again = jobs.cancel_preview(conn, KEY, ref, user="root", role="admin")["digest"]
    assert seen == again
    with patch.object(jobs, "_stuck_seasons", return_value=[1]):
        item = jobs._lookup(conn, KEY, ref)
        assert jobs._digest(item, [1]) != jobs._digest(item, [])


def test_a_cancel_with_the_digest_of_a_changed_state_is_refused_and_touches_nothing(
    conn, people, engine
):
    ref = _ref(conn)

    with pytest.raises(JobError) as caught:
        jobs.cancel(conn, KEY, ref, user="root", role="admin", via="x", digest="stale")

    assert caught.value.code == "changed"
    assert DUNE in {q.key for q in engine.queue()}


def test_a_cancel_with_the_digest_it_was_previewed_in_goes_through(conn, people, engine):
    ref = _ref(conn)
    digest = jobs.cancel_preview(conn, KEY, ref, user="root", role="admin")["digest"]

    jobs.cancel(conn, KEY, ref, user="root", role="admin", via="x", digest=digest)

    assert DUNE not in {q.key for q in engine.queue()}


def test_a_web_cancel_writes_no_audit_row(conn, people, engine):
    jobs.cancel(conn, KEY, _ref(conn), user="root", role="admin", via="web")

    assert _audits(conn) == []


def test_a_cancel_whose_audit_row_cannot_be_written_still_succeeds(conn, people, engine):
    ref = _ref(conn)
    with patch.object(jobs, "record_cancel", side_effect=OSError("disk")):
        done = jobs.cancel(conn, KEY, ref, user="root", role="admin", via="x")

    assert done["kind"] == "movie"


def test_a_cancel_runs_its_before_step_only_once_every_check_has_passed(conn, people, engine):
    spent: list[int] = []
    ref = _ref(conn)

    with pytest.raises(JobError):
        jobs.cancel(
            conn,
            KEY,
            ref,
            user="root",
            role="admin",
            via="x",
            digest="stale",
            before=lambda: spent.append(1),
        )
    assert spent == []

    jobs.cancel(conn, KEY, ref, user="root", role="admin", via="x", before=lambda: spent.append(1))
    assert spent == [1]


def test_a_cancel_drops_the_held_queue_so_the_next_page_read_builds_it_again(conn, people, engine):
    ref = _ref(conn)
    before = titles.built_generation()

    jobs.cancel(conn, KEY, ref, user="root", role="admin", via="x")

    assert titles.built_generation() > before


def test_a_retry_fetches_another_copy_of_a_held_download_and_resumes_a_paused_one(
    conn, people, engine
):
    ref = _download(engine)
    job = _ref(conn)
    engine.pause(ref)
    before = titles.built_generation()

    done = jobs.retry(conn, job, user="root", role="admin", via="x", secret_key=KEY)

    assert done == {"action": "resumed"} and titles.built_generation() > before
    engine.hold(ref, "broken")
    job = _ref(conn)
    assert jobs.retry(conn, job, user="root", role="admin", via="x", secret_key=KEY) == {
        "action": "retried"
    }


def test_a_retry_of_a_download_that_needs_nobody_is_refused(conn, people, engine):
    _download(engine)

    with pytest.raises(JobError) as caught:
        jobs.retry(conn, _ref(conn), user="root", role="admin", via="x", secret_key=KEY)

    assert caught.value.code == "not_retryable"


def test_coming_up_shows_a_viewer_only_what_they_asked_for(conn, people):
    mine = SimpleNamespace(
        kind="movie", tmdb_id=7, title="Dune", date="2027-01-01", season=None, episode=None
    )
    theirs = SimpleNamespace(
        kind="movie", tmdb_id=9, title="Tenet", date="2027-01-02", season=None, episode=None
    )
    with (
        patch.object(jobs.upcoming, "soon", return_value=[mine, theirs]),
        patch.object(jobs, "waiting_titles", return_value=set()),
    ):
        today = date(2026, 12, 20)
        viewer = jobs.coming_up(conn, KEY, user="amy", role="viewer", today=today)
        admin = jobs.coming_up(conn, KEY, user="root", role="admin", today=today)
    assert [r["title"] for r in viewer] == ["Dune"] and "asked_by" not in viewer[0]
    assert [r["title"] for r in admin] == ["Dune", "Tenet"]
    assert admin[0]["asked_by"] == ["amy"]


@pytest.mark.parametrize("ref", ["job_MQ", "job_bnVsbA", "job_!!!", "job_", "", "job_WzEsMl0"])
def test_a_malformed_job_ref_is_refused_as_invalid_not_crashed(conn, people, ref):
    with pytest.raises(JobError) as caught:
        jobs.cancel_preview(conn, KEY, ref, user="root", role="admin")
    assert caught.value.code == "invalid"
