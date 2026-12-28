"""Tests for what POST /api/media/{id}/delete asks before it deletes: a yes for a title playing
now, the password again after a few deletes, and a whole show taken in one request."""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth._token_hashing import hash_token
from mediaman.domain.auth.reauth import grant_recent_reauth
from mediaman.domain.auth.session_store import create_session
from mediaman.domain.eviction.playing import PlayingNow
from mediaman.domain.media_actions import deletion as delete_route
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.history_text import event_title
from mediaman.web.repository.delete_intents import reconcile_pending_delete_intents
from mediaman.web.repository.kept import KeepsAsRead, fetch_keep, fetch_show_kept_status
from mediaman.web.routes.library_api.delete import _DELETE_LIMITER
from tests.helpers.factories import insert_kept_show, insert_scheduled_action
from tests.unit.web.test_library_mutations import (
    _app,
    _audit_actions,
    _insert_movie,
    _insert_tv_season,
    _paths,
    _row_exists,
    library,  # noqa: F401
)


def _playing(*media_ids: str, shows: tuple[str, ...] = ()) -> PlayingNow:
    return PlayingNow(frozenset(media_ids), frozenset(shows), True)


@pytest.fixture(autouse=True)
def _nothing_plays(library):  # noqa: F811
    with patch.object(delete_route, "playing_now", return_value=_playing()):
        yield


def _films(conn, count: int) -> None:
    for number in range(1, count + 1):
        _insert_movie(conn, media_id=f"m{number}", tmdb_id=500 + number)


def _show(conn, seasons: int) -> None:
    for season in range(1, seasons + 1):
        _insert_tv_season(conn, media_id=f"s{season}", season=season)


class TestPlayingNow:
    def test_a_title_playing_now_is_not_deleted_without_a_yes(
        self, app_factory, authed_client, conn
    ):
        _insert_movie(conn)
        client = authed_client(_app(app_factory, conn), conn)

        with (
            patch.object(delete_route, "playing_now", return_value=_playing("m1")),
        ):
            resp = client.post("/api/media/m1/delete")

        assert resp.status_code == 409
        assert resp.json()["error"] == "playing"
        assert resp.json()["playing"] is True
        assert "plex_unreadable" not in resp.json()
        assert _row_exists(conn, "m1")

    def test_a_season_of_a_show_playing_now_waits_for_a_yes_too(
        self, app_factory, authed_client, conn
    ):
        _show(conn, 1)
        client = authed_client(_app(app_factory, conn), conn)

        with (
            patch.object(delete_route, "playing_now", return_value=_playing(shows=("show-rk",))),
        ):
            resp = client.post("/api/media/s1/delete")

        assert resp.json()["error"] == "playing"

    def test_a_title_is_not_deleted_without_a_yes_while_plex_cannot_say_what_plays(
        self, app_factory, authed_client, conn
    ):
        _insert_movie(conn)
        client = authed_client(_app(app_factory, conn), conn)
        unread = PlayingNow(frozenset(), frozenset(), False)

        with (
            patch.object(delete_route, "playing_now", return_value=unread),
        ):
            first = client.post("/api/media/m1/delete")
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

        with (
            patch.object(delete_route, "playing_now", return_value=_playing("m1")),
        ):
            resp = client.post("/api/media/m1/delete", json={"even_if_playing": True})

        assert resp.status_code == 200
        assert not _row_exists(conn, "m1")


class TestWholeShow:
    @pytest.fixture(autouse=True)
    def _reset_limiter(self):
        _DELETE_LIMITER.reset()

    def test_a_long_show_goes_in_one_request_that_counts_once_against_the_limit(
        self, app_factory, authed_client, conn
    ):
        _show(conn, 25)
        client = authed_client(_app(app_factory, conn), conn)
        for _ in range(19):
            assert _DELETE_LIMITER.check("admin")

        resp = client.post(
            "/api/media/s1/delete", json={"seasons": [f"s{n}" for n in range(2, 26)]}
        )

        assert resp.status_code == 200
        assert sorted(resp.json()["ids"]) == sorted(f"s{n}" for n in range(1, 26))
        assert not any(_row_exists(conn, f"s{n}") for n in range(1, 26))

    @pytest.mark.parametrize("whole", [True, False])
    def test_the_request_says_whether_the_whole_show_is_meant(
        self, app_factory, authed_client, conn, whole
    ):
        _show(conn, 1)
        client = authed_client(_app(app_factory, conn), conn)

        with patch.object(delete_route, "_stop_following", return_value=([], [])) as stops:
            resp = client.post("/api/media/s1/delete", json={"whole_show": True} if whole else None)

        assert resp.status_code == 200
        assert stops.call_args.args[-1] is whole

    def test_a_season_of_another_show_stops_the_whole_request_before_anything_goes(
        self, app_factory, authed_client, conn
    ):
        _show(conn, 2)
        _insert_tv_season(conn, media_id="other", season=1, show_rating_key="another-show")
        client = authed_client(_app(app_factory, conn), conn)

        resp = client.post("/api/media/s1/delete", json={"seasons": ["s2", "other"]})

        assert resp.status_code == 409
        assert all(_row_exists(conn, media_id) for media_id in ("s1", "s2", "other"))

    def test_a_film_cannot_take_seasons_with_it(self, app_factory, authed_client, conn):
        _insert_movie(conn)
        _show(conn, 1)
        client = authed_client(_app(app_factory, conn), conn)

        resp = client.post("/api/media/m1/delete", json={"seasons": ["s1"]})

        assert resp.status_code == 409
        assert _row_exists(conn, "m1") and _row_exists(conn, "s1")

    def test_a_failure_part_way_says_which_seasons_went(self, app_factory, authed_client, conn):
        _show(conn, 3)
        client = authed_client(_app(app_factory, conn), conn)
        removals = iter([delete_route.delete_tracked_files] * 2)

        def fails_the_third(*args, **kwargs):
            for removal in removals:
                return removal(*args, **kwargs)
            raise OSError("read-only")

        with patch.object(delete_route, "delete_tracked_files", fails_the_third):
            resp = client.post("/api/media/s1/delete", json={"seasons": ["s2", "s3"]})

        assert resp.status_code == 409
        assert sorted(resp.json()["deleted"]) == ["s1", "s2"]
        assert _row_exists(conn, "s3")


class TestWhatWasShown:
    """What the page showed of each item is held against what it is when the delete comes in."""

    _SHOWN = {n: {"season": n, "bytes": 2_000_000} for n in (1, 2)}

    def _delete(self, client, shown):
        return client.post(
            "/api/media/s1/delete",
            json={"seasons": ["s2"], "shown": {f"s{n}": was for n, was in shown.items()}},
        )

    def test_seasons_that_still_are_what_was_shown_go(self, app_factory, authed_client, conn):
        _show(conn, 2)
        client = authed_client(_app(app_factory, conn), conn)

        assert self._delete(client, self._SHOWN).status_code == 200
        assert not (_row_exists(conn, "s1") or _row_exists(conn, "s2"))

    @pytest.mark.parametrize(
        "change", ["season_number = 7", "file_size_bytes = 9_000_000"], ids=["season", "size"]
    )
    def test_one_that_changed_while_the_password_was_typed_stops_them_all(
        self, app_factory, authed_client, conn, change
    ):
        _show(conn, 2)
        files = [path for n in (1, 2) for path in _paths(conn, f"s{n}")]
        client = authed_client(_app(app_factory, conn), conn)
        token = client.cookies.get(HOST_SESSION_COOKIE)
        for _ in range(3):
            assert delete_route._DELETES_WITHOUT_PASSWORD.check(hash_token(token))
        assert self._delete(client, self._SHOWN).json()["error"] == "reauth_required"

        conn.execute(f"UPDATE media_items SET {change} WHERE id = 's2'")
        grant_recent_reauth(conn, token, "admin")
        conn.commit()
        resp = self._delete(client, self._SHOWN)

        assert (resp.status_code, resp.json()["error"]) == (409, "plan_changed")
        assert _row_exists(conn, "s1") and _row_exists(conn, "s2")
        assert files and all(path.exists() for path in files)

    def test_one_that_was_not_shown_stops_them_all(self, app_factory, authed_client, conn):
        _show(conn, 2)
        client = authed_client(_app(app_factory, conn), conn)

        resp = self._delete(client, {1: self._SHOWN[1]})

        assert resp.status_code == 409
        assert _row_exists(conn, "s1") and _row_exists(conn, "s2")


class TestPasswordAgain:
    def test_the_fourth_delete_of_a_session_asks_for_the_password_again(
        self, app_factory, authed_client, conn
    ):
        _films(conn, 4)
        client = authed_client(_app(app_factory, conn), conn)

        answers = [client.post(f"/api/media/m{n}/delete") for n in range(1, 5)]

        assert [a.status_code for a in answers[:3]] == [200, 200, 200]
        assert answers[3].status_code == 403
        assert answers[3].json()["reauth_required"] is True
        assert _row_exists(conn, "m4")

    def test_a_password_entered_lately_lets_the_session_delete_on(
        self, app_factory, authed_client, conn
    ):
        _films(conn, 5)
        client = authed_client(_app(app_factory, conn), conn, with_reauth=True)

        answers = [client.post(f"/api/media/m{n}/delete") for n in range(1, 6)]

        assert [a.status_code for a in answers] == [200] * 5

    def test_another_session_of_the_same_admin_has_its_own_count(
        self, app_factory, authed_client, conn
    ):
        _films(conn, 4)
        app = _app(app_factory, conn)
        first = authed_client(app, conn)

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
        _films(conn, 4)
        insert_scheduled_action(
            conn, media_item_id="m4", action="protected_forever", token="tok-m4"
        )
        conn.execute("UPDATE media_items SET tracked_files = NULL WHERE id = 'm3'")
        conn.commit()
        client = authed_client(_app(app_factory, conn), conn)
        target = {"unknown": "nope", "kept": "m4", "refused": "m3"}.get(asks, "m1")

        with (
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

    def test_a_removal_begun_counts_even_when_an_unexpected_error_follows(
        self, app_factory, authed_client, conn
    ):
        _films(conn, 4)
        client = authed_client(_app(app_factory, conn), conn)

        with patch.object(
            delete_route, "delete_tracked_files", side_effect=RuntimeError("mid-removal")
        ) as removal:
            for n in (1, 2, 3):
                with pytest.raises(RuntimeError):
                    client.post(f"/api/media/m{n}/delete")
            fourth = client.post("/api/media/m4/delete")

        assert fourth.status_code == 403
        assert fourth.json()["reauth_required"] is True
        assert removal.call_count == 3

    def test_a_title_playing_now_costs_one_delete_for_its_two_requests(
        self, app_factory, authed_client, conn
    ):
        _films(conn, 4)
        client = authed_client(_app(app_factory, conn), conn)
        plays = _playing("m1", "m2", "m3", "m4")

        with (
            patch.object(delete_route, "playing_now", return_value=plays),
        ):
            for n in (1, 2, 3):
                assert client.post(f"/api/media/m{n}/delete").json()["error"] == "playing"
                again = client.post(f"/api/media/m{n}/delete", json={"even_if_playing": True})
                assert again.status_code == 200
            fourth = client.post("/api/media/m4/delete")

        assert fourth.json()["reauth_required"] is True


def _keep(conn, media_id: str) -> None:
    insert_scheduled_action(
        conn, media_item_id=media_id, action="protected_forever", token=f"tok-{media_id}"
    )


def _told(conn, *media_ids: str, show: str | None = None) -> dict[str, dict[str, object]]:
    """The keeps of each item as a page reads them now, as a delete sends them back."""
    of_show = fetch_show_kept_status(conn, show) if show else None
    told: dict[str, dict[str, object]] = {}
    for each in media_ids:
        own = fetch_keep(conn, each)
        told[each] = {"own": own and asdict(own), "show": of_show and asdict(of_show)}
    return told


def _keep_for_days(conn, media_id: str, days: int) -> None:
    ends = (datetime.now(UTC) + timedelta(days=days)).isoformat()
    insert_scheduled_action(
        conn,
        media_item_id=media_id,
        action="snoozed",
        execute_at=ends,
        token=f"days-{media_id}",
    )


def _listed(conn, media_id: str, *, in_library: int, first: str, last: str) -> None:
    conn.execute(
        "UPDATE media_items SET plex_library_id = ?, first_listed_at = ?, last_scanned_at = ?"
        " WHERE id = ?",
        (in_library, first, last, media_id),
    )
    conn.commit()


def _show_is_kept(conn) -> bool:
    return conn.execute("SELECT 1 FROM kept_shows").fetchone() is not None


class TestKeptDeletedByAnAdmin:
    """An admin told that a title is kept may delete it, and its keep goes with it."""

    def test_a_kept_film_is_deleted_with_its_keep_and_history_tells_both(
        self, app_factory, authed_client, conn
    ):
        _insert_movie(conn)
        _keep(conn, "m1")
        (film,) = _paths(conn, "m1")
        client = authed_client(_app(app_factory, conn), conn)

        resp = client.post("/api/media/m1/delete", json={"even_if_kept": _told(conn, "m1")})

        assert resp.status_code == 200
        assert not film.exists()
        assert not _row_exists(conn, "m1")
        assert conn.execute("SELECT 1 FROM scheduled_actions").fetchone() is None
        assert _audit_actions(conn, "m1") == ["unprotected", "deleted"]
        (detail,) = conn.execute(
            "SELECT detail FROM audit_log WHERE action = 'unprotected'"
        ).fetchone()
        assert event_title("unprotected", "m1", detail) == "Test Movie"

    def test_a_kept_season_the_person_was_not_told_of_stops_the_whole_request(
        self, app_factory, authed_client, conn
    ):
        _show(conn, 2)
        _keep(conn, "s1")
        _keep(conn, "s2")
        client = authed_client(_app(app_factory, conn), conn)

        told = _told(conn, "s1")
        resp = client.post("/api/media/s1/delete", json={"seasons": ["s2"], "even_if_kept": told})

        assert resp.json()["error"] == "kept"
        assert all(path.exists() for each in ("s1", "s2") for path in _paths(conn, each))

    def test_a_kept_show_stays_kept_until_its_last_season_goes(
        self, app_factory, authed_client, conn
    ):
        _show(conn, 2)
        insert_kept_show(conn, show_rating_key="show-rk", action="protected_forever")
        client = authed_client(_app(app_factory, conn), conn)

        told = _told(conn, "s1", "s2", show="show-rk")
        first = client.post("/api/media/s1/delete", json={"even_if_kept": told})
        assert (first.status_code, _show_is_kept(conn)) == (200, True)
        last = client.post("/api/media/s2/delete", json={"even_if_kept": told})

        assert (last.status_code, _show_is_kept(conn)) == (200, False)
        assert _audit_actions(conn, "show-rk") == ["removed_show_keep"]

    def test_a_delete_that_fails_leaves_the_keep(self, app_factory, authed_client, conn):
        _insert_movie(conn)
        _keep(conn, "m1")
        client = authed_client(_app(app_factory, conn), conn)

        with patch.object(delete_route, "delete_tracked_files", side_effect=OSError("busy")):
            resp = client.post("/api/media/m1/delete", json={"even_if_kept": _told(conn, "m1")})

        assert resp.status_code == 409
        assert client.post("/api/media/m1/delete").json()["error"] == "kept"
        assert _paths(conn, "m1")[0].exists()

    def test_a_restart_never_finishes_a_kept_title_s_delete_by_itself(self, conn):
        _show(conn, 1)
        _keep(conn, "s1")
        first, second = _paths(conn, "s1")

        def cut_short(*_args, **_kwargs):
            first.unlink()
            raise KeyboardInterrupt

        with (
            patch.object(delete_route, "delete_tracked_files", side_effect=cut_short),
            pytest.raises(KeyboardInterrupt),
        ):
            delete_route.delete_confirm(
                conn,
                delete_route.DeletePlan(ids=("s1",), digest=None),
                user="admin",
                role="admin",
                via="web",
                reauthed=True,
                even_if_playing=False,
                secret_key="x",
                even_if_kept={"s1": KeepsAsRead(fetch_keep(conn, "s1"), None)},
            )
        reconcile_pending_delete_intents(conn, secret_key="x")

        assert second.exists()
        assert conn.execute("SELECT 1 FROM scheduled_actions").fetchone()
        assert (
            conn.execute("SELECT 1 FROM delete_intents WHERE completed_at IS NULL").fetchone()
            is None
        )
        (detail,) = conn.execute(
            "SELECT detail FROM audit_log WHERE action = 'delete_failed'"
        ).fetchone()
        assert "1 of 2 files were deleted before it was cut short, and it is kept now" in detail

    def test_a_film_whose_keep_changed_since_it_was_read_is_refused(
        self, app_factory, authed_client, conn
    ):
        _insert_movie(conn)
        _keep_for_days(conn, "m1", 7)
        told = _told(conn, "m1")
        _keep(conn, "m1")
        client = authed_client(_app(app_factory, conn), conn)

        resp = client.post("/api/media/m1/delete", json={"even_if_kept": told})

        assert resp.json()["error"] == "kept"
        assert _paths(conn, "m1")[0].exists()

    def test_a_season_read_as_kept_is_refused_once_its_whole_show_is_kept_too(
        self, app_factory, authed_client, conn
    ):
        _show(conn, 1)
        _keep_for_days(conn, "s1", 7)
        told = _told(conn, "s1", show="show-rk")
        insert_kept_show(conn, show_rating_key="show-rk", action="protected_forever")
        client = authed_client(_app(app_factory, conn), conn)

        resp = client.post("/api/media/s1/delete", json={"even_if_kept": told})

        assert resp.json()["error"] == "kept"
        assert all(path.exists() for path in _paths(conn, "s1"))

    def test_the_copy_that_stays_gets_the_keep_of_the_one_deleted(
        self, app_factory, authed_client, conn
    ):
        _insert_movie(conn, media_id="m1")
        _insert_movie(conn, media_id="m2")
        _keep(conn, "m1")
        client = authed_client(_app(app_factory, conn), conn)

        client.post("/api/media/m1/delete", json={"even_if_kept": _told(conn, "m1")})

        assert not _row_exists(conn, "m1")
        assert client.post("/api/media/m2/delete").json()["error"] == "kept"
        assert (
            conn.execute(
                "SELECT action FROM scheduled_actions WHERE media_item_id = 'm2'"
            ).fetchone()[0]
            == "protected_forever"
        )

    def test_the_show_that_stays_gets_the_show_keep_of_the_one_deleted(
        self, app_factory, authed_client, conn
    ):
        _show(conn, 1)
        _insert_tv_season(conn, media_id="c1", season=1, show_rating_key="copy-rk")
        insert_kept_show(conn, show_rating_key="show-rk", action="protected_forever")
        client = authed_client(_app(app_factory, conn), conn)

        told = _told(conn, "s1", show="show-rk")
        resp = client.post("/api/media/s1/delete", json={"even_if_kept": told})

        assert resp.status_code == 200
        kept = [r[0] for r in conn.execute("SELECT show_rating_key FROM kept_shows")]
        assert kept == ["copy-rk"]

    def test_a_separate_show_in_another_library_is_not_marked_kept(
        self, app_factory, authed_client, conn
    ):
        _show(conn, 1)
        _insert_tv_season(conn, media_id="c1", season=1, show_rating_key="other-rk")
        _listed(conn, "s1", in_library=1, first="2026-01-01", last="2026-03-01")
        _listed(conn, "c1", in_library=2, first="2026-01-01", last="2026-03-01")
        insert_kept_show(conn, show_rating_key="show-rk", action="protected_forever")
        client = authed_client(_app(app_factory, conn), conn)

        told = _told(conn, "s1", show="show-rk")
        resp = client.post("/api/media/s1/delete", json={"even_if_kept": told})

        assert resp.status_code == 200
        assert not _show_is_kept(conn)

    def test_a_copy_listed_after_the_kept_one_was_last_read_gets_its_keep(
        self, app_factory, authed_client, conn
    ):
        _insert_movie(conn, media_id="m1")
        _insert_movie(conn, media_id="m2")
        _listed(conn, "m1", in_library=1, first="2026-01-01", last="2026-02-01")
        _listed(conn, "m2", in_library=2, first="2026-03-01", last="2026-03-01")
        _keep(conn, "m1")
        client = authed_client(_app(app_factory, conn), conn)

        client.post("/api/media/m1/delete", json={"even_if_kept": _told(conn, "m1")})

        assert client.post("/api/media/m2/delete").json()["error"] == "kept"
        (said,) = conn.execute(
            "SELECT detail FROM audit_log WHERE media_item_id = 'm2' AND action = 'kept'"
        ).fetchone()
        assert "new key" not in said

    def test_a_viewer_cannot_delete_a_kept_title(self, app_factory, viewer_client, conn):
        _insert_movie(conn)
        _keep(conn, "m1")
        client = viewer_client(_app(app_factory, conn), conn)

        resp = client.post("/api/media/m1/delete", json={"even_if_kept": _told(conn, "m1")})

        assert resp.status_code == 403
        assert _paths(conn, "m1")[0].exists()
