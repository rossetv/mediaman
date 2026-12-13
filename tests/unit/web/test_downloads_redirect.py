"""/downloads opens Downloading on Watch for every role once signed in, and what a viewer may
not see stays out of the API and of Watch."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import mediaman
from mediaman.db import set_connection
from mediaman.main import create_app
from mediaman.services.downloads import requested
from mediaman.services.downloads.strip import StripItem
from mediaman.web.auth.password_hash import create_user
from mediaman.web.auth.session_store import create_session
from mediaman.web.cookies import HOST_SESSION_COOKIE

_TEMPLATES = Path(mediaman.__file__).parent / "web" / "templates"

_STUCK = {
    "id": "radarr:Stuck Movie#603",
    "title": "Stuck Movie",
    "media_type": "movie",
    "kind": "movie",
    "state": "searching",
    "state_label": "Searching",
    "progress": 0,
    "abandon_visible": True,
    "stuck_seasons": [],
    "arr_id": 41,
    "arr_link": "http://radarr.internal:7878/movie/stuck-movie",
    "arr_source": "Radarr",
    "attention": "No release matched the quality profile",
    "attention_hint": "Check the quality profile in Radarr",
    "tmdb_id": 603,
    "queued_since": "2020-02-02T10:00:00+00:00",
}

# What only NZBGet holds is known by its release's name, which only an admin is told.
_NZB_ONLY = {
    "id": "Other.Film.2021.1080p.WEB-DL-GRP",
    "title": "Other Film",
    "media_type": "movie",
    "kind": "movie",
    "state": "downloading",
    "progress": 40,
}


def _payload(*_args, **_kwargs):
    return {
        "hero": None,
        "queue": [dict(_STUCK), dict(_NZB_ONLY)],
        "upcoming": [],
        "recent": [],
        "subtitle": "1 in progress",
        "unreachable": [],
        "refused": [],
        "outage": "",
        "downloads_set_up": {"movies": True, "shows": True},
    }


# Stuck Movie, Ember Coast and Salt Road.
_ASKED = (603, 11, 13)


@pytest.fixture
def signed_in(conn, monkeypatch, secret_key):
    """A client of the real app signed in as a person of the given role."""
    monkeypatch.setenv("MEDIAMAN_FINGERPRINT_MODE", "off")
    set_connection(conn)
    app = create_app()
    app.state.config = SimpleNamespace(secret_key=secret_key)

    def _make(role: str, *, must_change: bool = False) -> TestClient:
        create_user(
            conn,
            "person",
            "Correct-Horse-9-battery",
            enforce_policy=False,
            role=role,
            must_change_password=must_change,
        )
        # A viewer is told of their own downloads alone: these are theirs.
        for tmdb_id in _ASKED:
            requested.record(conn, "person", "movie", tmdb_id, datetime(2026, 11, 30, tzinfo=UTC))
        client = TestClient(app)
        client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "person"))
        return client

    return _make


@pytest.mark.parametrize("role", ["admin", "viewer"])
def test_the_downloads_address_opens_downloading_on_watch_for_every_role(signed_in, role):
    resp = signed_in(role).get("/downloads", follow_redirects=False)

    assert resp.status_code == 200
    assert 'class="dl-noscript"' in resp.text


def test_the_downloads_address_signed_out_goes_to_sign_in_and_back(conn):
    set_connection(conn)

    resp = TestClient(create_app()).get("/downloads", follow_redirects=False)

    assert resp.headers["location"] == "/login?next=%2Fdownloads"


def test_a_person_who_must_change_their_password_is_sent_there_before_downloading(signed_in):
    resp = signed_in("admin", must_change=True).get("/downloads", follow_redirects=False)

    assert resp.headers["location"] == "/force-password-change"


@pytest.mark.parametrize("path", ["/downloads", "/api/downloads"])
def test_the_viewer_guard_still_lets_a_viewer_reach_downloads(guarded_app, conn, path):
    app, reached = guarded_app
    create_user(conn, "v", "password1234", enforce_policy=False, role="viewer")
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "v"))

    client.get(path, follow_redirects=False)

    assert reached == [("GET", path, "viewer")]


def test_a_viewer_is_told_nothing_an_admin_alone_uses_by_the_downloads_api(signed_in):
    with patch("mediaman.web.routes.downloads.build_downloads_response", side_effect=_payload):
        page = signed_in("viewer").get("/api/downloads").json()

    item = page["queue"][0]
    assert item["title"] == "Stuck Movie"
    assert not item.get("attention") and not item.get("attention_hint")
    assert not item.get("arr_link") and not item.get("arr_id")
    assert not item.get("abandon_visible")
    # nor anybody else's download, which only NZBGet holds
    assert "Other Film" not in str(page)
    assert "WEB-DL" not in str(page) and "radarr.internal" not in str(page)


def test_an_admin_is_told_what_to_act_on_by_the_downloads_api(signed_in):
    with patch("mediaman.web.routes.downloads.build_downloads_response", side_effect=_payload):
        item = signed_in("admin").get("/api/downloads").json()["queue"][0]

    assert item["arr_link"] and item["arr_id"] == 41 and item["abandon_visible"]
    assert item["attention"]


@pytest.mark.parametrize("role", ["admin", "viewer"])
def test_watch_carries_the_abandon_dialog_and_its_script_for_an_admin_alone(signed_in, role):
    html = signed_in(role).get("/").text

    assert ('id="abandon-modal"' in html) is (role == "admin")
    assert ("/static/js/dl-abandon.js" in html) is (role == "admin")


@pytest.mark.parametrize("path", ["/pair", "/no/such/page"])
@pytest.mark.parametrize("role", ["admin", "viewer"])
def test_the_abandon_dialog_and_its_script_come_with_the_panel_on_every_page(signed_in, role, path):
    html = signed_in(role).get(path, headers={"Accept": "text/html"}).text

    assert 'id="dl-pop"' in html
    assert ('id="abandon-modal"' in html) is (role == "admin")
    assert ("/static/js/dl-abandon.js" in html) is (role == "admin")


def test_an_admins_watch_page_keeps_each_id_once(signed_in):
    html = signed_in("admin").get("/").text

    ids = re.findall(r'\sid="([^"]+)"', html)
    assert [i for i in set(ids) if ids.count(i) > 1] == []


def test_a_strip_card_opens_downloading_on_watch_unless_it_knows_its_title():
    assert (
        StripItem(key="radarr:1", title="Film", kind="movie", state="downloading").href
        == "/downloads"
    )


def test_the_noscript_link_opens_downloading_on_watch():
    nav = (_TEMPLATES / "_nav.html").read_text()

    assert '<noscript><a class="nav-noscript" href="/?dl=1">' in nav


@pytest.mark.parametrize("path", ["/", "/downloads"])
def test_the_content_security_policy_is_the_same_on_watch_and_the_old_address(conn, path):
    set_connection(conn)
    csp = (
        TestClient(create_app())
        .get(path, follow_redirects=False)
        .headers["Content-Security-Policy"]
    )

    assert re.sub(r"'nonce-[^']+'", "N", csp) == (
        "script-src 'self' N; style-src 'self' N; style-src-attr 'unsafe-inline'; "
        "default-src 'self'; img-src 'self' data: blob: https://i.ytimg.com "
        "https://www.gravatar.com; connect-src 'self'; media-src 'self' blob:; "
        "frame-src https://www.youtube-nocookie.com; frame-ancestors 'none'; "
        "object-src 'none'; base-uri 'self'; form-action 'self'"
    )


def test_settings_sends_an_admin_to_abandon_under_downloading_on_watch():
    cleanup = (_TEMPLATES / "settings" / "_sec_cleanup.html").read_text()

    assert "Abandon button under Downloading on Watch" in cleanup
    assert "Downloads page" not in cleanup


@pytest.fixture
def downloading(monkeypatch):
    """Radarr set up, and a shared strip answer, fresh, of one film downloading and two titles
    coming soon."""
    from mediaman.services.downloads import strip

    monkeypatch.setattr(
        "mediaman.web.routes.watch.pages.can_download",
        lambda *_a: {"movie": True, "show": False},
    )
    strip.shared.clear()
    film = StripItem(
        key="radarr:1", title="Ember Coast", kind="movie", state="downloading", tmdb_id=11
    )
    strip.shared.get(lambda _before: strip.Strip((replace(film, percent=40),), soon=2))
    yield
    strip.shared.clear()


def _noscript_downloads(html: str) -> str:
    found = re.search(r'<noscript><section class="dl-noscript".*?</noscript>', html, re.S)
    return found.group(0) if found else ""


def test_downloading_on_watch_lists_the_downloads_without_javascript(signed_in, downloading):
    shown = _noscript_downloads(signed_in("viewer").get("/?dl=1").text)

    assert "Ember Coast" in shown and "40%" in shown
    assert "coming soon" not in shown


def test_downloading_on_watch_tells_an_admin_of_every_title_coming_soon(signed_in, downloading):
    assert "2 coming soon" in _noscript_downloads(signed_in("admin").get("/?dl=1").text)


def test_watch_lists_the_downloads_without_javascript_only_when_downloading_is_asked_for(
    signed_in, downloading
):
    assert _noscript_downloads(signed_in("viewer").get("/").text) == ""


@pytest.fixture
def asked(monkeypatch):
    """Every time the download services are asked; each ask answers with nothing."""
    from mediaman.services.downloads import strip

    calls: list[object] = []
    monkeypatch.setattr(
        "mediaman.web.routes.downloads_strip._make",
        lambda *a: calls.append(a) or strip.Strip(),
    )
    return calls


def test_downloading_without_javascript_never_asks_the_services_when_nothing_is_known(
    signed_in, downloading, asked
):
    from mediaman.services.downloads import strip

    strip.shared.clear()

    shown = _noscript_downloads(signed_in("viewer").get("/?dl=1").text)

    assert asked == []
    assert "available right now" in shown


def test_downloading_without_javascript_lists_the_last_answer_past_its_time_without_asking(
    signed_in, downloading, asked, monkeypatch
):
    from mediaman.services.downloads import strip

    clock = [1000.0]
    held = strip.Shared(clock=lambda: clock[0])
    film = StripItem(key="radarr:3", title="Salt Road", kind="movie", state="queued", tmdb_id=13)
    held.get(lambda _before: strip.Strip((film,)))
    clock[0] += strip.HOLD_S + 1  # past its time, not yet stale
    monkeypatch.setattr(strip, "shared", held)

    shown = _noscript_downloads(signed_in("viewer").get("/?dl=1").text)

    assert asked == []
    assert "Salt Road" in shown


def _held_answer(monkeypatch, age_s, outage=""):
    from mediaman.services.downloads import strip

    clock = [1000.0]
    held = strip.Shared(clock=lambda: clock[0])
    film = StripItem(key="radarr:3", title="Salt Road", kind="movie", state="queued", tmdb_id=13)
    held.get(lambda _before: strip.Strip((film,), outage=outage))
    clock[0] += age_s
    monkeypatch.setattr(strip, "shared", held)


def test_downloading_without_javascript_lists_a_stale_answer_and_says_how_old_it_is(
    signed_in, downloading, asked, monkeypatch
):
    _held_answer(monkeypatch, 12 * 60)

    shown = _noscript_downloads(signed_in("viewer").get("/?dl=1").text)

    assert asked == []
    assert "Salt Road" in shown and "As of 12 min ago" in shown
    assert "available right now" not in shown


def test_a_stale_answer_without_javascript_never_says_downloads_cannot_be_checked(
    signed_in, downloading, asked, monkeypatch
):
    _held_answer(monkeypatch, 12 * 60)

    shown = _noscript_downloads(signed_in("viewer").get("/?dl=1").text)

    assert "As of 12 min ago" in shown
    assert "check downloads" not in shown


def test_a_stale_answer_never_seeds_the_scripted_row_but_holds_its_room(
    signed_in, downloading, asked, monkeypatch
):
    """Old only because nobody asked lately: the row must not open on titles that may be long
    gone, nor say that downloads cannot be checked, before its first answer; but its room is
    kept, so a download still there does not push the rows under it down at the first poll."""
    import json

    _held_answer(monkeypatch, 12 * 60)

    html = signed_in("viewer").get("/").text
    seed = json.loads(re.search(r'id="watch-page-data">(.*?)</script>', html, re.S)[1])

    assert seed["downloading"] is None
    assert html.count("dlx-skel__card") == 1


def test_a_long_old_answer_holds_no_room_for_the_scripted_row(
    signed_in, downloading, asked, monkeypatch
):
    """Hours old, the downloads it names have likely finished: reserving their room would only
    collapse at the first poll."""
    import json

    _held_answer(monkeypatch, 2 * 60 * 60)

    html = signed_in("viewer").get("/").text
    seed = json.loads(re.search(r'id="watch-page-data">(.*?)</script>', html, re.S)[1])

    assert seed["downloading"] is None
    assert html.count("dlx-skel__card") == 0


def test_a_recent_answer_holds_its_room_without_seeding_the_scripted_row(
    signed_in, downloading, asked, monkeypatch
):
    import json

    _held_answer(monkeypatch, 5 * 60)

    html = signed_in("viewer").get("/").text
    seed = json.loads(re.search(r'id="watch-page-data">(.*?)</script>', html, re.S)[1])

    assert seed["downloading"] is None
    assert html.count("dlx-skel__card") == 1


def test_a_stale_answer_without_javascript_still_says_a_check_that_failed(
    signed_in, downloading, asked, monkeypatch
):
    _held_answer(monkeypatch, 12 * 60, outage="Radarr isn’t answering.")

    shown = _noscript_downloads(signed_in("admin").get("/?dl=1").text)

    assert "As of 12 min ago" in shown and "Radarr isn’t answering." in shown


def test_downloading_without_javascript_says_no_age_for_a_fresh_answer(
    signed_in, downloading, asked
):
    shown = _noscript_downloads(signed_in("viewer").get("/?dl=1").text)

    assert "Ember Coast" in shown and "As of" not in shown


def test_an_outage_with_nothing_listed_never_says_nothing_is_downloading(signed_in, downloading):
    from mediaman.services.downloads import strip

    strip.shared.clear()
    strip.shared.get(lambda _before: strip.Strip((), outage="Radarr isn’t answering."))

    shown = _noscript_downloads(signed_in("viewer").get("/?dl=1").text)

    assert "available" in shown  # a viewer is told only that downloads are not available
    assert "Nothing downloading" not in shown
