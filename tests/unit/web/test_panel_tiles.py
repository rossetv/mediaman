"""The tiles pane: what each role's tiles hold, all of it from what mediaman already has."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import mediaman
from mediaman.app import create_app
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.session_store import create_session
from mediaman.platform.db import set_connection
from mediaman.shared.audit import log_audit, security_event
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.history import SECURITY_EVENT_LABELS
from mediaman.web.routes.panes.tiles import _DEEDS, _due
from mediaman.web.routes.settings.testers import keep_answer, settings_mark
from tests.helpers.factories import insert_media_item, insert_settings


@pytest.fixture
def home(conn, monkeypatch, secret_key):
    """amy, an admin, and bob, a viewer, each with a TV and one thing done."""
    monkeypatch.setenv("MEDIAMAN_FINGERPRINT_MODE", "off")
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    set_connection(conn)
    app = create_app()
    app.state.config = SimpleNamespace(secret_key=secret_key)
    for name, role in (("amy", "admin"), ("bob", "viewer")):
        create_user(conn, name, "Correct-Horse-9-battery", enforce_policy=False, role=role)
        (user_id,) = conn.execute(
            "SELECT id FROM admin_users WHERE username = ?", (name,)
        ).fetchone()
        conn.execute(
            "INSERT INTO tvs (owner_id, kind, name, token_hash, created_at, last_seen_at)"
            " VALUES (?, 'page', ?, ?, '2026-12-01T12:00:00+00:00', '2026-12-01T12:00:00+00:00')",
            (user_id, f"{name}'s TV", f"tv-{name}"),
        )
        security_event(conn, event="passkey.added", actor=name, ip="192.0.2.1")
    conn.commit()

    def pane(who: str) -> str:
        client = TestClient(app)
        client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, who))
        got = client.get("/pane/tiles")
        assert got.status_code == 200
        return got.text

    return pane


def _tiles(html: str) -> list[str]:
    return re.findall(r'data-tile="(\w+)"', html)


def _line(html: str, tile: str) -> str:
    found = re.search(rf'data-tile="{tile}".*?<span class="bd-line">(.*?)</span>', html, re.S)
    assert found
    return found[1]


def test_an_admin_has_ten_tiles_and_a_viewer_four_of_their_own(home) -> None:
    admin, viewer = home("amy"), home("bob")
    assert _tiles(admin) == [
        "disk",
        "downloads",
        "libraries",
        "people",
        "activity",
        "ai",
        "email",
        "tvs",
        "connections",
        "profile",
    ]
    assert _tiles(viewer) == ["downloads", "activity", "tvs", "profile"]
    assert 'data-title="Settings"' in admin and 'data-title="You"' in viewer
    # What a viewer is sent says nothing of anybody else.
    assert "amy" not in viewer
    assert "amy" in admin and "bob" in admin
    assert _line(viewer, "tvs") == "1 paired" and _line(admin, "tvs") == "2 paired"
    assert "data-setup" not in viewer
    assert "amy, admin" in admin and "bob, viewer" in viewer


def test_what_is_not_set_up_is_said_in_the_tile_s_own_words(home) -> None:
    html = home("amy")
    assert _line(html, "ai") == "No key yet"
    assert _line(html, "email") == "Not set up"
    assert _line(html, "connections") == "Plex isn’t set up"
    assert "Nothing in them yet" in html


@pytest.mark.parametrize(
    ("spent", "line", "bad"),
    [
        (1.5, "$1.50 of $200", False),
        (170, "$170 of $200, near limit", True),
        (230, "$200 limit reached", True),
    ],
)
def test_the_ai_tile_says_when_the_month_s_money_runs_low(home, conn, spent, line, bad) -> None:
    insert_settings(conn, openai_api_key="sk-test")
    conn.execute(
        "INSERT INTO ai_usage (month, provider, calls, cost_usd) VALUES (?, 'openai', 1, ?)",
        (now_utc().strftime("%Y-%m"), spent),
    )
    conn.commit()
    html = home("amy")
    assert _line(html, "ai") == line
    assert bool(re.search(r'class="bd-quiet st-bad"[^>]*data-tile="ai"', html)) is bad


def test_email_says_when_the_next_one_goes_or_that_nobody_gets_it(home, conn) -> None:
    insert_settings(
        conn,
        mail_provider="smtp",
        smtp_host="mail.example.com",
        smtp_from_address="mediaman@example.com",
        base_url="http://mediaman.example.com",
        scan_day="mon",
        scan_time="09:00",
    )
    assert _line(home("amy"), "email") == "Turned off for everyone"
    conn.execute("UPDATE admin_users SET email = 'amy@example.com' WHERE username = 'amy'")
    conn.commit()
    assert re.fullmatch(r"Mon \d{1,2}\xa0\w{3}, 09:00", _line(home("amy"), "email"))


def test_plex_that_has_been_silent_is_said_without_being_asked(home, conn) -> None:
    insert_settings(conn, plex_url="http://plex.example.com:32400")
    assert _line(home("amy"), "connections") == "Everything answers"
    conn.execute(
        "INSERT INTO engine_meta (key, value) VALUES ('silent_since',"
        ' \'{"plex": "2026-12-01T12:00:00+00:00"}\')'
    )
    conn.commit()
    html = home("amy")
    assert _line(html, "connections") == "Plex isn’t answering"
    assert "data-plex-silent" in html


def test_a_mail_service_or_ai_that_fails_is_said_on_its_tile_and_on_connections(
    home, conn, secret_key
) -> None:
    insert_settings(
        conn,
        plex_url="http://plex.example.com:32400",
        mail_provider="mailgun",
        mailgun_domain="example.com",
        mailgun_api_key="key-test",
        mailgun_from_address="mediaman@example.com",
        openai_api_key="sk-test",
        base_url="http://mediaman.example.com",
    )
    for service, error in (("email", "auth_failed"), ("openai", "timeout")):
        mark = settings_mark(conn, service, secret_key)
        keep_answer(conn, service, {"ok": False, "error": error}, mark=mark)
    conn.commit()
    html = home("amy")
    assert _line(html, "email") == "Key refused"
    assert _line(html, "ai") == "Isn’t answering"
    assert _line(html, "connections") == "Mailgun refused the key"
    for tile in ("email", "ai"):
        assert re.search(rf'class="bd-quiet st-bad"[^>]*data-tile="{tile}"', html)


def test_what_is_due_for_a_check_is_what_is_set_up_and_not_asked_lately(
    conn, secret_key, monkeypatch
) -> None:
    insert_settings(conn, tmdb_read_token="t", omdb_api_key="k", openai_api_key="sk-test")
    assert _due(conn, secret_key) == ["tmdb", "omdb", "openai"]
    keep_answer(conn, "tmdb", {"ok": True}, mark=settings_mark(conn, "tmdb", secret_key))
    assert _due(conn, secret_key) == ["omdb", "openai"]


def test_activity_names_who_did_what_and_puts_those_who_did_one_thing_together(home) -> None:
    html = home("amy")
    assert re.search(r"<b>amy and bob</b><small>added a passkey</small>", html)
    assert re.search(r"<b>bob</b><small>added a passkey</small>", home("bob"))


def test_real_events_are_found_behind_any_number_of_routine_ones(home, conn) -> None:
    for _ in range(30):
        security_event(conn, event="login.success", actor="amy", ip="192.0.2.1")
        log_audit(conn, "_scan", "scan_completed", "")
    conn.commit()
    assert re.search(r"<b>amy and bob</b><small>added a passkey</small>", home("amy"))


def test_a_disk_event_on_the_tile_reads_no_library_folder(home, conn, monkeypatch) -> None:
    def read(_conn):
        raise AssertionError("a library folder was read")

    monkeypatch.setattr("mediaman.web.routes.history.library_disks", read)
    log_audit(conn, "disk:films", "evicted", "keep_free:films")
    log_audit(conn, "disk:films", "eviction_allowed", "allowed:1000", actor="amy")
    conn.commit()
    assert re.search(r"<b>amy</b><small>Daily limit raised</small>", home("amy"))


def test_the_setup_count_drops_as_steps_are_turned_away(home, conn) -> None:
    def left() -> int:
        return int(re.search(r'data-setup="(\d+)"', home("amy"))[1])

    before = left()
    insert_settings(conn, overview_hidden='["email", "address", "delete"]')
    assert before - left() == 3


def test_the_posters_are_of_the_latest_titles_one_to_a_show(home, conn) -> None:
    for n, show in enumerate(
        ("Copper Moon", "Copper Moon", "Paper Harbour", "Winter Atlas", "Old")
    ):
        insert_media_item(
            conn,
            id=f"m{n}",
            title=f"{show} {n}",
            show_title=show,
            show_rating_key=f"show-{show[:3]}",
            plex_rating_key=f"k{n}",
            added_at=f"2026-12-{20 - n:02d}T00:00:00+00:00",
        )
    conn.commit()
    html = home("amy")
    assert re.findall(r'data-v="poster-([\w-]+)"', html) == [
        "copper-moon",
        "paper-harbour",
        "winter-atlas",
    ]


def test_the_activity_tile_looks_up_no_posters(home, conn, monkeypatch) -> None:
    def looked(_conn):
        raise AssertionError("posters were looked up")

    monkeypatch.setattr("mediaman.web.routes._history_posters._library", looked)
    log_audit(conn, "7", "kept", "Kept 'Monsoon Hotel'", actor="amy")
    conn.commit()
    assert "Monsoon Hotel" in home("amy")


def test_activity_says_whom_a_thing_was_done_to(home, conn) -> None:
    for event, detail in (
        ("user.asking", {"target_username": "bob", "allowed": False}),
        ("tv.unpaired", {"device": "Living room", "user": "bob"}),
    ):
        security_event(conn, event=event, actor="amy", ip="192.0.2.1", detail=detail)
    conn.commit()
    html = home("amy")
    assert "<small>switched asking for titles off for bob</small>" in html
    assert "<small>took Living room off bob’s TVs</small>" in html


@pytest.mark.parametrize(
    ("event", "said", "untitled"),
    [
        ("tv.app.play", "played Copper Lane", "Played from a TV"),
        ("tv.app.request", "asked for Copper Lane", "Asked for from a TV"),
        ("mcp.play", "played Copper Lane on a TV via Claude", "Played on a TV via Claude"),
    ],
)
def test_activity_says_the_title_somebody_played_or_asked_for(home, conn, event, said, untitled):
    def line(who: str, detail: dict[str, object]) -> str:
        security_event(conn, event=event, actor="bob", ip="192.0.2.1", detail=detail)
        conn.commit()
        return home(who)

    assert f"<small>{untitled}</small>" in line("amy", {"device": "Den"})
    for who in ("amy", "bob"):
        assert f"<small>{said}</small>" in line(who, {"device": "Den", "title": "Copper Lane"})


def test_the_tile_and_the_activity_page_have_the_same_words_for_every_event() -> None:
    script = (Path(mediaman.__file__).parent / "web/static/js/history.js").read_text()
    table = script.split("var DEEDS = {", 1)[1].split("\n  };", 1)[0]
    assert dict(re.findall(r"'([\w.]+)': '([^']*)'", table)) == _DEEDS
    # A sign-in that failed is told with the name tried, in words of its own.
    assert set(SECURITY_EVENT_LABELS) - set(_DEEDS) == {"login.failed"}
