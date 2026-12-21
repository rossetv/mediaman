"""Tests for what POST /api/media/{id}/delete asks before it deletes: a yes for a title playing
now, the password again after a few deletes, and a whole show taken in one request."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.eviction.playing import PlayingNow
from mediaman.domain.media_actions import deletion as delete_route
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.library_api import _DELETE_LIMITER
from tests.helpers.factories import insert_scheduled_action
from tests.unit.web.test_library_mutations import (
    RADARR,
    SONARR,
    _app,
    _insert_movie,
    _insert_tv_season,
    _radarr,
    _row_exists,
)


def _playing(*media_ids: str, shows: tuple[str, ...] = ()) -> PlayingNow:
    return PlayingNow(frozenset(media_ids), frozenset(shows), True)


@pytest.fixture(autouse=True)
def _nothing_plays():
    with patch.object(delete_route, "playing_now", return_value=_playing()):
        yield


def _films(conn, count: int) -> MagicMock:
    """*count* films, each with its own Radarr entry, and a Radarr client that has them all."""
    entries = {}
    for number in range(1, count + 1):
        folder = f"/media/movies/Film {number} (2020)"
        tracked = {"path": f"{folder}/Film {number} (2020).mkv", "size": 1000 + number}
        _insert_movie(
            conn,
            media_id=f"m{number}",
            radarr_id=number,
            tmdb_id=500 + number,
            tracked_files=[tracked],
        )
        entries[number] = {
            "id": number,
            "tmdbId": 500 + number,
            "path": f"/movies/Film {number} (2020)",
            "hasFile": True,
            "movieFile": {"relativePath": f"Film {number} (2020).mkv", "size": 1000 + number},
        }
    radarr = MagicMock()
    radarr.get_movie_by_id.side_effect = lambda radarr_id: entries[radarr_id]
    return radarr


def _show(conn, seasons: int, *, show_rating_key: str = "show-rk") -> MagicMock:
    """A show of *seasons* seasons in the library, and a Sonarr client that has every one."""
    listed = []
    for season in range(1, seasons + 1):
        folder = f"/media/tv/The Show/Season {season:02d}"
        name = f"The Show - S{season:02d}E01.mkv"
        _insert_tv_season(
            conn,
            media_id=f"s{season}",
            season=season,
            show_rating_key=show_rating_key,
            tracked_files=[{"path": f"{folder}/{name}", "size": 100 + season}],
        )
        listed.append(
            {
                "id": season,
                "seasonNumber": season,
                "relativePath": f"Season {season:02d}/{name}",
                "size": 100 + season,
            }
        )
    series = {
        "id": 202,
        "tvdbId": 81189,
        "path": "/tv/The Show",
        "seasons": [{"seasonNumber": n} for n in range(1, seasons + 1)],
    }

    def delete_files(ids):
        listed[:] = [f for f in listed if f["id"] not in ids]

    sonarr = MagicMock()
    sonarr.get_series_by_id.return_value = series
    sonarr.get_episode_files.side_effect = lambda _series_id: list(listed)
    sonarr.delete_episode_files.side_effect = delete_files
    return sonarr


class TestPlayingNow:
    def test_a_title_playing_now_is_not_deleted_without_a_yes(
        self, app_factory, authed_client, conn
    ):
        _insert_movie(conn)
        client = authed_client(_app(app_factory, conn), conn)
        radarr = _radarr()

        with (
            patch(RADARR, return_value=radarr),
            patch.object(delete_route, "playing_now", return_value=_playing("m1")),
        ):
            resp = client.post("/api/media/m1/delete")

        assert resp.status_code == 409
        assert resp.json()["error"] == "playing"
        assert resp.json()["playing"] is True
        assert "plex_unreadable" not in resp.json()
        radarr.delete_movie.assert_not_called()
        assert _row_exists(conn, "m1")

    def test_a_season_of_a_show_playing_now_waits_for_a_yes_too(
        self, app_factory, authed_client, conn
    ):
        sonarr = _show(conn, 1)
        client = authed_client(_app(app_factory, conn), conn)

        with (
            patch(SONARR, return_value=sonarr),
            patch.object(delete_route, "playing_now", return_value=_playing(shows=("show-rk",))),
        ):
            resp = client.post("/api/media/s1/delete")

        assert resp.json()["error"] == "playing"
        sonarr.delete_episode_files.assert_not_called()

    def test_a_title_is_not_deleted_without_a_yes_while_plex_cannot_say_what_plays(
        self, app_factory, authed_client, conn
    ):
        _insert_movie(conn)
        client = authed_client(_app(app_factory, conn), conn)
        radarr = _radarr()
        unread = PlayingNow(frozenset(), frozenset(), False)

        with (
            patch(RADARR, return_value=radarr),
            patch.object(delete_route, "playing_now", return_value=unread),
        ):
            first = client.post("/api/media/m1/delete")
            radarr.delete_movie.assert_not_called()
            again = client.post("/api/media/m1/delete", json={"even_if_playing": True})

        assert first.status_code == 409
        assert first.json()["error"] == "playing"
        assert "couldn’t check" in first.json()["message"]
        assert first.json()["plex_unreadable"] is True
        assert again.status_code == 200
        assert not _row_exists(conn, "m1")

    def test_a_yes_deletes_a_title_playing_now(self, app_factory, authed_client, conn):
        _insert_movie(conn)
        client = authed_client(_app(app_factory, conn), conn)
        radarr = _radarr()

        with (
            patch(RADARR, return_value=radarr),
            patch.object(delete_route, "playing_now", return_value=_playing("m1")),
        ):
            resp = client.post("/api/media/m1/delete", json={"even_if_playing": True})

        assert resp.status_code == 200
        radarr.delete_movie.assert_called_once_with(101)
        assert not _row_exists(conn, "m1")


class TestWholeShow:
    @pytest.fixture(autouse=True)
    def _reset_limiter(self):
        _DELETE_LIMITER.reset()

    def test_a_long_show_goes_in_one_request_that_counts_once_against_the_limit(
        self, app_factory, authed_client, conn
    ):
        sonarr = _show(conn, 25)
        client = authed_client(_app(app_factory, conn), conn)
        for _ in range(19):
            assert _DELETE_LIMITER.check("admin")

        with patch(SONARR, return_value=sonarr):
            resp = client.post(
                "/api/media/s1/delete", json={"seasons": [f"s{n}" for n in range(2, 26)]}
            )

        assert resp.status_code == 200
        assert sorted(resp.json()["ids"]) == sorted(f"s{n}" for n in range(1, 26))
        assert not any(_row_exists(conn, f"s{n}") for n in range(1, 26))

    def test_a_season_of_another_show_stops_the_whole_request_before_anything_goes(
        self, app_factory, authed_client, conn
    ):
        sonarr = _show(conn, 2)
        _insert_tv_season(conn, media_id="other", season=1, show_rating_key="another-show")
        client = authed_client(_app(app_factory, conn), conn)

        with patch(SONARR, return_value=sonarr):
            resp = client.post("/api/media/s1/delete", json={"seasons": ["s2", "other"]})

        assert resp.status_code == 409
        sonarr.delete_episode_files.assert_not_called()
        assert all(_row_exists(conn, media_id) for media_id in ("s1", "s2", "other"))

    def test_a_film_cannot_take_seasons_with_it(self, app_factory, authed_client, conn):
        _insert_movie(conn)
        sonarr = _show(conn, 1)
        client = authed_client(_app(app_factory, conn), conn)
        radarr = _radarr()

        with patch(RADARR, return_value=radarr), patch(SONARR, return_value=sonarr):
            resp = client.post("/api/media/m1/delete", json={"seasons": ["s1"]})

        assert resp.status_code == 409
        radarr.delete_movie.assert_not_called()
        assert _row_exists(conn, "m1") and _row_exists(conn, "s1")

    def test_a_failure_part_way_says_which_seasons_went(self, app_factory, authed_client, conn):
        sonarr = _show(conn, 3)
        conn.execute("UPDATE media_items SET tvdb_id = NULL WHERE id = 's3'")
        conn.commit()
        client = authed_client(_app(app_factory, conn), conn)

        with patch(SONARR, return_value=sonarr):
            resp = client.post("/api/media/s1/delete", json={"seasons": ["s2", "s3"]})

        assert resp.status_code == 409
        assert sorted(resp.json()["deleted"]) == ["s1", "s2"]
        assert _row_exists(conn, "s3")


class TestPasswordAgain:
    def test_the_fourth_delete_of_a_session_asks_for_the_password_again(
        self, app_factory, authed_client, conn
    ):
        radarr = _films(conn, 4)
        client = authed_client(_app(app_factory, conn), conn)

        with patch(RADARR, return_value=radarr):
            answers = [client.post(f"/api/media/m{n}/delete") for n in range(1, 5)]

        assert [a.status_code for a in answers[:3]] == [200, 200, 200]
        assert answers[3].status_code == 403
        assert answers[3].json()["reauth_required"] is True
        assert [call.args[0] for call in radarr.delete_movie.call_args_list] == [1, 2, 3]
        assert _row_exists(conn, "m4")

    def test_a_password_entered_lately_lets_the_session_delete_on(
        self, app_factory, authed_client, conn
    ):
        radarr = _films(conn, 5)
        client = authed_client(_app(app_factory, conn), conn, with_reauth=True)

        with patch(RADARR, return_value=radarr):
            answers = [client.post(f"/api/media/m{n}/delete") for n in range(1, 6)]

        assert [a.status_code for a in answers] == [200] * 5

    def test_another_session_of_the_same_admin_has_its_own_count(
        self, app_factory, authed_client, conn
    ):
        radarr = _films(conn, 4)
        app = _app(app_factory, conn)
        first = authed_client(app, conn)

        with patch(RADARR, return_value=radarr):
            for n in range(1, 4):
                assert first.post(f"/api/media/m{n}/delete").status_code == 200
            assert first.post("/api/media/m4/delete").status_code == 403
            second = TestClient(app)
            second.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "admin"))
            assert second.post("/api/media/m4/delete").status_code == 200

    @pytest.mark.parametrize("asks", ["unknown", "kept", "refused", "throttled", "playing"])
    def test_a_request_that_deletes_nothing_does_not_count_towards_the_password(
        self, app_factory, authed_client, conn, asks
    ):
        radarr = _films(conn, 4)
        insert_scheduled_action(
            conn, media_item_id="m4", action="protected_forever", token="tok-m4"
        )
        conn.execute("UPDATE media_items SET tmdb_id = NULL WHERE id = 'm3'")
        conn.commit()
        client = authed_client(_app(app_factory, conn), conn)
        target = {"unknown": "nope", "kept": "m4", "refused": "m3"}.get(asks, "m1")

        with (
            patch(RADARR, return_value=radarr),
            patch.object(delete_route, "playing_now", return_value=_playing("m1")),
        ):
            for _ in range(3):
                if asks == "throttled":
                    while _DELETE_LIMITER.check("admin"):
                        pass
                refused = client.post(f"/api/media/{target}/delete")
                assert refused.status_code != 200
                _DELETE_LIMITER.reset()
            answers = [
                client.post(f"/api/media/m{n}/delete", json={"even_if_playing": True})
                for n in (1, 2)
            ]

        assert [a.status_code for a in answers] == [200, 200]

    def test_a_delete_sent_to_radarr_counts_even_when_an_unexpected_error_follows(
        self, app_factory, authed_client, conn
    ):
        radarr = _films(conn, 4)
        radarr.delete_movie.side_effect = RuntimeError("connection reset mid-answer")
        client = authed_client(_app(app_factory, conn), conn)

        with patch(RADARR, return_value=radarr):
            for n in (1, 2, 3):
                with pytest.raises(RuntimeError):
                    client.post(f"/api/media/m{n}/delete")
            fourth = client.post("/api/media/m4/delete")

        assert fourth.status_code == 403
        assert fourth.json()["reauth_required"] is True
        assert radarr.delete_movie.call_count == 3

    def test_a_title_playing_now_costs_one_delete_for_its_two_requests(
        self, app_factory, authed_client, conn
    ):
        radarr = _films(conn, 4)
        client = authed_client(_app(app_factory, conn), conn)
        plays = _playing("m1", "m2", "m3", "m4")

        with (
            patch(RADARR, return_value=radarr),
            patch.object(delete_route, "playing_now", return_value=plays),
        ):
            for n in (1, 2, 3):
                assert client.post(f"/api/media/m{n}/delete").json()["error"] == "playing"
                again = client.post(f"/api/media/m{n}/delete", json={"even_if_playing": True})
                assert again.status_code == 200
            fourth = client.post("/api/media/m4/delete")

        assert fourth.json()["reauth_required"] is True
