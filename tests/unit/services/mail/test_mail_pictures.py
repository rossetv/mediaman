"""The ready mail's and the newsletter picks' TMDB pictures come from this site's signed address
when the site address is known, and stay as they are when it is not; no other host's are shown."""

from __future__ import annotations

import re
import struct
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from mediaman.app_factory import _STATIC_DIR, create_app
from mediaman.crypto import validate_tmdb_image_token
from mediaman.db import set_connection
from mediaman.services.downloads._notification_claims import ClaimedNotificationRow
from mediaman.services.downloads._notification_email import (
    SuggestionsMeta,
    build_email_payload,
    get_notification_template,
)
from mediaman.services.mail.newsletter.summary import _load_recommendations, load_own_picks
from tests.helpers.factories import (
    insert_admin_user,
    insert_download_notification,
    insert_settings,
    insert_suggestion,
    insert_user_pick,
)

SITE = "https://media.example"
POSTER = "https://image.tmdb.org/t/p/w300/p.jpg"
WIDE = "https://image.tmdb.org/t/p/w1280/wide.jpg"
DAY = 86400


def _ready_mail(
    secret_key: str,
    base_url: str,
    poster: str = POSTER,
    wide: str = WIDE,
    movie=None,
    ratings: tuple[str, str, str] = ("", "", ""),
) -> str:
    row = ClaimedNotificationRow(
        id=1,
        email="u@example.com",
        title="Dune",
        media_type="movie",
        tmdb_id=42,
        tvdb_id=None,
        service="radarr",
        claimed_at="",
    )
    meta = SuggestionsMeta(
        tmdb_id=42,
        year="2021",
        runtime="",
        director="",
        description="",
        rating=ratings[0],
        imdb_rating=ratings[1],
        rt_rating=ratings[2],
        poster_url=poster,
        backdrop_url=wide,
    )
    _subject, html = build_email_payload(
        row,
        movie,
        {42: meta} if poster else {},
        get_notification_template(),
        base_url,
        secret_key,
    )
    return html


def _pictures(html: str) -> set[str]:
    return set(re.findall(r'<img class="pic" src="([^"]*)"', html))


def _lasts_days(url: str, secret_key: str) -> float:
    payload = validate_tmdb_image_token(url.partition("?sig=")[2], secret_key)
    assert payload is not None
    return (payload["exp"] - time.time()) / DAY


@pytest.mark.parametrize(
    ("wide", "shown"), [(WIDE, "/api/img/tmdb/w1280/wide.jpg"), ("", "/api/img/tmdb/w500/p.jpg")]
)
def test_the_ready_mail_takes_tmdbs_pictures_from_this_site(secret_key, wide, shown):
    html = _ready_mail(secret_key, SITE, wide=wide)

    pictures = _pictures(html)
    assert {p.split("?")[0] for p in pictures} == {SITE + shown}
    assert "image.tmdb.org" not in html
    assert all(180 <= _lasts_days(p, secret_key) <= 181 for p in pictures)


@pytest.mark.parametrize(
    ("wide", "shown"), [(WIDE, WIDE), ("", "https://image.tmdb.org/t/p/w500/p.jpg")]
)
def test_with_no_site_address_the_ready_mail_s_pictures_are_tmdbs(secret_key, wide, shown):
    assert _pictures(_ready_mail(secret_key, "", wide=wide)) == {shown}


@pytest.mark.parametrize(
    ("base_url", "shown"), [(SITE + "/", True), ("", False), ("ftp://x", False)]
)
def test_the_ready_mail_heads_with_the_name_from_this_site_when_it_has_one(
    secret_key, base_url, shown
):
    html = _ready_mail(secret_key, base_url)

    assert (f'src="{SITE}/static/mail/wordmark.png"' in html) is shown
    assert ("/static/mail/" in html) is shown


def test_a_poster_radarr_names_on_another_host_is_not_put_in_the_mail(secret_key):
    remote = "https://mediacover.radarr.video/p.jpg"
    movie = {"images": [{"coverType": "poster", "remoteUrl": remote}]}

    html = _ready_mail(secret_key, SITE, poster="", wide="", movie=movie)

    assert _pictures(html) == set()
    assert "mediacover.radarr.video" not in html


@pytest.fixture
def shared_pick(conn):
    insert_suggestion(conn, title="Dune", tmdb_id=42, poster_url=POSTER, batch_id="2026-11-20")


def test_a_shared_pick_s_poster_comes_from_this_site(conn, secret_key, shared_pick):
    (pick,) = _load_recommendations(conn, base_url=SITE, secret_key=secret_key)

    assert pick["poster_url"]
    assert pick["poster_url"].startswith(f"{SITE}/api/img/tmdb/w342/p.jpg?sig=")
    assert 180 <= _lasts_days(pick["poster_url"], secret_key) <= 181


@pytest.mark.parametrize("site", ["", "javascript:alert(1)", "media.example"])
def test_with_no_usable_site_address_a_pick_s_poster_is_the_stored_one(
    conn, secret_key, shared_pick, site
):
    (pick,) = _load_recommendations(conn, base_url=site, secret_key=secret_key)

    assert pick["poster_url"] == POSTER


def test_an_own_pick_s_poster_comes_from_this_site(conn, secret_key):
    insert_admin_user(conn, username="amy", role="viewer")
    with conn:
        conn.execute("UPDATE admin_users SET email = 'amy@example.com' WHERE username = 'amy'")
    insert_user_pick(conn, "amy", title="Dune", tmdb_id=42, poster_url=POSTER)
    now = datetime.now(UTC)

    picks = load_own_picks(conn, ["amy@example.com"], now, base_url=SITE, secret_key=secret_key)

    (pick,) = picks["amy@example.com"]
    assert (pick["poster_url"] or "").startswith(f"{SITE}/api/img/tmdb/w342/p.jpg?sig=")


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
    from mediaman.services.downloads.notifications import check_download_notifications

    _mail_settings(conn, **({"base_url": site} if site else {}))
    insert_suggestion(conn, title="Dune", tmdb_id=42, poster_url=POSTER)
    insert_download_notification(
        conn, email="u@example.com", title="Dune", media_type="movie", tmdb_id=42
    )
    movie = {"tmdbId": 42, "title": "Dune", "hasFile": True, "monitored": True}
    radarr = MagicMock(**{"get_movies.return_value": [movie]})
    radarr.get_movie_by_tmdb.return_value = movie
    monkeypatch.setattr("mediaman.services.arr.build.build_radarr_from_db", lambda *a: radarr)
    monkeypatch.setattr("mediaman.services.arr.build.build_sonarr_from_db", lambda *a: None)
    mailgun = MagicMock()
    monkeypatch.setattr("mediaman.services.mail.mailgun.MailgunClient", lambda *a, **k: mailgun)

    check_download_notifications(conn, secret_key)

    (picture,) = _pictures(mailgun.send.call_args.kwargs["html"])
    if signed:
        assert picture.startswith(f"{SITE}/api/img/tmdb/w500/p.jpg?sig=")
        assert 180 <= _lasts_days(picture, secret_key) <= 181
    else:
        assert picture == "https://image.tmdb.org/t/p/w500/p.jpg"


def test_the_newsletter_sent_has_this_site_s_pick_posters(conn, secret_key):
    from mediaman.services.mail.newsletter import send_newsletter

    _mail_settings(conn, base_url=SITE)
    insert_admin_user(conn, username="amy", role="viewer")
    with conn:
        conn.execute("UPDATE admin_users SET email = 'amy@example.com' WHERE username = 'amy'")
    insert_suggestion(
        conn,
        title="Dune",
        tmdb_id=42,
        poster_url=POSTER,
        batch_id=datetime.now(UTC).strftime("%Y-%m-%d"),
    )
    insert_user_pick(
        conn,
        "amy",
        title="Arrival",
        tmdb_id=43,
        poster_url="https://image.tmdb.org/t/p/w300/own.jpg",
    )
    mailgun = MagicMock()
    disk = {"total_bytes": 10 << 40, "used_bytes": 5 << 40, "free_bytes": 5 << 40}
    with (
        patch("mediaman.services.mail.mailgun.MailgunClient", return_value=mailgun),
        patch("mediaman.services.infra.get_aggregate_disk_usage", return_value=disk),
        patch("mediaman.services.arr.build.build_radarr_from_db", return_value=None),
        patch("mediaman.services.arr.build.build_sonarr_from_db", return_value=None),
    ):
        send_newsletter(conn, secret_key)

    html = mailgun.send.call_args.kwargs["html"]
    posters = {p.split("?")[0] for p in _pictures(html)}
    assert {f"{SITE}/api/img/tmdb/w342/p.jpg", f"{SITE}/api/img/tmdb/w342/own.jpg"} <= posters
    assert "image.tmdb.org" not in html


def test_a_pick_s_poster_on_another_host_is_not_put_in_the_newsletter(conn, secret_key):
    insert_suggestion(
        conn,
        title="Dune",
        tmdb_id=42,
        poster_url="https://artworks.thetvdb.com/p.jpg",
        batch_id="2026-11-20",
    )

    for site in (SITE, ""):
        (pick,) = _load_recommendations(conn, base_url=site, secret_key=secret_key)
        assert pick["poster_url"] == ""


def _rating_chips(html: str) -> list[tuple[str, str, str]]:
    """Each rating chip's picture (its address and the words it stands for) and its number."""
    return re.findall(
        r'<span class="chip"[^>]*><img src="([^"]*)" alt="([^"]*)"[^>]*>([^<]*)<', html
    )


@pytest.mark.parametrize(
    ("ratings", "chips"),
    [
        (
            ("6.4", "6.6", "91%"),
            [("rating-star", "IMDb", "6.6"), ("rating-tomato", "Rotten Tomatoes", "91%")],
        ),
        (
            ("6.4", "", "38%"),
            [("rating-star", "TMDB", "6.4"), ("rating-splat", "Rotten Tomatoes", "38%")],
        ),
    ],
)
def test_the_ready_mail_s_ratings_are_icons_from_this_site_that_read_right_with_images_off(
    secret_key, ratings, chips
):
    html = _ready_mail(secret_key, SITE, ratings=ratings)

    assert [(src, alt, number) for src, alt, number in _rating_chips(html)] == [
        (f"{SITE}/static/mail/{name}.png", alt, number) for name, alt, number in chips
    ]
    for tag in re.findall(r'<img src="[^"]*/static/mail/rating-[^>]*>', html):
        assert 'width="16"' in tag and 'height="16"' in tag
    assert "IMDb 6.6" not in html and "Rotten Tomatoes 91%" not in html


def test_each_rating_icon_is_a_png_at_twice_the_size_it_is_shown(secret_key):
    html = _ready_mail(secret_key, SITE, ratings=("6.4", "6.6", "91%"))
    html += _ready_mail(secret_key, SITE, ratings=("6.4", "6.6", "38%"))
    shown = {src.rpartition("/static/")[2] for src, _alt, _n in _rating_chips(html)}

    assert len(shown) == 3
    for name in shown:
        png = (_STATIC_DIR / name).read_bytes()
        assert png[:8] == b"\x89PNG\r\n\x1a\n"
        assert struct.unpack(">II", png[16:24]) == (32, 32)


def test_with_no_site_address_the_ready_mail_names_its_ratings_in_words(secret_key):
    html = _ready_mail(secret_key, "", ratings=("6.4", "6.6", "91%"))

    assert "/static/mail/" not in html
    assert "&#9733; 6.6" in html
    assert "6.4" not in html and "IMDb" not in html
    assert "Rotten Tomatoes 91%" in html


def test_with_no_site_address_the_star_falls_back_to_tmdb_when_imdb_has_none(secret_key):
    html = _ready_mail(secret_key, "", ratings=("6.4", "", "91%"))

    assert "6.4" in html and "IMDb" not in html


def test_the_rating_icons_are_served_to_a_mail_reader_with_no_session(conn, secret_key):
    set_connection(conn)
    app = create_app()
    app.state.config = SimpleNamespace(secret_key=secret_key)
    app.state.db = conn
    client = TestClient(app)

    for name in ("rating-star.png", "rating-tomato.png", "rating-splat.png"):
        answer = client.get(f"/static/mail/{name}")
        assert answer.status_code == 200, name
        assert answer.headers["content-type"] == "image/png"
