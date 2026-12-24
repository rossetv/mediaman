"""POST /download/{token}: what an emailed link does when it is pressed."""

from __future__ import annotations

import threading
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.password_hash import create_user, set_user_email
from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineError, TitleKey, TitleStatus
from mediaman.domain.engine.config_store import add_client, add_indexer
from mediaman.platform.crypto import generate_download_token, validate_poll_token
from mediaman.platform.db import init_db, reset_connection, set_connection
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.web.routes.download import _tokens, reset_used_tokens
from mediaman.web.routes.download.submit import _DOWNLOAD_LIMITER_POST
from mediaman.web.routes.download.submit import router as submit_router
from tests.helpers.fake_engine import FakeEngine

FILM = TitleKey("movie", 42)
SHOW = TitleKey("tv", 601)


@pytest.fixture(autouse=True)
def engine(monkeypatch):
    reset_used_tokens()
    _DOWNLOAD_LIMITER_POST.reset()
    fake = FakeEngine(now=datetime(2026, 3, 10, 12, 0, tzinfo=UTC))
    fake.know_movie(FILM.tmdb_id, "Dune", year=2021)
    fake.know_show(SHOW.tmdb_id, "Severance", tvdb_id=999, seasons={1: [None]})
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [fake])
    return fake


def _make_token(
    secret_key: str,
    title: str = "Dune",
    media_type: str = "movie",
    tmdb_id: int | None = 42,
) -> str:
    return generate_download_token(
        email="viewer@example.com",
        action="download",
        title=title,
        media_type=media_type,
        tmdb_id=tmdb_id,
        recommendation_id=None,
        secret_key=secret_key,
    )


def _app(app_factory, conn):
    return app_factory(submit_router, conn=conn)


def _post(app_factory, conn, token: str):
    return TestClient(_app(app_factory, conn)).post(f"/download/{token}")


@pytest.mark.parametrize("token", ["this-is-garbage", "x" * 4097])
def test_a_bad_link_is_gone(app_factory, conn, token):
    assert _post(app_factory, conn, token).status_code == 410


def test_a_link_works_once(app_factory, conn, secret_key):
    token = _make_token(secret_key)
    assert _post(app_factory, conn, token).status_code == 200
    second = _post(app_factory, conn, token)
    assert second.status_code == 409
    assert "already been used" in second.json()["error"]


def test_two_presses_at_the_same_instant_use_a_link_once(
    app_factory, conn, secret_key, monkeypatch
):
    together = threading.Barrier(2, timeout=10)
    claim = _tokens.claim_download_token

    def claim_together(*args, **kwargs):
        together.wait()
        return claim(*args, **kwargs)

    monkeypatch.setattr(_tokens, "claim_download_token", claim_together)
    app = _app(app_factory, conn)
    token = _make_token(secret_key)
    answers: list[tuple[int, str]] = []

    def press_once():
        answer = TestClient(app).post(f"/download/{token}")
        answers.append((answer.status_code, answer.json().get("error", "")))

    presses = [threading.Thread(target=press_once) for _ in range(2)]
    for press in presses:
        press.start()
    for press in presses:
        press.join(timeout=20)

    assert sorted(answers) == [(200, ""), (409, "This download link has already been used")]


def test_a_used_link_stays_used_after_a_restart(app_factory, conn, secret_key, db_path):
    token = _make_token(secret_key)
    assert _post(app_factory, conn, token).status_code == 200
    app = _app(app_factory, conn)
    conn.close()
    reset_connection()
    reset_used_tokens()
    reopened = init_db(str(db_path))
    set_connection(reopened)
    app.state.db = reopened

    again = TestClient(app).post(f"/download/{token}")
    assert (again.status_code, again.json()["error"]) == (
        409,
        "This download link has already been used",
    )
    reopened.close()


def test_a_link_pressed_before_setup_is_finished_does_not_promise_a_download(
    app_factory, conn, secret_key
):
    data = _post(app_factory, conn, _make_token(secret_key)).json()
    assert data["setup"] in data["message"] and "starting shortly" not in data["message"]


def test_a_film_link_asks_for_it_and_answers_with_a_poll_token(
    app_factory, conn, secret_key, engine
):
    add_indexer(conn, secret_key, name="A", base_url="http://indexer.test", api_key="k", now="now")
    add_client(conn, secret_key, kind="nzbget", name="N", url="http://nzbget.test", password="p")
    data = _post(app_factory, conn, _make_token(secret_key)).json()
    assert data["message"] == "Added 'Dune' — download starting shortly"
    assert FILM in engine.states([FILM])
    poll = validate_poll_token(data["poll_token"], secret_key)
    assert poll is not None and (poll["svc"], poll["tmdb"]) == ("radarr", 42)
    assert conn.execute("SELECT email FROM download_notifications").fetchone()[0]
    assert conn.execute("SELECT action FROM audit_log").fetchone()[0] == "downloaded"


def test_a_show_link_asks_for_the_show(app_factory, conn, secret_key, engine):
    resp = _post(app_factory, conn, _make_token(secret_key, "Severance", "tv", 601))
    assert (resp.status_code, resp.json()["service"]) == (200, "sonarr")
    assert SHOW in engine.states([SHOW])


def test_a_show_link_gets_the_seasons_nobody_asked_for_yet(app_factory, conn, secret_key, engine):
    engine.know_show(602, "Salt Road", tvdb_id=9701, seasons={1: [None], 2: [None]})
    show = TitleKey("tv", 602)
    engine.add_title(show, frozenset({1}))
    resp = _post(app_factory, conn, _make_token(secret_key, "Salt Road", "tv", 602))
    assert resp.status_code == 200
    assert {s.number for s in engine.states([show])[show].seasons if s.wanted} == {1, 2}
    rows = conn.execute("SELECT season_number FROM download_notifications").fetchall()
    assert [r[0] for r in rows] == [None]


def test_a_show_link_says_which_seasons_stayed_out(app_factory, conn, secret_key, engine):
    engine.know_show(602, "Salt Road", tvdb_id=9701, seasons={1: [None], 2: [None], 3: [None]})
    engine.add_title(TitleKey("tv", 602), frozenset({1}))
    audit_id = log_audit(conn, "602", "deleted", "Deleted a season", actor="boss")
    record_deleted_media(
        conn,
        audit_id,
        media_type="tv_season",
        tmdb_id=602,
        tvdb_id=9701,
        season_number=2,
        title="Salt Road",
    )
    conn.commit()
    data = _post(app_factory, conn, _make_token(secret_key, "Salt Road", "tv", 602)).json()
    assert data["kept_out"].startswith("Season 2 was deleted by an admin")


@pytest.mark.parametrize(("role", "status"), [("viewer", 403), ("admin", 200)])
def test_a_link_brings_back_a_film_an_admin_deleted_for_an_admin_alone(
    app_factory, conn, secret_key, engine, role, status
):
    create_user(conn, "sam", "password1234", role=role, enforce_policy=False)
    set_user_email(conn, "sam", "viewer@example.com")
    engine.add_title(FILM)
    engine.forget_files(FILM)
    audit_id = log_audit(conn, "10", "deleted", "Deleted 'Dune'", actor="boss")
    record_deleted_media(
        conn,
        audit_id,
        media_type="movie",
        tmdb_id=FILM.tmdb_id,
        tvdb_id=None,
        season_number=None,
        title="Dune",
    )
    conn.commit()
    token = _make_token(secret_key)
    for _ in range(2 if status == 403 else 1):  # a refused link is given back
        assert _post(app_factory, conn, token).status_code == status
    wanted = engine.states([FILM])[FILM].status is not TitleStatus.NOT_WANTED
    assert wanted is (status == 200)


@pytest.mark.parametrize("media_type", ["movie", "tv"])
def test_a_link_with_no_tmdb_id_asks_for_nothing_and_stays_usable(
    app_factory, conn, secret_key, engine, media_type
):
    token = _make_token(secret_key, "Ambiguous Title", media_type, None)
    for _ in range(2):
        assert _post(app_factory, conn, token).status_code == 422
    assert engine.queue() == ()


def test_an_engine_that_fails_leaves_the_link_usable(
    app_factory, conn, secret_key, engine, monkeypatch
):
    def broken(*_a, **_k):
        raise EngineError("broken")

    token = _make_token(secret_key)
    with monkeypatch.context() as patched:
        patched.setattr(engine, "add_title", broken)
        assert _post(app_factory, conn, token).status_code == 502
    assert _post(app_factory, conn, token).status_code == 200


def test_the_log_of_an_add_masks_the_address_it_is_for(app_factory, conn, secret_key, caplog):
    with caplog.at_level("INFO", logger="mediaman.web.routes.download.submit"):
        assert _post(app_factory, conn, _make_token(secret_key)).status_code == 200
    assert "viewer@example.com" not in caplog.text
    assert "v***@example.com" in caplog.text


def test_a_failed_audit_write_takes_the_notification_row_with_it(conn):
    from mediaman.web.routes.download.submit import _record_and_respond

    with pytest.raises(UnicodeEncodeError):
        _record_and_respond(
            conn=conn,
            email="viewer@example.com",
            title="Dune",
            media_type="movie",
            tmdb_id=42,
            service="radarr",
            audit_action="re-downloaded",
            audit_detail="\ud800",
            secret_key="k" * 64,
        )

    assert not conn.in_transaction
    assert conn.execute("SELECT COUNT(*) FROM download_notifications").fetchone()[0] == 0


class TestDownloadSubmitRecipient:
    def _redeem(self, app_factory, conn, token):
        client = TestClient(_app(app_factory, conn), raise_server_exceptions=True)
        assert client.post(f"/download/{token}").status_code == 200
        return [r["email"] for r in conn.execute("SELECT email FROM download_notifications")]

    def test_a_link_for_an_account_notifies_that_accounts_address(
        self, app_factory, conn, secret_key
    ):
        uid = conn.execute(
            "INSERT INTO admin_users (username, password_hash, role, created_at, email)"
            " VALUES ('viewer', 'x', 'viewer', '2026-01-01', 'viewer@example.com')"
        ).lastrowid
        conn.commit()
        token = generate_download_token(
            user_id=uid,
            action="download",
            title="Dune",
            media_type="movie",
            tmdb_id=42,
            recommendation_id=None,
            secret_key=secret_key,
        )
        assert self._redeem(app_factory, conn, token) == ["viewer@example.com"]

    def test_a_link_for_one_of_two_accounts_sharing_an_address_is_noted_as_that_one_s(
        self, app_factory, conn, secret_key
    ):
        for name in ("ana", "bea"):
            conn.execute(
                "INSERT INTO admin_users (username, password_hash, role, created_at, email)"
                " VALUES (?, 'x', 'viewer', '2026-01-01', 'home@example.com')",
                (name,),
            )
        conn.commit()
        bea = conn.execute("SELECT id FROM admin_users WHERE username = 'bea'").fetchone()[0]
        token = generate_download_token(
            user_id=bea,
            action="download",
            title="Dune",
            media_type="movie",
            tmdb_id=42,
            recommendation_id=None,
            secret_key=secret_key,
        )

        assert self._redeem(app_factory, conn, token) == ["home@example.com"]
        assert [r[0] for r in conn.execute("SELECT username FROM download_notifications")] == [
            "bea"
        ]
        assert [r[0] for r in conn.execute("SELECT user_id FROM user_download_requests")] == [bea]

    def test_a_link_for_an_account_since_removed_downloads_and_notifies_no_one(
        self, app_factory, conn, secret_key
    ):
        token = generate_download_token(
            user_id=999,
            action="download",
            title="Dune",
            media_type="movie",
            tmdb_id=42,
            recommendation_id=None,
            secret_key=secret_key,
        )
        assert self._redeem(app_factory, conn, token) == []

    def test_a_link_emailed_with_the_address_inside_still_works(
        self, app_factory, conn, secret_key
    ):
        """Links already sent carry the address itself and stay good for their 14 days."""
        import time

        from mediaman.platform.crypto.tokens import _TOKEN_PURPOSE_DOWNLOAD, _encode_signed

        payload = {
            "email": "viewer@example.com",
            "act": "download",
            "title": "Dune",
            "mt": "movie",
            "tmdb": 42,
            "sid": None,
            "exp": int(time.time()) + 14 * 86400,
        }
        token = _encode_signed(payload, secret_key, _TOKEN_PURPOSE_DOWNLOAD)
        assert self._redeem(app_factory, conn, token) == ["viewer@example.com"]


def test_a_link_pressed_too_often_is_refused_with_a_wait(app_factory, conn):
    client = TestClient(_app(app_factory, conn))
    for _ in range(_DOWNLOAD_LIMITER_POST._max_attempts):
        client.post("/download/this-is-garbage")
    refused = client.post("/download/this-is-garbage")
    assert (refused.status_code, refused.headers["Retry-After"]) == (429, "60")


def test_a_link_for_a_film_already_waiting_says_why_it_still_waits(app_factory, conn, secret_key):
    current.engine().add_title(FILM)
    resp = _post(app_factory, conn, _make_token(secret_key))
    assert resp.status_code == 409
    assert resp.json()["setup"] in resp.json()["message"]
