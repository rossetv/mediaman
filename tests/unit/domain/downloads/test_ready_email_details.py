"""A ready mail for a title that was never a pick takes its details from TMDB; without them it
still goes out, with fewer blocks."""

from __future__ import annotations

from datetime import UTC, date, datetime
from unittest.mock import MagicMock

import pytest
import requests

from mediaman.domain.downloads._notification_claims import ClaimedNotificationRow
from mediaman.domain.downloads._notification_email import (
    SuggestionsMeta,
    build_email_payload,
    get_notification_template,
)
from mediaman.domain.engine import current
from mediaman.domain.engine.api import EpisodeRef, Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.platform.db import init_db
from tests.helpers.factories import insert_download_notification, insert_settings

SECRET = "s" * 64
SITE = "https://mm.example"
TOKEN = "tmdb-read-token-secret"

ALONE = {
    "name": "Alone",
    "first_air_date": "2015-06-18",
    "overview": "Survivalists are dropped in the wild with no one but themselves.",
    "poster_path": "/alonePoster.jpg",
    "backdrop_path": "/aloneWide.jpg",
    "vote_average": 7.4,
    "vote_count": 300,
    "episode_run_time": [44],
    "created_by": [{"id": 1, "name": "Shaw Daly"}],
    "number_of_seasons": 11,
}


@pytest.fixture
def conn(tmp_path):
    db = init_db(str(tmp_path / "mm.db"))
    insert_settings(db, tmdb_read_token=TOKEN)
    return db


@pytest.fixture
def tmdb(monkeypatch):
    """TMDB's details answer, as the test sets it; never the real TMDB."""
    fake = MagicMock(return_value=ALONE)
    monkeypatch.setattr(TmdbClient, "details_or_raise", lambda self, kind, tid: fake(kind, tid))
    return fake


def _row(**fields):
    values = {
        "id": 1,
        "email": "u@x",
        "title": "Alone",
        "media_type": "tv",
        "tmdb_id": 5,
        "tvdb_id": 9,
        "service": "sonarr",
        "claimed_at": "",
        "season_number": None,
    }
    return ClaimedNotificationRow(**(values | fields))


def _html(conn, row=None, *, picks=None):
    return build_email_payload(
        row or _row(),
        picks or {},
        get_notification_template(),
        SITE,
        SECRET,
        conn=conn,
    )[1]


def test_a_show_never_picked_takes_its_pictures_year_and_words_from_tmdb(conn, tmdb):
    html = _html(conn)

    assert "/api/img/tmdb/w1280/aloneWide.jpg?sig=" in html
    assert "2015" in html
    assert ALONE["overview"] in html
    assert "Shaw Daly" in html
    assert "7.4" in html
    tmdb.assert_called_once_with("tv", 5)


def test_a_show_with_no_wide_picture_shows_tmdbs_poster(conn, tmdb):
    tmdb.return_value = ALONE | {"backdrop_path": None}

    html = _html(conn)

    assert "/api/img/tmdb/w500/alonePoster.jpg?sig=" in html


def test_with_tmdb_failing_the_mail_still_has_its_title(conn, tmdb):
    tmdb.side_effect = requests.Timeout("slow")

    html = _html(conn)

    assert "Alone" in html and "Ready to watch" in html
    assert '<img class="pic"' not in html
    assert "/show/alone-tmdb5" in html


def test_with_tmdb_answering_garbage_the_mail_still_goes_out(conn, tmdb):
    tmdb.side_effect = RuntimeError("unexpected")

    assert "Alone" in _html(conn)


def test_no_key_or_token_is_in_the_mail(conn, tmdb):
    html = _html(conn)

    assert TOKEN not in html
    assert SECRET not in html
    assert "apikey" not in html.lower() and "api_key" not in html.lower()


def test_a_pick_is_not_looked_up_on_tmdb(conn, tmdb):
    pick = SuggestionsMeta(
        tmdb_id=5,
        year="2016",
        runtime="",
        director="",
        description="From the picks.",
        rating="",
        imdb_rating="",
        rt_rating="",
        poster_url="https://image.tmdb.org/t/p/w300/pick.jpg",
    )

    html = _html(conn, picks={5: pick})

    assert "From the picks." in html and "2016" in html
    assert "/api/img/tmdb/w500/pick.jpg?sig=" in html
    tmdb.assert_not_called()


def test_the_scheduled_mail_of_a_show_carries_tmdbs_details(conn, tmdb, monkeypatch):
    insert_settings(
        conn,
        mailgun_domain="test.example.com",
        mailgun_api_key="dummy-key",
        mailgun_from_address="noreply@test.example.com",
        base_url=SITE,
    )
    insert_download_notification(
        conn,
        email="user@example.com",
        title="Alone",
        media_type="tv",
        tmdb_id=5,
        tvdb_id=9,
        service="sonarr",
    )
    engine = FakeEngine(now=datetime.now(UTC))
    engine.know_show(5, "Alone", tvdb_id=9, seasons={1: [date(2025, 1, 1)]})
    key = TitleKey("tv", 5)
    engine.add_title(key)
    episodes = (EpisodeRef(1, 1),)
    engine.offer(Release(key, "g", 1, "Indexer A", "Alone.S01", "1080p", 1000, 1, episodes))
    engine.run_searches()
    engine.finish(engine.queue()[0].ref)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])
    mailgun = MagicMock()
    monkeypatch.setattr("mediaman.domain.mail.mailgun.MailgunClient", lambda *a, **kw: mailgun)
    from mediaman.domain.downloads.notifications import check_download_notifications

    check_download_notifications(conn, secret_key=SECRET)

    html = mailgun.send.call_args.kwargs["html"]
    assert ALONE["overview"] in html and "aloneWide.jpg" in html
