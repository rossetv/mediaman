"""What the settings routes refuse, how often they may be asked, and which addresses there are."""

from __future__ import annotations

import re
from datetime import timedelta

import pytest

from mediaman.domain.auth.reauth import grant_recent_reauth, revoke_reauth
from mediaman.platform.rate_limit import limiters
from mediaman.platform.rate_limit.instances import SETTINGS_WRITE_LIMITER
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.settings import router, testers
from tests.helpers.factories import insert_settings

_ENGINE_SECTIONS = ("indexers", "clients", "engine", "files", "profiles", "media")


@pytest.fixture
def client(app_factory, authed_client, conn, templates_stub):
    app = app_factory(router, conn=conn, state_extras={"templates": templates_stub})
    return authed_client(app, conn, with_reauth=True)


def test_automatic_checks_leave_the_test_button_its_own_budget(client) -> None:
    for _ in range(20):
        assert client.post("/api/settings/test/openai?auto=1").status_code == 200
    assert client.post("/api/settings/test/openai").status_code == 200


def test_the_test_button_keeps_its_limit_beside_automatic_checks(client) -> None:
    for _ in range(10):
        assert client.post("/api/settings/test/openai").status_code == 200
    assert client.post("/api/settings/test/openai").status_code == 429
    assert client.post("/api/settings/test/openai?auto=1").status_code == 200


def test_automatic_checks_are_limited_too(client, monkeypatch) -> None:
    monkeypatch.setattr(testers, "_FAILED_DUE", timedelta(0))
    codes = [client.post("/api/settings/test/openai?auto=1").status_code for _ in range(50)]
    assert codes[-1] == 429


def test_a_test_or_save_over_its_limit_says_how_long_to_wait(client) -> None:
    for _ in range(11):
        test = client.post("/api/settings/test/openai")
    for _ in range(21):
        save = client.put("/api/settings", json={"scan_time": "10:00"})
    for refused in (test, save):
        assert refused.status_code == 429
        assert re.search(r"Try again in \d+ (second|minute)s?\.$", refused.json()["message"])


_SENSITIVE = {"openai_api_key": "a-key"}


def _unticketed_save(client, conn) -> tuple[int, str]:
    revoke_reauth(conn, client.cookies[HOST_SESSION_COOKIE])
    resp = client.put("/api/settings", json=_SENSITIVE)
    return resp.status_code, resp.json()["error"]


def test_a_save_that_asks_for_the_password_first_takes_one_try(client, conn, monkeypatch) -> None:
    monkeypatch.setattr(SETTINGS_WRITE_LIMITER, "_max_attempts", 3)
    for _ in range(3):
        assert _unticketed_save(client, conn) == (403, "reauth_required")
        grant_recent_reauth(conn, client.cookies[HOST_SESSION_COOKIE], "admin")
        assert client.put("/api/settings", json=_SENSITIVE).status_code == 200
    # the saves themselves are still counted, and no ticket is asked for once they are used up
    assert client.put("/api/settings", json=_SENSITIVE).status_code == 429
    assert _unticketed_save(client, conn) == (429, "too_many_requests")


def test_saves_without_a_password_check_have_a_limit_of_their_own(client, conn) -> None:
    answers = [_unticketed_save(client, conn) for _ in range(31)]
    assert answers[:30] == [(403, "reauth_required")] * 30
    assert answers[30] == (429, "too_many_requests")
    assert client.put("/api/settings", json={"scan_time": "10:00"}).status_code == 200


def test_many_saves_without_a_password_check_shut_nobody_out_for_the_day(
    client, conn, monkeypatch
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(limiters.time, "monotonic", lambda: clock[0])
    for _ in range(200):
        clock[0] += 3
        assert _unticketed_save(client, conn) == (403, "reauth_required")
    clock[0] += 60
    assert _unticketed_save(client, conn) == (403, "reauth_required")
    grant_recent_reauth(conn, client.cookies[HOST_SESSION_COOKIE], "admin")
    assert client.put("/api/settings", json=_SENSITIVE).status_code == 200


def test_saves_with_a_refused_address_count(client, conn) -> None:
    grant_recent_reauth(conn, client.cookies[HOST_SESSION_COOKIE], "admin")
    body = {"json": {"plex_url": "http://169.254.169.254/"}}
    answers = [client.put("/api/settings", **body).status_code for _ in range(21)]
    assert answers == [400] * 20 + [429]


def test_a_folder_the_page_may_not_read_is_not_called_missing(
    client, tmp_path, monkeypatch
) -> None:
    root = tmp_path.resolve() / "root"
    real = root / "real"
    real.mkdir(parents=True)
    (root / "link").symlink_to(real)
    outside = tmp_path.resolve() / "outside"
    outside.mkdir()
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))

    def answer(path) -> tuple[int, str]:
        resp = client.get("/api/settings/disk-usage", params={"path": str(path)})
        return resp.status_code, resp.json().get("error", "")

    assert answer(real) == (200, "")
    assert answer(root / "gone") == (404, "not_found")
    hidden = (403, "not_allowed")
    assert answer(root / "link") == hidden
    # nothing outside is told from what is not there at all
    assert answer(outside) == answer(outside / "gone") == hidden


def test_a_disk_that_cannot_be_read_says_so_in_a_sentence(client, monkeypatch) -> None:
    def broken(_path):
        raise PermissionError

    monkeypatch.setattr("mediaman.web.routes.settings.api.shutil.disk_usage", broken)
    body = client.get("/api/settings/disk-usage?path=/media/movies").json()
    assert body["error"] == "fetch_failed"
    assert body["message"].endswith(".")


def test_a_secret_of_spaces_alone_never_replaces_the_stored_one(client, conn) -> None:
    assert client.put("/api/settings", json={"openai_api_key": "a-key"}).status_code == 200
    stored = conn.execute("SELECT value FROM settings WHERE key='openai_api_key'").fetchone()[0]
    assert client.put("/api/settings", json={"openai_api_key": "   "}).status_code == 422
    now = conn.execute("SELECT value FROM settings WHERE key='openai_api_key'").fetchone()[0]
    assert now == stored


def test_an_address_with_a_password_in_it_is_refused_for_that(client) -> None:
    resp = client.put("/api/settings", json={"base_url": "http://me:secret@192.168.1.5/"})
    assert resp.status_code == 400
    message = resp.json()["message"]
    assert "password" in message and "secret" not in message


def test_what_the_page_no_longer_shows_is_neither_answered_nor_lost(client, conn) -> None:
    insert_settings(conn, sonarr_url="http://sonarr.example.com", nzbget_username="reader")
    for key in ("radarr_api_key", "nzbget_password"):
        insert_settings(conn, **{key: "cipher"}, encrypted=1)

    assert client.put("/api/settings", json={"keep_free_gb": 9}).status_code == 200

    stored = client.get("/api/settings").json()
    gone = {"sonarr_url", "nzbget_username", "radarr_api_key", "nzbget_password"}
    assert not gone & stored.keys()
    kept = {row[0] for row in conn.execute("SELECT key FROM settings")}
    assert gone <= kept


def test_each_view_without_a_number_has_a_path_and_no_other_address_does(client, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")

    for path in (
        "files/new",
        "files/doubts",
        "files/turned",
        "files/paths",
        "files/choose",
        "libraries/paths",
        "libraries/choose",
        "libraries/not-taken",
        "downloading/nzbget",
        "downloading/indexer-new",
        "downloading/indexer-2",
        "files/library-2",
        "libraries/library-2",
        "downloading/library-movie",
        "downloading/library-tv",
        "downloading/library-anime",
    ):
        assert client.get(f"/settings/{path}").status_code == 200, path
    for path in (
        "files/nothing",
        "libraries/nothing",
        "downloading/new",
        "indexers/new",
    ):
        assert client.get(f"/settings/{path}").status_code == 404, path
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    assert client.get("/settings/libraries").status_code == 200
    assert client.get("/settings/libraries/paths").status_code == 404
    assert client.get("/settings/files/doubts").status_code == 404
    assert client.get("/settings/downloading/nzbget").status_code == 404


@pytest.mark.parametrize("section", ["downloading", *_ENGINE_SECTIONS])
def test_an_engine_section_s_address_is_there_only_while_the_engine_is_awake(
    client, monkeypatch, section
) -> None:
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    assert client.get(f"/settings/{section}").status_code == 404

    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    assert client.get(f"/settings/{section}").status_code == 200
