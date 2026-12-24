"""Tests for the library's delete, keep and re-download routes."""

from __future__ import annotations

import json
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.password_hash import set_user_email
from mediaman.domain.engine import current
from mediaman.domain.media_actions import deletion as delete_route
from mediaman.platform.db import get_db
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.web.repository.delete_intents import reconcile_pending_delete_intents
from mediaman.web.routes.library import router as library_router
from mediaman.web.routes.library_api import _KEEP_LIMITER
from mediaman.web.routes.library_api import router as library_api_router
from mediaman.web.routes.library_api.delete import _DELETE_LIMITER
from mediaman.web.routes.library_api.redownload import _REDOWNLOAD_LIMITER
from tests.helpers.factories import (
    insert_kept_show,
    insert_media_item,
    insert_scheduled_action,
    scheduled_ids,
)
from tests.helpers.fake_engine import FakeEngine

PAST = date(2025, 1, 1)


@pytest.fixture
def library(tmp_path, monkeypatch) -> FakeEngine:
    """A running engine and one delete folder; the items inserted after this have their files
    in it."""
    root = tmp_path / "media"
    root.mkdir()
    (root / "keep.txt").write_text("x")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    engine = FakeEngine(now=datetime(2026, 3, 10, 12, 0, tzinfo=UTC))
    monkeypatch.setattr(current, "_published", [engine])
    return engine


@pytest.fixture(autouse=True)
def _with_a_library(library):
    _KEEP_LIMITER.reset()
    _DELETE_LIMITER.reset()


def _file(relative: str, size: int) -> dict:
    """A tracked file: on disk when a delete folder is set, a made-up path when none is."""
    root = os.environ.get("MEDIAMAN_DELETE_ROOTS")
    path = Path(root or "/media") / relative
    if root:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        os.truncate(path, size)
    return {"path": str(path), "size": size}


def _set_ids(conn, media_id: str, **fields) -> None:
    for column, value in fields.items():
        if column == "tracked_files" and value is not None:
            value = json.dumps(value)
        conn.execute(f"UPDATE media_items SET {column} = ? WHERE id = ?", (value, media_id))
    conn.commit()


def _insert_movie(
    conn, media_id: str = "m1", tmdb_id: int | None = 550, tracked_files: list | None = None
) -> None:
    tracked = tracked_files
    if tracked is None:
        tracked = [_file(f"movies/{media_id}/Test Movie (2020).mkv", 1_000_000)]
    insert_media_item(
        conn,
        id=media_id,
        title="Test Movie",
        media_type="movie",
        plex_rating_key="rk1",
        file_path=tracked[0]["path"] if tracked else "/media/movie.mkv",
        file_size_bytes=1_000_000,
    )
    _set_ids(conn, media_id, tmdb_id=tmdb_id, tracked_files=tracked)


def _insert_tv_season(
    conn,
    media_id: str = "s1",
    season: int = 1,
    tvdb_id: int | None = 81189,
    show_rating_key: str = "show-rk",
    tracked_files: list | None = None,
) -> None:
    tracked = tracked_files
    if tracked is None:
        folder = f"tv/{media_id}/Season {season:02d}"
        tracked = [
            _file(f"{folder}/The Show - S{season:02d}E01.mkv", 500),
            _file(f"{folder}/The Show - S{season:02d}E02.mkv", 600),
        ]
    insert_media_item(
        conn,
        id=media_id,
        title="The Show",
        media_type="tv_season",
        plex_rating_key=f"rk-{media_id}",
        file_path=os.path.dirname(tracked[0]["path"]),
        file_size_bytes=2_000_000,
        season_number=season,
        show_title="The Show",
        show_rating_key=show_rating_key,
    )
    _set_ids(conn, media_id, tvdb_id=tvdb_id, tracked_files=tracked)


def _paths(conn, media_id: str) -> list[Path]:
    (raw,) = conn.execute(
        "SELECT tracked_files FROM media_items WHERE id = ?", (media_id,)
    ).fetchone()
    return [Path(entry["path"]) for entry in json.loads(raw)]


def _app(app_factory, conn):
    return app_factory(library_router, library_api_router, conn=conn)


def _audit_actions(conn, media_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT action FROM audit_log WHERE media_item_id = ?", (media_id,)
    ).fetchall()
    return [r["action"] for r in rows]


def _row_exists(conn, media_id: str) -> bool:
    return (
        conn.execute("SELECT 1 FROM media_items WHERE id = ?", (media_id,)).fetchone() is not None
    )


def _meanwhile(name: str, change):
    """Patch the delete service's *name* to run *change* once, before the real call."""
    real = getattr(delete_route, name)

    def run(*args, **kwargs):
        change()
        return real(*args, **kwargs)

    return patch.object(delete_route, name, side_effect=run)


class TestMediaDelete:
    def test_delete_requires_auth(self, app_factory, conn):
        _insert_movie(conn)
        client = TestClient(_app(app_factory, conn), raise_server_exceptions=True)

        assert client.post("/api/media/m1/delete").status_code == 401

    def test_delete_nonexistent_returns_403(self, app_factory, authed_client, conn):
        """An unknown id answers as forbidden, so nobody learns which ids exist."""
        client = authed_client(_app(app_factory, conn), conn)

        answer = client.post("/api/media/does-not-exist/delete")

        assert (answer.status_code, answer.json()["error"]) == (403, "not_in_library")

    def test_a_movies_files_are_removed_and_its_identity_kept(
        self, app_factory, authed_client, conn
    ):
        _insert_movie(conn)
        (film,) = _paths(conn, "m1")
        client = authed_client(_app(app_factory, conn), conn)

        resp = client.post("/api/media/m1/delete")

        assert resp.status_code == 200
        assert not film.exists()
        assert not _row_exists(conn, "m1")
        identity = conn.execute("SELECT tmdb_id, title FROM deleted_media").fetchone()
        assert tuple(identity) == (550, "Test Movie")

    def test_a_seasons_files_are_removed(self, app_factory, authed_client, conn):
        _insert_tv_season(conn)
        files = _paths(conn, "s1")
        client = authed_client(_app(app_factory, conn), conn)

        assert client.post("/api/media/s1/delete").status_code == 200

        assert not any(path.exists() for path in files)
        assert not _row_exists(conn, "s1")

    def test_delete_also_removes_scheduled_actions(self, app_factory, authed_client, conn):
        _insert_movie(conn)
        insert_scheduled_action(
            conn,
            media_item_id="m1",
            action="snoozed",
            execute_at=(datetime.now(UTC) - timedelta(days=1)).isoformat(),
            token="tok1",
            token_used=True,
        )
        client = authed_client(_app(app_factory, conn), conn)

        assert client.post("/api/media/m1/delete").status_code == 200

        assert conn.execute("SELECT 1 FROM scheduled_actions").fetchone() is None


class TestMediaDeleteRefusals:
    """A delete that cannot be done safely answers an error and changes nothing."""

    def _assert_refused(self, resp, conn, media_id, files, *, fact, status=409):
        assert resp.status_code == status
        assert fact in resp.json()["message"]
        assert _row_exists(conn, media_id)
        assert all(path.exists() for path in files)
        assert _audit_actions(conn, media_id) == []
        assert conn.execute("SELECT 1 FROM delete_intents").fetchone() is None

    @pytest.mark.parametrize(
        ("mode", "said"), [("off", current.DOWNLOADS_OFF), ("on", current.STARTING)]
    )
    def test_without_the_engine_nothing_is_deleted_and_the_reason_is_said(
        self, app_factory, authed_client, conn, monkeypatch, mode, said
    ):
        _insert_movie(conn)
        monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
        monkeypatch.setattr(current, "_published", [None])
        client = authed_client(_app(app_factory, conn), conn)

        resp = client.post("/api/media/m1/delete")

        self._assert_refused(resp, conn, "m1", _paths(conn, "m1"), fact=said, status=503)

    def test_scheduled_deletion_in_progress(self, app_factory, authed_client, conn):
        _insert_movie(conn)
        insert_scheduled_action(conn, media_item_id="m1", action="scheduled_deletion")
        conn.execute("UPDATE scheduled_actions SET delete_status = 'deleting'")
        conn.commit()
        client = authed_client(_app(app_factory, conn), conn)

        resp = client.post("/api/media/m1/delete")

        self._assert_refused(resp, conn, "m1", _paths(conn, "m1"), fact="in progress")

    def test_scheduled_deletion_starting_during_the_check(self, app_factory, authed_client, conn):
        _insert_movie(conn)
        insert_scheduled_action(conn, media_item_id="m1", action="scheduled_deletion")
        client = authed_client(_app(app_factory, conn), conn)

        def deletion_starts():
            db = get_db()
            db.execute("UPDATE scheduled_actions SET delete_status = 'deleting'")
            db.commit()

        with _meanwhile("plan_removal", deletion_starts):
            resp = client.post("/api/media/m1/delete")

        self._assert_refused(resp, conn, "m1", _paths(conn, "m1"), fact="in progress")

    def test_another_item_tracking_a_file_of_the_season(self, app_factory, authed_client, conn):
        _insert_tv_season(conn)
        _insert_tv_season(
            conn,
            "copy",
            show_rating_key="copy-show",
            tracked_files=[{"path": str(_paths(conn, "s1")[0]), "size": 500}],
        )
        client = authed_client(_app(app_factory, conn), conn)

        resp = client.post("/api/media/s1/delete")

        self._assert_refused(resp, conn, "s1", _paths(conn, "s1"), fact="Another library item")


class TestMediaDeleteRefusesKeptItems:
    """An item the scanner keeps is never deleted from the Library."""

    @pytest.mark.parametrize(
        ("action", "execute_in", "token_used"),
        [
            ("protected_forever", None, False),
            ("protected_forever", None, True),
            ("snoozed", timedelta(hours=2), False),
            ("snoozed", timedelta(days=30), True),
        ],
        ids=["forever", "forever-from-email", "snooze-ending-today", "snooze-from-email"],
    )
    def test_kept_movie_is_refused_and_left_in_place(
        self, app_factory, authed_client, conn, action, execute_in, token_used
    ):
        _insert_movie(conn)
        insert_scheduled_action(
            conn,
            media_item_id="m1",
            action=action,
            execute_at=(datetime.now(UTC) + execute_in).isoformat() if execute_in else None,
            token="tok1",
            token_used=token_used,
        )
        client = authed_client(_app(app_factory, conn), conn)

        resp = client.post("/api/media/m1/delete")

        assert resp.status_code == 409
        assert "kept" in resp.json()["message"]
        assert _paths(conn, "m1")[0].exists()
        assert conn.execute("SELECT 1 FROM scheduled_actions").fetchone()

    def test_season_of_a_kept_show_is_refused(self, app_factory, authed_client, conn):
        _insert_tv_season(conn)
        insert_kept_show(conn, show_rating_key="show-rk", action="protected_forever")
        client = authed_client(_app(app_factory, conn), conn)

        assert client.post("/api/media/s1/delete").status_code == 409

        assert all(path.exists() for path in _paths(conn, "s1"))

    def test_keep_landing_during_the_check_is_refused(self, app_factory, authed_client, conn):
        _insert_movie(conn)
        client = authed_client(_app(app_factory, conn), conn)

        def keep_lands():
            insert_scheduled_action(
                get_db(), media_item_id="m1", action="protected_forever", token="tok1"
            )

        with _meanwhile("plan_removal", keep_lands):
            resp = client.post("/api/media/m1/delete")

        assert resp.json()["error"] == "kept"
        assert _paths(conn, "m1")[0].exists()
        reconcile_pending_delete_intents(conn)
        assert _row_exists(conn, "m1")
        assert conn.execute("SELECT 1 FROM audit_log WHERE action='deleted'").fetchone() is None

    def test_row_pruned_during_the_check_is_not_reported_as_kept(
        self, app_factory, authed_client, conn
    ):
        _insert_movie(conn)
        client = authed_client(_app(app_factory, conn), conn)

        def scan_prunes_row():
            get_db().execute("DELETE FROM media_items WHERE id='m1'")
            get_db().commit()

        with _meanwhile("plan_removal", scan_prunes_row):
            resp = client.post("/api/media/m1/delete")

        assert resp.status_code == 409
        assert resp.json()["error"] == "not_in_library"
        assert conn.execute("SELECT 1 FROM audit_log WHERE action='deleted'").fetchone() is None

    def test_keep_landing_after_the_removal_started_does_not_refuse(
        self, app_factory, authed_client, conn
    ):
        _insert_movie(conn)
        client = authed_client(_app(app_factory, conn), conn)

        def keep_lands():
            insert_scheduled_action(
                get_db(), media_item_id="m1", action="protected_forever", token="tok1"
            )

        with _meanwhile("delete_tracked_files", keep_lands):
            assert client.post("/api/media/m1/delete").status_code == 200

        assert not _row_exists(conn, "m1")
        assert conn.execute("SELECT 1 FROM scheduled_actions").fetchone() is None


class TestMediaDeleteFailures:
    def test_a_removal_that_fails_keeps_the_row_and_a_retry_finishes_it(
        self, app_factory, authed_client, conn
    ):
        _insert_movie(conn)
        (film,) = _paths(conn, "m1")
        client = authed_client(_app(app_factory, conn), conn)

        with patch.object(delete_route, "delete_tracked_files", side_effect=OSError("read-only")):
            resp = client.post("/api/media/m1/delete")

        assert resp.status_code == 409
        assert film.exists() and _row_exists(conn, "m1")
        assert "deleted" not in _audit_actions(conn, "m1")
        intent = conn.execute("SELECT completed_at, last_error FROM delete_intents").fetchone()
        assert intent["completed_at"] and intent["last_error"]

        assert client.post("/api/media/m1/delete").status_code == 200
        assert not film.exists()


class TestMediaKeep:
    def test_keep_requires_auth(self, app_factory, conn):
        """Keep endpoint returns 401 without a session cookie."""
        _insert_movie(conn)
        app = _app(app_factory, conn)
        client = TestClient(app, raise_server_exceptions=True)

        resp = client.post("/api/media/m1/keep", data={"duration": "30 days"})
        assert resp.status_code == 401

    def test_keep_forever_inserts_protected_forever_action(self, app_factory, authed_client, conn):
        _insert_movie(conn)
        app = _app(app_factory, conn)
        client = authed_client(app, conn)

        resp = client.post("/api/media/m1/keep", data={"duration": "forever"})

        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True

        sa = conn.execute(
            "SELECT action FROM scheduled_actions WHERE media_item_id='m1' AND token_used=0"
        ).fetchone()
        assert sa is not None
        assert sa["action"] == "protected_forever"

    def test_keep_forever_is_audited_as_kept_and_a_timed_keep_as_snoozed(
        self, app_factory, authed_client, conn
    ):
        _insert_movie(conn)
        client = authed_client(_app(app_factory, conn), conn)

        client.post("/api/media/m1/keep", data={"duration": "forever"})
        assert _audit_actions(conn, "m1") == ["kept"]

        client.post("/api/media/m1/keep", data={"duration": "7 days"})
        assert _audit_actions(conn, "m1") == ["kept", "snoozed"]

    def test_keep_replaces_an_emailed_keep_whose_token_was_used(
        self, app_factory, authed_client, conn
    ):
        _insert_movie(conn)
        insert_scheduled_action(
            conn, media_item_id="m1", action="protected_forever", token="t1", token_used=True
        )
        conn.commit()
        client = authed_client(_app(app_factory, conn), conn)

        resp = client.post("/api/media/m1/keep", data={"duration": "7 days"})

        assert resp.status_code == 200
        rows = conn.execute(
            "SELECT action, snooze_duration FROM scheduled_actions WHERE media_item_id='m1'"
        ).fetchall()
        assert [(r["action"], r["snooze_duration"]) for r in rows] == [("snoozed", "7 days")]
        detail = conn.execute(
            "SELECT detail FROM audit_log WHERE media_item_id='m1' AND action='snoozed'"
        ).fetchone()["detail"]
        assert "replaced keep: protected_forever" in detail

    def test_keep_during_a_removal_converts_the_claimed_row_and_replaces_the_rest(
        self, app_factory, authed_client, conn
    ):
        _insert_movie(conn)
        insert_scheduled_action(
            conn,
            media_item_id="m1",
            action="scheduled_deletion",
            token="t1",
            delete_status="deleting",
        )
        insert_scheduled_action(conn, media_item_id="m1", action="snoozed", token="t2")
        conn.commit()
        client = authed_client(_app(app_factory, conn), conn)

        resp = client.post("/api/media/m1/keep", data={"duration": "forever"})

        assert resp.json()["deletion_running"] is True
        rows = conn.execute(
            "SELECT action, delete_status FROM scheduled_actions WHERE media_item_id='m1' "
            "ORDER BY id"
        ).fetchall()
        assert [(r["action"], r["delete_status"]) for r in rows] == [
            ("protected_forever", "deleting")
        ]

    def test_keep_30d_inserts_snoozed_action(self, app_factory, authed_client, conn):
        _insert_movie(conn)
        app = _app(app_factory, conn)
        client = authed_client(app, conn)

        resp = client.post("/api/media/m1/keep", data={"duration": "30 days"})

        assert resp.status_code == 200

        sa = conn.execute(
            "SELECT action, snooze_duration FROM scheduled_actions WHERE media_item_id='m1' AND token_used=0"
        ).fetchone()
        assert sa is not None
        assert sa["action"] == "snoozed"
        assert sa["snooze_duration"] == "30 days"

    def test_keep_invalid_duration_returns_400(self, app_factory, authed_client, conn):
        _insert_movie(conn)
        app = _app(app_factory, conn)
        client = authed_client(app, conn)

        resp = client.post("/api/media/m1/keep", data={"duration": "1y"})
        assert resp.status_code == 400

    def test_keep_nonexistent_item_returns_404(self, app_factory, authed_client, conn):
        app = _app(app_factory, conn)
        client = authed_client(app, conn)

        resp = client.post("/api/media/no-such-id/keep", data={"duration": "7 days"})
        assert resp.status_code == 404

    def test_keep_updates_existing_action(self, app_factory, authed_client, conn):
        """Keep on an already-kept item updates the existing row rather than inserting a duplicate."""
        _insert_movie(conn)
        app = _app(app_factory, conn)
        client = authed_client(app, conn)

        client.post("/api/media/m1/keep", data={"duration": "7 days"})
        resp = client.post("/api/media/m1/keep", data={"duration": "forever"})

        assert resp.status_code == 200
        rows = conn.execute(
            "SELECT id FROM scheduled_actions WHERE media_item_id='m1' AND token_used=0"
        ).fetchall()
        # Must be at most one active row
        assert len(rows) == 1
        sa = conn.execute(
            "SELECT action FROM scheduled_actions WHERE media_item_id='m1' AND token_used=0"
        ).fetchone()
        assert sa["action"] == "protected_forever"

    def test_keep_while_the_item_is_being_deleted_is_saved_and_says_so(
        self, app_factory, authed_client, conn
    ):
        _insert_movie(conn)
        insert_scheduled_action(
            conn,
            media_item_id="m1",
            action="scheduled_deletion",
            token="tok-m1",
            token_used=False,
            delete_status="deleting",
        )
        client = authed_client(_app(app_factory, conn), conn)

        resp = client.post("/api/media/m1/keep", data={"duration": "forever"})

        assert resp.status_code == 200
        body = resp.json()
        assert body["deletion_running"] is True
        assert "already being deleted" in body["message"]
        rows = conn.execute(
            "SELECT action, delete_status FROM scheduled_actions WHERE media_item_id='m1'"
        ).fetchall()
        assert [tuple(r) for r in rows] == [("protected_forever", "deleting")]

    def test_keep_of_an_item_not_being_deleted_carries_no_warning(
        self, app_factory, authed_client, conn
    ):
        _insert_movie(conn)
        insert_scheduled_action(
            conn,
            media_item_id="m1",
            action="scheduled_deletion",
            token="tok-m1",
            token_used=False,
            delete_status="pending",
        )
        client = authed_client(_app(app_factory, conn), conn)

        body = client.post("/api/media/m1/keep", data={"duration": "forever"}).json()

        assert body["deletion_running"] is False
        assert "message" not in body

    def test_keep_during_a_removal_that_succeeds_says_the_files_may_be_gone(
        self, app_factory, authed_client, conn, db_path, tmp_path, monkeypatch
    ):
        from datetime import UTC, datetime, timedelta

        from mediaman.domain.library.scanner import deletions
        from mediaman.platform.db import init_db

        root = tmp_path / "movies"
        root.mkdir()
        film = root / "Film.mkv"
        film.write_bytes(b"x")
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
        insert_media_item(conn, id="m1", plex_rating_key="rk1", file_path=str(film))
        _set_ids(conn, "m1", tracked_files=[{"path": str(film), "size": 1}])
        insert_scheduled_action(
            conn,
            media_item_id="m1",
            action="scheduled_deletion",
            token="tok-m1",
            execute_at=(datetime.now(UTC) - timedelta(hours=1)).isoformat(),
            token_used=False,
        )
        client = authed_client(_app(app_factory, conn), conn)
        real = deletions.delete_tracked_files
        responses = []

        def remove(tracked_files, **kwargs):
            responses.append(client.post("/api/media/m1/keep", data={"duration": "forever"}))
            return real(tracked_files, **kwargs)

        monkeypatch.setattr(deletions, "delete_tracked_files", remove)

        other = init_db(str(db_path))
        deletions.DeletionExecutor(conn=other).execute(only=scheduled_ids(other))

        assert [r.status_code for r in responses] == [200]
        assert "may already be gone" in responses[0].json()["message"]
        assert not film.exists()
        assert conn.execute("SELECT 1 FROM scheduled_actions").fetchone() is None
        audits = [
            r["action"]
            for r in conn.execute("SELECT action FROM audit_log WHERE media_item_id='m1'")
        ]
        assert audits == ["kept", "deleted"]


class TestMediaRedownload:
    @pytest.fixture(autouse=True)
    def _reset_limiter(self):
        _REDOWNLOAD_LIMITER.reset()

    @pytest.fixture(autouse=True)
    def _known_titles(self, library, conn):
        library.know_movie(42, "Dune", year=2021)
        library.know_show(77, "Severance", tvdb_id=999, seasons={1: [PAST], 2: [PAST]})
        audit_id = log_audit(conn, "9", "deleted", "for:Severance")
        record_deleted_media(
            conn,
            audit_id,
            media_type="tv_season",
            tmdb_id=77,
            tvdb_id=999,
            season_number=1,
            title="Severance",
        )
        conn.commit()

    @pytest.fixture
    def post(self, app_factory, authed_client, conn):
        client = authed_client(_app(app_factory, conn), conn)
        return lambda payload: client.post("/api/media/redownload", json=payload)

    MOVIE = {"title": "Dune", "tmdb_id": 42}
    SEASON = {"title": "Severance", "tvdb_id": 999, "season_number": 2}

    def test_redownload_requires_auth(self, app_factory, conn):
        client = TestClient(_app(app_factory, conn), raise_server_exceptions=True)
        assert client.post("/api/media/redownload", json={"title": "Dune"}).status_code == 401

    @pytest.mark.parametrize("payload", [MOVIE, SEASON], ids=["movie", "season"])
    def test_the_buttons_payloads_are_accepted(self, post, payload):
        resp = post(payload)
        assert (resp.status_code, resp.json()["ok"]) == (200, True)

    @pytest.mark.parametrize(
        "payload",
        [
            {"title": "Dune"},
            {"title": "Dune", "season_number": 1},
            {"title": "Severance", "tvdb_id": 999},
            {"title": "Dune", "tmdb_id": 42, "tvdb_id": 999, "season_number": 1},
            {"title": "   ", "tmdb_id": 42},
        ],
    )
    def test_a_request_without_a_usable_id_or_title_is_refused_with_400(self, post, payload):
        resp = post(payload)
        assert (resp.status_code, resp.json()["ok"]) == (400, False)

    def test_unknown_fields_are_still_refused(self, post):
        assert post({"title": "Dune", "tmdb_id": 42, "year": 2021}).status_code == 422

    def test_a_season_redownload_is_audited_under_the_token_the_dashboard_matches(self, post, conn):
        post(self.SEASON)
        rows = conn.execute(
            "SELECT media_item_id FROM audit_log WHERE action = 're_downloaded'"
        ).fetchall()
        assert [r["media_item_id"] for r in rows] == ["tvdb:999:s2"]

    @staticmethod
    def _queued_emails(conn) -> list[str]:
        rows = conn.execute("SELECT email, username FROM download_notifications").fetchall()
        assert {r["username"] for r in rows} <= {"admin"}
        return [r["email"] for r in rows]

    @pytest.mark.parametrize("payload", [MOVIE, SEASON], ids=["movie", "season"])
    def test_a_ready_notice_goes_to_the_admins_email(self, post, conn, payload):
        set_user_email(conn, "admin", "admin@example.com")
        post(payload)
        assert self._queued_emails(conn) == ["admin@example.com"]

    def test_a_season_ready_notice_waits_for_that_season(self, post, conn):
        set_user_email(conn, "admin", "admin@example.com")
        for season in (1, 2):
            post({**self.SEASON, "season_number": season})
        rows = conn.execute("SELECT season_number FROM download_notifications ORDER BY id")
        assert [r[0] for r in rows] == [1, 2]

    def test_a_notice_without_an_admin_email_is_kept_for_the_asker_until_an_address_is_set(
        self, post, conn
    ):
        set_user_email(conn, "admin", None)
        assert post(self.MOVIE).json()["ok"] is True
        assert post(self.SEASON).json()["ok"] is True
        rows = conn.execute(
            "SELECT email, username, title, tmdb_id, tvdb_id, season_number "
            "FROM download_notifications ORDER BY id"
        ).fetchall()
        assert [tuple(r) for r in rows] == [
            ("", "admin", "Dune", 42, None, None),
            ("", "admin", "Severance", None, 999, 2),
        ]

    def test_overlong_title_is_truncated_not_rejected(self, post, conn):
        assert post({"title": "A" * 300, "tmdb_id": 42}).status_code == 200
        (detail,) = conn.execute(
            "SELECT detail FROM audit_log WHERE action = 're_downloaded'"
        ).fetchone()
        assert "A" * 256 in detail and "A" * 257 not in detail
