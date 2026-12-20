"""The download queue and its cancel and retry, as an admin and a viewer see them."""

from __future__ import annotations

import sqlite3
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from mediaman.domain.downloads import requested
from mediaman.domain.downloads.abandon import AbandonResult
from mediaman.domain.downloads.queue import VIEWER_OUTAGE
from mediaman.domain.media_actions import jobs
from mediaman.domain.media_actions.jobs import JobError
from mediaman.shared.time import now_utc
from tests.helpers.factories import insert_admin_user

KEY = "k" * 64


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


def _other():
    return _movie(id="radarr:Tenet#9", title="Tenet", tmdb_id=9, arr_id=43)


def _payload(*items, outage=""):
    return {
        "hero": None,
        "queue": list(items),
        "upcoming": [],
        "recent": [],
        "outage": outage,
        "subtitle": "",
        "rate": None,
    }


@pytest.fixture(autouse=True)
def _no_services():
    with (
        patch.object(jobs.catalog, "held_arr_view", return_value=None),
        patch.object(jobs, "known_year", return_value=2021),
        patch.object(jobs, "drop_arr_cache"),
    ):
        yield


@pytest.fixture
def people(conn):
    insert_admin_user(conn, username="root", role="admin")
    insert_admin_user(conn, username="amy", role="viewer")
    requested.record(conn, "amy", "movie", 7, now_utc())


def _built(*items):
    return patch.object(
        jobs, "build_downloads_response", side_effect=lambda *a, **k: _payload(*items)
    )


def test_an_admin_sees_every_download_with_a_job_ref_and_a_viewer_only_their_own(conn, people):
    with _built(_movie(), _other()):
        admin = jobs.queue(conn, KEY, user="root", role="admin")
        viewer = jobs.queue(conn, KEY, user="amy", role="viewer")

    assert [i["title"] for i in admin["items"]] == ["Dune", "Tenet"]
    assert all(str(i["job_ref"]).startswith("job_") for i in admin["items"])
    assert admin["items"][0]["asked_by"] == ["amy"]
    assert [i["title"] for i in viewer["items"]] == ["Dune"]
    assert viewer["items"][0]["job_ref"] is None
    assert viewer["items"][0]["year"] == 2021


def test_a_viewer_is_told_only_that_downloads_are_unavailable_and_an_admin_what_is_down(
    conn, people
):
    with patch.object(
        jobs,
        "build_downloads_response",
        side_effect=lambda *a, **k: _payload(_movie(), outage="Radarr is not answering"),
    ):
        admin = jobs.queue(conn, KEY, user="root", role="admin")
        viewer = jobs.queue(conn, KEY, user="amy", role="viewer")

    assert admin["outage"] == "Radarr is not answering"
    assert viewer["outage"] == VIEWER_OUTAGE and "Radarr" not in str(viewer)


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


def _ref(conn, item=None):
    with _built(item or _movie()):
        return jobs.queue(conn, KEY, user="root", role="admin")["items"][0]["job_ref"]


def test_a_cancel_unmonitors_the_film_and_writes_an_audit_row_naming_who(conn, people):
    ref = _ref(conn)
    with (
        _built(_movie()),
        patch.object(
            jobs,
            "abandon_movie",
            return_value=AbandonResult(kind="movie", succeeded=[0], dl_id="radarr:Dune#7"),
        ) as abandon,
    ):
        done = jobs.cancel(conn, KEY, ref, user="root", role="admin", via="claude")

    assert abandon.call_args.kwargs["arr_id"] == 42
    assert done["succeeded"] == [0]
    row = conn.execute("SELECT actor, action, detail FROM audit_log").fetchone()
    assert (row["actor"], row["action"]) == ("root", "download_cancelled")
    assert "Dune" in row["detail"] and "claude" in row["detail"]


def test_a_cancel_of_a_stuck_series_unmonitors_its_stuck_seasons(conn, people):
    show = _movie(
        id="sonarr:Show",
        title="Show",
        media_type="tv",
        kind="series",
        arr_id=5,
        stuck_seasons=[{"number": 1}, {"number": 3}],
    )
    ref = _ref(conn, show)
    with (
        _built(show),
        patch.object(
            jobs, "abandon_seasons", return_value=AbandonResult(kind="series", succeeded=[1, 3])
        ) as abandon,
    ):
        jobs.cancel(conn, KEY, ref, user="root", role="admin", via="web")
    assert abandon.call_args.kwargs["season_numbers"] == [1, 3]


def test_a_cancel_refuses_what_started_downloading_and_touches_nothing(conn, people):
    ref = _ref(conn)
    moved = _movie(abandon_visible=False, state="downloading")
    with (
        _built(moved),
        patch.object(jobs, "abandon_movie") as abandon,
        pytest.raises(JobError) as caught,
    ):
        jobs.cancel(conn, KEY, ref, user="root", role="admin", via="web")
    assert caught.value.code == "not_cancellable"
    abandon.assert_not_called()
    assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 0


def test_a_cancel_of_a_job_that_is_gone_is_refused(conn, people):
    ref = _ref(conn)
    with _built(_other()), pytest.raises(JobError) as caught:
        jobs.cancel(conn, KEY, ref, user="root", role="admin", via="web")
    assert caught.value.code == "gone"


def test_a_failed_cancel_raises_and_writes_no_audit_row(conn, people):
    ref = _ref(conn)
    with (
        _built(_movie()),
        patch.object(jobs, "abandon_movie", return_value=AbandonResult(kind="movie", failed=[0])),
        pytest.raises(JobError) as caught,
    ):
        jobs.cancel(conn, KEY, ref, user="root", role="admin", via="web")
    assert caught.value.code == "failed"
    assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 0


def test_the_preview_digest_changes_when_the_state_it_was_read_in_changes(conn, people):
    ref = _ref(conn)
    with _built(_movie()):
        first = jobs.cancel_preview(conn, KEY, ref, user="root", role="admin")
        same = jobs.cancel_preview(conn, KEY, ref, user="root", role="admin")
    with _built(_movie(state="upcoming")):
        changed = jobs.cancel_preview(conn, KEY, ref, user="root", role="admin")
    assert first["digest"] == same["digest"] != changed["digest"]
    assert first["title"] == "Dune"


def test_a_retry_tries_a_stopped_download_again_and_resumes_a_paused_one(conn, people):
    stuck = _movie(state="needs_attention", retry_key="radarr:7")
    ref = _ref(conn, stuck)
    with _built(stuck), patch.object(jobs, "try_again", return_value=True) as again:
        assert jobs.retry(conn, ref, user="root", role="admin", via="web", secret_key=KEY) == {
            "action": "retried"
        }
    again.assert_called_once_with(conn, "radarr:7")

    paused = _movie(state="paused", paused_ids=[5, 6])
    client = SimpleNamespace(resume_groups=lambda ids: resumed.extend(ids))
    resumed: list[int] = []
    with _built(paused), patch.object(jobs, "build_nzbget_from_db", return_value=client):
        done = jobs.retry(conn, ref, user="root", role="admin", via="web", secret_key=KEY)
    assert done == {"action": "resumed"} and resumed == [5, 6]


def test_resuming_without_nzbget_set_up_is_unavailable_not_invalid(conn, people):
    paused = _movie(state="paused", paused_ids=[5])
    ref = _ref(conn, paused)
    with (
        _built(paused),
        patch.object(jobs, "build_nzbget_from_db", return_value=None),
        pytest.raises(JobError) as caught,
    ):
        jobs.retry(conn, ref, user="root", role="admin", via="web", secret_key=KEY)
    assert caught.value.code == "unavailable"


def test_a_retry_that_mediaman_had_not_stopped_on_is_refused(conn, people):
    stuck = _movie(state="needs_attention", retry_key="radarr:7")
    ref = _ref(conn, stuck)
    with (
        _built(stuck),
        patch.object(jobs, "try_again", return_value=False),
        pytest.raises(JobError) as caught,
    ):
        jobs.retry(conn, ref, user="root", role="admin", via="web", secret_key=KEY)
    assert caught.value.code == "not_retryable"


def test_a_cancel_runs_its_before_step_only_once_every_check_has_passed(conn, people):
    ref = _ref(conn)
    spent = []
    done = AbandonResult(kind="movie", succeeded=[0], dl_id="radarr:Dune#7")

    with (
        _built(_movie()),
        patch.object(jobs, "abandon_movie", return_value=done) as abandon,
    ):
        digest = jobs.cancel_preview(conn, KEY, ref, user="root", role="admin")["digest"]
        refusals = [
            _built(_movie(state="stuck")),  # no longer in the state the preview saw
            _built(_other()),  # no longer in the queue
            _built(_movie(abandon_visible=False, state="downloading")),  # started downloading
        ]
        for build in refusals:
            with build, pytest.raises(JobError):
                jobs.cancel(
                    conn,
                    KEY,
                    ref,
                    user="root",
                    role="admin",
                    via="claude",
                    digest=str(digest),
                    before=lambda: spent.append(1),
                )
        assert spent == [] and abandon.call_count == 0

        jobs.cancel(
            conn,
            KEY,
            ref,
            user="root",
            role="admin",
            via="claude",
            digest=str(digest),
            before=lambda: spent.append(abandon.call_count),
        )
    assert spent == [0] and abandon.call_count == 1


def test_a_stuck_series_with_no_season_left_refuses_before_the_before_step(conn, people):
    show = _movie(id="sonarr:Show", title="Show", kind="series", arr_id=5, stuck_seasons=[])
    ref = _ref(conn, show)
    spent = []
    with _built(show), pytest.raises(JobError) as caught:
        jobs.cancel(
            conn, KEY, ref, user="root", role="admin", via="claude", before=lambda: spent.append(1)
        )
    assert caught.value.code == "invalid" and spent == []


def test_a_cancel_drops_the_held_queue_so_the_next_page_read_builds_it_again(conn, people):
    ref = _ref(conn)
    before = jobs.built_generation()
    with (
        _built(_movie()),
        patch.object(
            jobs,
            "abandon_movie",
            return_value=AbandonResult(kind="movie", succeeded=[0], dl_id="radarr:Dune#7"),
        ),
    ):
        jobs.cancel(conn, KEY, ref, user="root", role="admin", via="claude")

    assert jobs.built_generation() == before + 1


def test_a_cancel_the_service_failed_still_drops_the_held_queue(conn, people):
    ref = _ref(conn)
    before = jobs.built_generation()
    failed = AbandonResult(kind="movie", failed=[0], dl_id="radarr:Dune#7")
    with (
        _built(_movie()),
        patch.object(jobs, "abandon_movie", return_value=failed),
        pytest.raises(JobError),
    ):
        jobs.cancel(conn, KEY, ref, user="root", role="admin", via="claude")

    assert jobs.built_generation() == before + 1


def test_a_retry_marks_the_item_pending_and_drops_the_held_queue(conn, people, monkeypatch):
    monkeypatch.setattr(jobs, "_RETRY_PENDING", {})
    stuck = _movie(state="needs_attention", retry_key="radarr:7")
    ref = _ref(conn, stuck)
    before = jobs.built_generation()
    with _built(stuck), patch.object(jobs, "try_again", return_value=True):
        jobs.retry(conn, ref, user="root", role="admin", via="claude", secret_key=KEY)

    assert jobs.built_generation() == before + 1
    items = [dict(stuck)]
    jobs.mark_retry_pending(items, complete=False)
    assert items[0]["retry_pending"] is True


def test_resuming_a_paused_download_drops_the_held_queue_whether_or_not_it_took(conn, people):
    paused = _movie(state="paused", paused_ids=[5])
    ref = _ref(conn, paused)
    before = jobs.built_generation()
    client = SimpleNamespace(resume_groups=lambda ids: None)
    with _built(paused), patch.object(jobs, "build_nzbget_from_db", return_value=client):
        jobs.retry(conn, ref, user="root", role="admin", via="claude", secret_key=KEY)
    assert jobs.built_generation() == before + 1
    with (
        _built(paused),
        patch.object(jobs, "build_nzbget_from_db", return_value=None),
        pytest.raises(JobError),
    ):
        jobs.retry(conn, ref, user="root", role="admin", via="claude", secret_key=KEY)
    assert jobs.built_generation() == before + 2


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
    with _built(_movie()), pytest.raises(JobError) as caught:
        jobs.cancel_preview(conn, KEY, ref, user="root", role="admin")
    assert caught.value.code == "invalid"


def test_a_cancel_with_the_digest_of_a_changed_state_is_refused_and_touches_nothing(conn, people):
    ref = _ref(conn)
    with _built(_movie()):
        digest = jobs.cancel_preview(conn, KEY, ref, user="root", role="admin")["digest"]
    with (
        _built(_movie(state="stuck")),
        patch.object(jobs, "abandon_movie") as abandon,
        pytest.raises(JobError) as caught,
    ):
        jobs.cancel(conn, KEY, ref, user="root", role="admin", via="claude", digest=digest)
    assert caught.value.code == "changed"
    abandon.assert_not_called()


def test_a_cancel_with_the_digest_it_was_previewed_in_goes_through(conn, people):
    ref = _ref(conn)
    with _built(_movie()):
        digest = jobs.cancel_preview(conn, KEY, ref, user="root", role="admin")["digest"]
    with (
        _built(_movie()),
        patch.object(
            jobs, "abandon_movie", return_value=AbandonResult(kind="movie", succeeded=[0])
        ),
    ):
        done = jobs.cancel(conn, KEY, ref, user="root", role="admin", via="claude", digest=digest)
    assert done["succeeded"] == [0]


def test_a_web_cancel_writes_no_audit_row(conn, people):
    ref = _ref(conn)
    with (
        _built(_movie()),
        patch.object(
            jobs, "abandon_movie", return_value=AbandonResult(kind="movie", succeeded=[0])
        ),
    ):
        jobs.cancel(conn, KEY, ref, user="root", role="admin", via="web")
    assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 0


def test_a_cancel_whose_audit_row_cannot_be_written_still_succeeds(conn, people):
    ref = _ref(conn)
    with (
        _built(_movie()),
        patch.object(
            jobs, "abandon_movie", return_value=AbandonResult(kind="movie", succeeded=[0])
        ),
        patch.object(jobs, "log_audit", side_effect=sqlite3.OperationalError("locked")),
    ):
        done = jobs.cancel(conn, KEY, ref, user="root", role="admin", via="claude")
    assert done["succeeded"] == [0]
