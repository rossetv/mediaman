"""What the mails about a request say, show and link to."""

from __future__ import annotations

import json
import re
from unittest.mock import MagicMock
from urllib.parse import urlsplit

import pytest
import requests

from mediaman.domain.downloads import _notification_email
from mediaman.domain.downloads._notification_claims import ClaimedNotificationRow
from mediaman.domain.downloads._notification_email import (
    Desk,
    News,
    SuggestionsMeta,
    build_request_mail,
    by_title,
    seasons_label,
)
from mediaman.domain.library import pictures
from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.domain.mail.plaintext import html_to_text
from mediaman.domain.mail.sending import validate_header_value
from tests.helpers.factories import insert_admin_user, insert_media_item, insert_settings

KEY = "s" * 64
SITE = "https://media.example.com"
POSTER = "https://image.tmdb.org/t/p/w300/p.jpg"
TMDB = {
    "name": "Salt Road",
    "first_air_date": "2015-06-18",
    "overview": "A map-maker leaves the coast.",
    "poster_path": "/salt.jpg",
    "vote_average": 7.4,
    "vote_count": 300,
}


@pytest.fixture(autouse=True)
def no_picture_is_fetched(monkeypatch):
    fetch = MagicMock(side_effect=requests.ConnectionError("no network"))
    monkeypatch.setattr(pictures, "fetch_tmdb_image", fetch)
    return fetch


def _film(
    tmdb_id: int | None = 42, title: str = "Paper Lanterns", **fields
) -> ClaimedNotificationRow:
    row = {"media_type": "movie", "service": "radarr", "tvdb_id": None}
    return ClaimedNotificationRow(
        id=tmdb_id or 1, email="mia@example.com", title=title, tmdb_id=tmdb_id, claimed_at="",
        **(row | fields),
    )  # fmt: skip


def _show(title: str = "Salt Road", tmdb_id: int | None = 5, **fields) -> ClaimedNotificationRow:
    row = {"media_type": "tv", "service": "sonarr", "tvdb_id": 9}
    return _film(tmdb_id, title, **(row | fields))


def _known(**fields) -> dict[int, SuggestionsMeta]:
    blank = dict.fromkeys(
        ("year", "runtime", "description", "rating", "imdb_rating", "rt_rating", "poster_url"), ""
    )
    return {42: SuggestionsMeta(tmdb_id=42, **(blank | fields))}


def _mail(conn, kind, *news, known=None, site=SITE, username="mia"):
    desk = Desk(conn, site, KEY, known or {})
    return build_request_mail(kind, news, desk, email="mia@example.com", username=username)


def _titles(monkeypatch, conn, kind, *news, **kwargs):
    """What the template is given to draw, title by title."""
    template = MagicMock()
    monkeypatch.setattr(_notification_email, "get_notification_template", lambda name: template)
    template.render.return_value = ""
    _mail(conn, kind, *news, **kwargs)
    return template.render.call_args.kwargs


@pytest.mark.parametrize(
    ("kind", "news", "subject"),
    [
        ("ready", [News(_film())], "Ready: Paper Lanterns"),
        ("ready", [News(_show(), (3,))], "Ready: Salt Road, season 3"),
        ("ready", [News(_show(), (0,))], "Ready: Salt Road, specials"),
        (
            "ready",
            [News(_show(), (2,), "6 of 8 episodes are ready")],
            "6 of 8 episodes ready: Salt Road, season 2",
        ),
        (
            "ready",
            [News(_show(), (2,), "1 episode is still missing and waits for a check")],
            "Ready: Salt Road, season 2",
        ),
        ("looking", [News(_show(), (1,))], "Still looking: Salt Road, season 1"),
        (
            "looking",
            [News(_show(), (1,), "5 of 6 episodes are ready")],
            "Still looking: Salt Road, season 1",
        ),
        ("looking", [News(_film()), News(_show(), (1,))], "Still looking: Paper Lanterns and 1 more"),
        ("ready", [News(_film(title="Paper\r\nLan\x00terns"))], "Ready: Paper Lan terns"),
    ],
)  # fmt: skip
def test_the_subject_says_the_news_first(conn, kind, news, subject):
    said = _mail(conn, kind, *news)[0]

    assert said == subject
    validate_header_value(said, "subject")


@pytest.mark.parametrize("kind", ["ready", "looking"])
@pytest.mark.parametrize("count", [1, 2])
def test_no_text_from_outside_is_taken_for_html(conn, kind, count):
    evil = "<script>alert(1)</script>"
    known = _known(description=evil, imdb_rating=evil, year=evil)
    news = [News(_film(title=evil)), News(_film(43, evil))][:count]

    html = _mail(conn, kind, *news, known=known)[1]

    assert evil not in html
    assert "&lt;script&gt;" in html


@pytest.mark.parametrize("kind", ["ready", "looking"])
@pytest.mark.parametrize("site", ["", "javascript:alert(1)//", "media.example.com"])
def test_with_no_web_address_there_is_no_link_no_button_and_no_picture_of_the_site(
    conn, kind, site
):
    _, html, stop = _mail(conn, kind, News(_film()), News(_show()), site=site)

    assert "<a " not in html and "/static/" not in html
    assert stop == ""


def test_still_looking_opens_the_title(conn):
    text = html_to_text(_mail(conn, "looking", News(_film()))[1])

    assert f"Open the page of Paper Lanterns ({SITE}/movie/paper-lanterns-tmdb42)" in text


def test_a_title_s_address_is_one_watch_knows_and_sign_in_leads_back_to(conn, monkeypatch):
    from mediaman.domain.auth.return_path import safe_return_path
    from mediaman.web.routes.watch.pages import safe_origin

    for row in (_film(), _show()):
        (title,) = _titles(monkeypatch, conn, "looking", News(row))["titles"]
        path = urlsplit(title.title_url).path
        assert safe_origin(path) == path and safe_return_path(path) == path
    nameless = News(_show("A & B #1", tmdb_id=None))
    (title,) = _titles(monkeypatch, conn, "looking", nameless)["titles"]
    assert title.title_url == f"{SITE}/search?q=A%20%26%20B%20%231"


def test_an_address_that_is_no_account_s_has_nothing_to_set_or_stop(conn):
    _, html, stop = _mail(conn, "ready", News(_film()), username=None)

    assert stop == "" and "/unsubscribe" not in html and "notifications" not in html


def _season(conn, number: int, *keys: str) -> None:
    insert_media_item(
        conn, id=f"s{number}", title="Salt Road", show_title="Salt Road", media_type="tv_season",
        plex_rating_key=f"9{number}", show_rating_key="900", season_number=number,
        added_at="2026-01-01",
    )  # fmt: skip
    episodes = [{"number": n, "key": key} for n, key in enumerate(keys, 1)]
    conn.execute(
        "UPDATE media_items SET tmdb_id = 5, episode_keys = ? WHERE id = ?",
        (json.dumps(episodes), f"s{number}"),
    )


class TestPlay:
    def _plays(self, monkeypatch, conn, news):
        (title,) = _titles(monkeypatch, conn, "ready", news)["titles"]
        return title.play_url

    def test_a_film_is_played_by_its_own_key(self, conn, monkeypatch):
        insert_media_item(conn, id="7", media_type="movie", plex_rating_key="7")
        conn.execute("UPDATE media_items SET tmdb_id = 42")

        assert self._plays(monkeypatch, conn, News(_film())) == f"{SITE}/watch/play/7"

    def test_a_show_starts_at_the_first_episode_they_have_not_seen(self, conn, monkeypatch):
        insert_admin_user(conn, username="mia")
        _season(conn, 0, "1")
        _season(conn, 1, "11", "12")
        _season(conn, 2, "21", "22")
        assert self._plays(monkeypatch, conn, News(_show())).endswith("/11")
        assert self._plays(monkeypatch, conn, News(_show(), (2,))).endswith("/21")

        conn.executemany(
            "INSERT INTO watch_progress (username, rating_key, show_rating_key, watched,"
            " updated_at) VALUES ('mia', ?, '900', 1, '2026-01-02')",
            [("11",), ("21",)],
        )
        assert self._plays(monkeypatch, conn, News(_show())).endswith("/12")
        assert self._plays(monkeypatch, conn, News(_show(), (2,))).endswith("/22")

    def test_one_the_library_does_not_list_yet_has_only_its_page(self, conn, monkeypatch):
        assert self._plays(monkeypatch, conn, News(_film())) == ""


class TestPictures:
    def test_a_poster_has_a_grey_copy_at_the_same_signed_address(self, conn, monkeypatch):
        drawn = _titles(
            monkeypatch, conn, "looking", News(_film()), known=_known(poster_url=POSTER)
        )

        (title,) = drawn["titles"]
        assert title.poster_url.startswith(f"{SITE}/api/img/tmdb/w500/p.jpg?sig=")
        assert title.grey_url == f"{title.poster_url}&grey=1"

    def test_with_no_web_address_there_is_no_grey_copy_to_ask_for(self, conn, monkeypatch):
        known = _known(poster_url=POSTER)
        (title,) = _titles(monkeypatch, conn, "looking", News(_film()), known=known, site="")[
            "titles"
        ]
        assert title.poster_url == "https://image.tmdb.org/t/p/w500/p.jpg"
        assert title.grey_url == ""

    def test_a_poster_on_another_host_is_not_shown(self, conn, monkeypatch):
        known = _known(poster_url="https://pictures.example/p.jpg")
        (title,) = _titles(monkeypatch, conn, "ready", News(_film()), known=known)["titles"]
        assert (title.poster_url, title.grey_url) == ("", "")

    def test_a_poster_that_cannot_be_had_leaves_the_band_the_app_s_grey(self, conn, monkeypatch):
        known = _known(poster_url=POSTER)
        (title,) = _titles(monkeypatch, conn, "ready", News(_film()), known=known)["titles"]
        assert title.band == "#1d1d1f"

    def test_only_the_one_title_mail_s_band_costs_a_picture(
        self, conn, monkeypatch, no_picture_is_fetched
    ):
        known = _known(poster_url=POSTER)
        _titles(monkeypatch, conn, "ready", News(_film()), News(_show()), known=known)
        _titles(monkeypatch, conn, "looking", News(_film()), known=known)
        assert no_picture_is_fetched.call_count == 0


@pytest.mark.parametrize(
    ("choice", "username", "promised"),
    [(1, "mia", True), (0, "mia", False), (0, None, True), (0, "gone", True)],
    ids=["ready mails on", "ready mails off", "no account's address", "an account since deleted"],
)
def test_still_looking_promises_a_mail_only_where_one_will_come(conn, choice, username, promised):
    insert_admin_user(conn, username="mia", role="viewer")
    with conn:
        conn.execute("UPDATE admin_users SET notify_ready = ? WHERE username = 'mia'", (choice,))

    html = _mail(conn, "looking", News(_film()), username=username)[1]

    assert ("and tell you" in html) is promised


def test_titles_some_of_which_are_partly_here_are_not_said_to_be_unavailable(conn):
    part = News(_show(), (1,), "5 of 6 episodes are ready")

    mixed = html_to_text(_mail(conn, "looking", News(_film()), part)[1])
    none = html_to_text(_mail(conn, "looking", News(_film()), News(_show()))[1])

    assert "We’ll keep looking and tell you." in mixed and "Not available yet" not in mixed
    assert "Not available yet. We’ll keep looking and tell you." in none


class TestFacts:
    @pytest.mark.parametrize(
        ("note", "ready", "waits"),
        [
            ("6 of 8 episodes are ready", "6 of 8 episodes are ready", ""),
            (
                "6 of 8 episodes are ready; 2 episodes are still missing and wait for a check",
                "6 of 8 episodes are ready",
                "2 episodes are still missing",
            ),
            (
                "1 episode is still missing and waits for a check",
                "",
                "1 episode is still missing",
            ),
        ],
    )
    def test_the_headline_is_the_ready_part_alone(self, conn, monkeypatch, note, ready, waits):
        news = News(_show(), (2,), note)
        (title,) = _titles(monkeypatch, conn, "ready", news)["titles"]
        assert (title.note, title.waits) == (ready, waits)

    @pytest.mark.parametrize(
        ("news", "facts"),
        [
            (News(_film()), "Film · 2024 · 1 h 48 min"),
            (News(_film(title="N" * 35)), "1 h 48 min"),
            (News(_show(tmdb_id=42), (3,), episodes=8), "Season 3 · 8 episodes · 2024"),
            (News(_show(tmdb_id=42), (3,), "6 of 8 episodes are ready", 6), "Season 3"),
        ],
    )
    def test_the_line_under_the_news(self, conn, monkeypatch, news, facts):
        known = _known(year="2024", runtime="108")
        (title,) = _titles(monkeypatch, conn, "ready", news, known=known)["titles"]
        assert title.facts == facts

    @pytest.mark.parametrize(
        ("ratings", "score"),
        [
            (("6.4", "7.4", "91%"), "IMDb 7.4 · Rotten Tomatoes 91%"),
            (("6.4", "", "38"), "TMDB 6.4 · Rotten Tomatoes 38%"),
            (("", "", ""), ""),
        ],
    )
    def test_the_score_is_imdb_s_or_else_tmdb_s(self, conn, monkeypatch, ratings, score):
        known = _known(**dict(zip(("rating", "imdb_rating", "rt_rating"), ratings, strict=True)))
        (title,) = _titles(monkeypatch, conn, "ready", News(_film()), known=known)["titles"]
        assert title.score == score

    @pytest.fixture
    def tmdb(self, conn, monkeypatch):
        with conn:
            insert_settings(conn, tmdb_read_token="read-token")
        fake = MagicMock(return_value=TMDB)
        monkeypatch.setattr(TmdbClient, "details_or_raise", lambda self, kind, tid: fake(kind, tid))
        return fake

    def test_a_title_never_picked_takes_its_words_and_poster_from_tmdb(
        self, conn, monkeypatch, tmdb
    ):
        (title,) = _titles(monkeypatch, conn, "ready", News(_show()))["titles"]

        assert (title.facts, title.description) == ("Show · 2015", TMDB["overview"])
        assert "/api/img/tmdb/w500/salt.jpg?sig=" in title.poster_url
        tmdb.assert_called_once_with("tv", 5)

    @pytest.mark.parametrize("failure", [requests.Timeout("slow"), RuntimeError("unexpected")])
    def test_with_tmdb_failing_the_mail_still_goes_with_its_title(self, conn, tmdb, failure):
        tmdb.side_effect = failure

        subject, html, _ = _mail(conn, "ready", News(_show()))

        assert subject == "Ready: Salt Road" and "Salt Road" in html

    def test_no_key_or_token_is_in_the_mail(self, conn, tmdb):
        html = _mail(conn, "ready", News(_show()))[1]

        assert "read-token" not in html and KEY not in html


def test_seasons_are_named_as_a_person_would():
    said = {(1,): "Season 1", (0,): "Specials", (2, 1): "Seasons 1 and 2"}
    said |= {(3, 1, 2): "Seasons 1, 2 and 3", (0, 1): "Season 1 and Specials", (): ""}
    assert {seasons: seasons_label(seasons) for seasons in said} == said


def test_a_note_on_one_season_is_not_said_of_another():
    part = News(_show(), (2,), "6 of 8 episodes are ready", 6)

    apart = by_title([part, News(_show(), (1,), episodes=8), News(_show(), (3,), episodes=4)])

    assert [(n.seasons, n.note, n.episodes) for n in apart] == [
        ((2,), "6 of 8 episodes are ready", 6),
        ((1, 3), "", 12),
    ]


def test_a_mail_about_very_many_titles_draws_some_counts_all_and_is_not_cut_short(conn):
    many = [News(_film(n, f"A film with a rather long name, number {n}")) for n in range(1, 201)]
    known = {n.row.tmdb_id: SuggestionsMeta(n.row.tmdb_id, *[""] * 6, POSTER) for n in many}

    subject, html, _ = _mail(conn, "ready", *many, known=known)

    assert subject.endswith(" and 199 more") and "200 titles are ready" in html
    # Gmail cuts at 102 KB; a provider that tracks clicks adds up to 300 bytes to a link.
    assert len(html.encode()) + 300 * len(re.findall("<a ", html)) < 102_000
