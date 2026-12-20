"""The shared service for asking for a title and for a fresh copy of one."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.media_actions import requests as svc
from mediaman.domain.media_actions.seasons import SeasonPicks
from mediaman.platform.http import SafeHTTPError
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media

_KEY = "a" * 64
_RADARR = "mediaman.domain.media_actions.requests.build_radarr_from_db"
_SONARR = "mediaman.domain.media_actions.requests.build_sonarr_from_db"


@pytest.fixture(autouse=True)
def _fresh_limits():
    for limiter in (svc.DOWNLOAD_ADMIN_LIMITER, svc.DOWNLOAD_IP_LIMITER, svc.REDOWNLOAD_LIMITER):
        limiter.reset()
    svc._reset_download_dedup_for_tests()


@pytest.fixture
def users(conn):
    create_user(conn, "boss", "password1234", enforce_policy=False)
    create_user(conn, "guest", "password1234", role="viewer", enforce_policy=False)


def _movie_radarr() -> MagicMock:
    radarr = MagicMock()
    radarr.get_movie_by_tmdb.return_value = None
    return radarr


def _add(conn, **kw):
    args = {
        "kind": "movie",
        "tmdb_id": 27205,
        "seasons": None,
        "user": "boss",
        "via": "claude",
        "title": "Inception",
        "secret_key": _KEY,
    }
    return svc.add_title(conn, **{**args, **kw})


def test_adding_a_movie_asks_radarr_and_records_it_for_the_person(conn, users):
    radarr = _movie_radarr()
    with patch(_RADARR, return_value=radarr):
        result = _add(conn)

    assert (result.outcome, result.ok, result.message) == ("added", True, "Asked for Inception")
    radarr.add_movie.assert_called_once_with(27205, "Inception")
    audit = conn.execute("SELECT detail, actor FROM audit_log WHERE action='downloaded'").fetchone()
    assert "Inception" in audit[0] and "via claude" in audit[0] and audit[1] == "boss"
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM user_download_requests WHERE media_type='movie' AND tmdb_id=27205"
        ).fetchone()[0]
        == 1
    )


def test_a_title_the_service_holds_is_already_there_and_nothing_is_added(conn, users):
    radarr = _movie_radarr()
    radarr.get_movie_by_tmdb.return_value = {"id": 4, "monitored": True}
    with patch(_RADARR, return_value=radarr):
        result = _add(conn)

    assert (result.outcome, result.ok, result.status) == ("already_there", False, 409)
    radarr.add_movie.assert_not_called()
    assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 0


def test_asking_for_a_held_title_makes_it_the_askers_too(conn, users):
    radarr = _movie_radarr()
    radarr.get_movie_by_tmdb.return_value = {"id": 4, "monitored": True}
    with patch(_RADARR, return_value=radarr):
        _add(conn)

    assert conn.execute("SELECT COUNT(*) FROM user_download_requests").fetchone()[0] == 1


def test_a_held_title_is_not_the_askers_when_the_caller_opts_out(conn, users):
    radarr = _movie_radarr()
    radarr.get_movie_by_tmdb.return_value = {"id": 4, "monitored": True}
    with patch(_RADARR, return_value=radarr):
        _add(conn, ask_held=False)

    assert conn.execute("SELECT COUNT(*) FROM user_download_requests").fetchone()[0] == 0


def test_a_refusal_for_a_missing_service_is_not_noted_as_asked(conn, users):
    with patch(_RADARR, return_value=None):
        _add(conn)

    assert conn.execute("SELECT COUNT(*) FROM user_download_requests").fetchone()[0] == 0


def test_a_lookup_list_naming_no_tmdb_id_falls_back_to_its_first_entry(conn, users):
    sonarr = MagicMock()
    sonarr.lookup_by_tmdb_id.return_value = [{"tvdbId": 999}, {"tvdbId": 5}]
    sonarr.get_series_by_tvdb.return_value = None
    with patch(_SONARR, return_value=sonarr):
        result = _add(conn, kind="tv", tmdb_id=136315, title="Severance")

    assert (result.outcome, result.ok) == ("added", True)
    sonarr.add_series.assert_called_once()
    assert sonarr.add_series.call_args.args[0] == 999


def test_the_same_ask_twice_at_once_is_already_requested(conn, users):
    with patch(_RADARR, return_value=_movie_radarr()):
        first = _add(conn)
        second = _add(conn)

    assert first.ok
    assert (second.outcome, second.reason, second.status) == ("already_requested", "duplicate", 429)


def test_a_person_over_twenty_asks_a_minute_is_refused(conn, users):
    with patch(_RADARR, return_value=_movie_radarr()):
        results = [_add(conn, tmdb_id=100 + n) for n in range(21)]

    assert all(r.ok for r in results[:20])
    assert (results[20].outcome, results[20].reason) == ("refused", "rate_limited")


def test_a_failed_add_is_refused_and_can_be_sent_again_at_once(conn, users):
    radarr = _movie_radarr()
    radarr.add_movie.side_effect = SafeHTTPError(500, "boom", "radarr/m")
    with patch(_RADARR, return_value=radarr):
        failed = _add(conn)
        radarr.add_movie.side_effect = None
        again = _add(conn)

    assert (failed.outcome, failed.reason, failed.status) == ("refused", "refused", 502)
    assert again.ok


def test_adding_with_no_radarr_set_up_says_so(conn, users):
    with patch(_RADARR, return_value=None):
        result = _add(conn)

    assert (result.outcome, result.reason, result.status) == ("refused", "not_configured", 503)


def test_a_show_is_added_with_only_the_seasons_picked(conn, users):
    sonarr = MagicMock()
    sonarr.lookup_by_tmdb_id.return_value = [{"tmdbId": 136315, "tvdbId": 999}]
    sonarr.get_series_by_tvdb.return_value = None
    with patch(_SONARR, return_value=sonarr):
        result = _add(
            conn,
            kind="tv",
            tmdb_id=136315,
            title="Severance",
            seasons=SeasonPicks(search_seasons=[1, 2]),
        )

    assert (result.outcome, result.ok) == ("added", True)
    sonarr.add_series_with_seasons.assert_called_once_with(999, "Severance", [1, 2])
    assert conn.execute("SELECT COUNT(*) FROM user_download_requests").fetchone()[0] == 1


def test_a_season_ask_refused_with_a_409_is_still_the_askers(conn, users):
    held = svc._no("refused", "seasons", "Every season is leaving.", 409)
    with patch.object(svc, "_submit_tv", return_value=held):
        result = _add(
            conn,
            kind="tv",
            tmdb_id=136315,
            title="Severance",
            seasons=SeasonPicks(search_seasons=[1]),
        )

    assert result.status == 409
    assert conn.execute("SELECT COUNT(*) FROM user_download_requests").fetchone()[0] == 1


def test_a_season_ask_refused_with_another_status_is_not_the_askers(conn, users):
    refused = svc._no("refused", "seasons", "Nope.", 422)
    with patch.object(svc, "_submit_tv", return_value=refused):
        _add(
            conn,
            kind="tv",
            tmdb_id=136315,
            title="Severance",
            seasons=SeasonPicks(search_seasons=[1]),
        )

    assert conn.execute("SELECT COUNT(*) FROM user_download_requests").fetchone()[0] == 0


@pytest.mark.parametrize("tmdb", [0, None, "", "abc", -3])
def test_a_lookup_entry_with_no_usable_tmdb_id_counts_as_naming_none(conn, users, tmdb):
    sonarr = MagicMock()
    sonarr.lookup_by_tmdb_id.return_value = [{"tmdbId": tmdb, "tvdbId": 5}]
    sonarr.get_series_by_tvdb.return_value = None
    with patch(_SONARR, return_value=sonarr):
        result = _add(conn, kind="tv", tmdb_id=136315, title="Severance")

    assert (result.outcome, result.ok) == ("added", True)
    assert sonarr.add_series.call_args.args[0] == 5


def test_a_show_whose_tmdb_id_sonarr_does_not_match_is_not_added(conn, users):
    sonarr = MagicMock()
    sonarr.lookup_by_tmdb_id.return_value = [{"tmdbId": 11111, "tvdbId": 999}]
    with patch(_SONARR, return_value=sonarr):
        result = _add(conn, kind="tv", tmdb_id=136315, title="Severance")

    assert (result.outcome, result.reason) == ("refused", "not_found")
    sonarr.add_series.assert_not_called()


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


def _again(conn, role: str, **ref):
    return svc.redownload(
        conn,
        svc.ItemRef(title="The Lantern Keepers", **ref),
        user="boss" if role == "admin" else "guest",
        role=role,
        via="claude",
        secret_key=_KEY,
    )


def test_a_viewer_gets_a_fresh_copy_of_an_evicted_film(conn, users):
    _evicted(conn, "evicted")
    radarr = _movie_radarr()
    radarr.get_movie_by_tmdb.return_value = {"id": 5, "monitored": False}
    with patch(_RADARR, return_value=radarr):
        result = _again(conn, "viewer", tmdb_id=42)

    assert result.ok
    radarr.remonitor_movie.assert_called_once_with(5)
    detail = conn.execute("SELECT detail FROM audit_log WHERE action='re_downloaded'").fetchone()
    assert detail is not None and "via claude" in detail[0]


def test_a_viewer_may_not_bring_back_a_film_an_admin_deleted(conn, users):
    _evicted(conn, "deleted")
    radarr = _movie_radarr()
    with patch(_RADARR, return_value=radarr):
        result = _again(conn, "viewer", tmdb_id=42)

    assert (result.ok, result.status, result.error) == (False, 403, "admins_only")
    radarr.remonitor_movie.assert_not_called()


def test_a_viewer_may_not_bring_back_a_season(conn, users):
    with patch(_SONARR, return_value=MagicMock()):
        result = _again(conn, "viewer", tvdb_id=7, season_number=2)

    assert (result.ok, result.status) == (False, 403)


def test_an_admin_brings_back_a_season_and_it_is_recorded_as_theirs(conn, users):
    sonarr = MagicMock()
    sonarr.get_series_by_tvdb.return_value = {"id": 3, "tmdbId": 555, "seasons": []}
    with patch(_SONARR, return_value=sonarr):
        result = _again(conn, "admin", tvdb_id=7, season_number=2)

    assert result.ok
    sonarr.remonitor_season.assert_called_once_with(3, 2)
    assert (
        conn.execute("SELECT COUNT(*) FROM user_download_requests WHERE tmdb_id=555").fetchone()[0]
        == 1
    )


def test_a_fresh_copy_with_no_title_is_refused_before_anything_is_asked(conn, users):
    result = svc.redownload(
        conn,
        svc.ItemRef(title="  ", tmdb_id=42),
        user="boss",
        role="admin",
        via="claude",
        secret_key=_KEY,
    )

    assert (result.ok, result.status, result.message) == (False, 400, "No title provided")
