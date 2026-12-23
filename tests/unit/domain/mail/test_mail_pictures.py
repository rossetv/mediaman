"""The ready mail's and the newsletter picks' TMDB pictures come from this site's signed address
when the site address is known, and stay as they are when it is not; no other host's are shown."""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest

from mediaman.domain.downloads import _notification_email
from mediaman.domain.engine import current
from mediaman.domain.engine.api import Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.mail.newsletter.summary import load_own_picks
from mediaman.platform.crypto import validate_tmdb_image_token
from tests.helpers.factories import (
    insert_admin_user,
    insert_download_notification,
    insert_settings,
    insert_suggestion,
    insert_user_pick,
)

SITE = "https://media.example"
POSTER = "https://image.tmdb.org/t/p/w300/p.jpg"
DAY = 86400


def _pictures(html: str) -> set[str]:
    """The posters a mail shows: every picture but the site's own mark."""
    return {src for src in re.findall(r'<img[^>]* src="([^"]*)"', html) if "/static/" not in src}


@pytest.fixture(autouse=True)
def _no_band(monkeypatch):
    """The colour behind a poster is worked out from the picture, which is not to be fetched."""
    monkeypatch.setattr(_notification_email, "tmdb_band", lambda size, name: "#1d1d1f")


def _lasts_days(url: str, secret_key: str) -> float:
    payload = validate_tmdb_image_token(url.partition("?sig=")[2], secret_key)
    assert payload is not None
    return (payload["exp"] - time.time()) / DAY


def _own_pick(conn, poster_url: str = POSTER) -> None:
    insert_admin_user(conn, username="amy", role="viewer")
    with conn:
        conn.execute("UPDATE admin_users SET email = 'amy@example.com' WHERE username = 'amy'")
    insert_user_pick(conn, "amy", title="Dune", tmdb_id=42, poster_url=poster_url)


def _own_picks(conn, secret_key, site: str) -> list:
    now = datetime.now(UTC)
    return load_own_picks(conn, ["amy@example.com"], now, base_url=site, secret_key=secret_key)[
        "amy@example.com"
    ]


@pytest.mark.parametrize("site", ["", "javascript:alert(1)", "media.example"])
def test_with_no_usable_site_address_a_pick_s_poster_is_the_stored_one(conn, secret_key, site):
    _own_pick(conn)

    (pick,) = _own_picks(conn, secret_key, site)

    assert pick["poster_url"] == POSTER


def test_an_own_pick_s_poster_comes_from_this_site(conn, secret_key):
    _own_pick(conn)

    (pick,) = _own_picks(conn, secret_key, SITE)

    assert (pick["poster_url"] or "").startswith(f"{SITE}/api/img/tmdb/w342/p.jpg?sig=")
    assert 180 <= _lasts_days(pick["poster_url"], secret_key) <= 181


def _mail_settings(conn, **extra):
    insert_settings(
        conn,
        mailgun_domain="mg.example.com",
        mailgun_api_key="key-test",
        mailgun_from_address="media@example.com",
        **extra,
    )


@pytest.mark.parametrize(("site", "signed"), [(SITE, True), ("", False)])
def test_the_ready_mail_sent_has_this_site_s_poster_when_its_address_is_set(
    conn, secret_key, monkeypatch, site, signed
):
    from mediaman.domain.downloads.notifications import check_download_notifications

    _mail_settings(conn, **({"base_url": site} if site else {}))
    insert_suggestion(conn, title="Dune", tmdb_id=42, poster_url=POSTER)
    insert_download_notification(
        conn, email="u@example.com", title="Dune", media_type="movie", tmdb_id=42
    )
    engine = FakeEngine(now=datetime.now(UTC))
    key = TitleKey("movie", 42)
    engine.know_movie(42, "Dune", year=2021)
    engine.add_title(key)
    engine.offer(Release(key, "g", 1, "Indexer A", "Dune.1080p", "1080p", 1000, 1))
    engine.run_searches()
    engine.finish(engine.queue()[0].ref)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])
    mailgun = MagicMock()
    monkeypatch.setattr("mediaman.domain.mail.mailgun.MailgunClient", lambda *a, **k: mailgun)

    check_download_notifications(conn, secret_key)

    (picture,) = _pictures(mailgun.send.call_args.kwargs["html"])
    if signed:
        assert picture.startswith(f"{SITE}/api/img/tmdb/w500/p.jpg?sig=")
        assert 180 <= _lasts_days(picture, secret_key) <= 181
    else:
        assert picture == "https://image.tmdb.org/t/p/w500/p.jpg"


def test_the_newsletter_sent_has_this_site_s_pick_posters(conn, secret_key):
    from mediaman.domain.mail.newsletter import send_newsletter

    _mail_settings(conn, base_url=SITE)
    _own_pick(conn, "https://image.tmdb.org/t/p/w300/own.jpg")
    mailgun = MagicMock()
    with patch("mediaman.domain.mail.mailgun.MailgunClient", return_value=mailgun):
        send_newsletter(conn, secret_key)

    html = mailgun.send.call_args.kwargs["html"]
    posters = {p.split("?")[0] for p in _pictures(html)}
    assert f"{SITE}/api/img/tmdb/w342/own.jpg" in posters
    assert "image.tmdb.org" not in html


def test_a_pick_s_poster_on_another_host_is_not_put_in_the_newsletter(conn, secret_key):
    _own_pick(conn, "https://artworks.thetvdb.com/p.jpg")

    for site in (SITE, ""):
        (pick,) = _own_picks(conn, secret_key, site)
        assert pick["poster_url"] == ""


@pytest.mark.parametrize(
    "stored",
    [
        "/api/watch/img/tmdb/w500/own.jpg",
        "/api/img/tmdb/w342/own.jpg",
        "/own.jpg",
        "https://image.tmdb.org/t/p/w300/own.jpg",
    ],
)
def test_a_pick_s_poster_in_any_form_the_app_stores_is_signed_for_the_mail(
    conn, secret_key, stored
):
    _own_pick(conn, stored)

    (pick,) = _own_picks(conn, secret_key, SITE)

    assert pick["poster_url"].startswith(f"{SITE}/api/img/tmdb/w342/own.jpg?sig=")


@pytest.mark.parametrize(
    "stored",
    [
        "https://evil.example/api/watch/img/tmdb/w500/own.jpg",
        "/api/watch/img/tmdb/w500/../own.jpg",
        "/api/watch/img/tmdb/w500/own.jpg?sig=x",
        "/api/watch/img/tmdb/w500/sub/own.jpg",
        "/api/other/img/tmdb/w500/own.jpg",
        "//evil.example/own.jpg",
    ],
)
def test_a_pick_s_poster_that_is_no_tmdb_file_is_still_refused(conn, secret_key, stored):
    _own_pick(conn, stored)

    for site in (SITE, ""):
        (pick,) = _own_picks(conn, secret_key, site)
        assert pick["poster_url"] == ""


def test_picks_with_a_poster_are_drawn_before_any_that_would_show_a_grey_tile(conn, secret_key):
    insert_admin_user(conn, username="amy", role="viewer")
    with conn:
        conn.execute("UPDATE admin_users SET email = 'amy@example.com' WHERE username = 'amy'")
    insert_settings(conn, ai_picks_per_person="6")
    stored = [("Bare", ""), ("Foreign", "https://artworks.thetvdb.com/p.jpg")]
    stored += [(f"P{n}", POSTER) for n in range(6)]
    for n, (title, poster) in enumerate(stored, start=1):
        insert_user_pick(conn, "amy", title=title, tmdb_id=n, poster_url=poster)

    picks = _own_picks(conn, secret_key, SITE)

    assert [p["title"] for p in picks] == [f"P{n}" for n in range(6)]


def test_a_pick_with_no_poster_still_fills_a_place_no_other_pick_can(conn, secret_key):
    insert_admin_user(conn, username="amy", role="viewer")
    with conn:
        conn.execute("UPDATE admin_users SET email = 'amy@example.com' WHERE username = 'amy'")
    insert_settings(conn, ai_picks_per_person="6")
    for n, (title, poster) in enumerate([("Bare", ""), ("A", POSTER)], start=1):
        insert_user_pick(conn, "amy", title=title, tmdb_id=n, poster_url=poster)

    picks = _own_picks(conn, secret_key, SITE)

    assert [p["title"] for p in picks] == ["A", "Bare"]
