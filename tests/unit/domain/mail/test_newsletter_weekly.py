"""What one person's weekly mail holds."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from tests.helpers.factories import insert_media_item

_SECRET_KEY = "0123456789abcdef" * 4
_BASE_URL = "http://mediaman.local"
_NOW = datetime(2026, 5, 14, 12, 0, 0, tzinfo=UTC)


# ---- what one person's mail holds

_SINCE = _NOW - timedelta(days=7)


def _person(conn, username="amy"):
    from mediaman.domain.mail.newsletter.personal import Person

    with conn:
        cur = conn.execute(
            "INSERT INTO admin_users (username, password_hash, created_at, email)"
            " VALUES (?, 'h', '2026-01-01T00:00:00+00:00', ?)",
            (username, f"{username}@example.com"),
        )
    return Person(int(cur.lastrowid), username, f"{username}@example.com")


def _show(conn, key, title, episodes, *, season=1, tvdb_id=None, added=None):
    """A season of a show in the library, its episodes ``(number, rating key)``."""
    import json

    insert_media_item(
        conn,
        id=f"{key}-s{season}",
        title=f"{title} - Season {season}",
        show_title=title,
        media_type="tv_season",
        season_number=season,
        plex_rating_key=f"{key}-s{season}",
        show_rating_key=key,
        added_at=added or _NOW - timedelta(days=90),
    )
    with conn:
        conn.execute(
            "UPDATE media_items SET episode_keys = ?, tvdb_id = ? WHERE id = ?",
            (
                json.dumps([{"key": k, "number": n, "path": "/x"} for n, k in episodes]),
                tvdb_id,
                f"{key}-s{season}",
            ),
        )


def _film(conn, key, title, *, tmdb_id, added, year=2024):
    insert_media_item(conn, id=key, title=title, plex_rating_key=key, added_at=added)
    with conn:
        conn.execute(
            "UPDATE media_items SET tmdb_id = ?, year = ? WHERE id = ?", (tmdb_id, year, key)
        )


def _played(conn, username, episode, show, *, days_ago, watched=True, position=0.0):
    with conn:
        conn.execute(
            "INSERT INTO watch_progress (username, rating_key, show_rating_key, position_s,"
            " duration_s, watched, updated_at) VALUES (?, ?, ?, ?, 1000, ?, ?)",
            (
                username,
                episode,
                show,
                position,
                int(watched),
                (_NOW - timedelta(days=days_ago)).isoformat(),
            ),
        )


def _up_next(conn, person, calendar=None):
    from mediaman.domain.mail.newsletter.personal import up_next

    return up_next(
        conn,
        person.username,
        _NOW,
        _SINCE,
        calendar or {},
        base_url=_BASE_URL,
        secret_key=_SECRET_KEY,
    )


class TestUpNext:
    def test_the_next_episode_follows_the_furthest_seen_and_plays_that_episode(self, conn):
        amy = _person(conn)
        _show(conn, "501", "Pottery", [(1, "e1"), (2, "e2"), (3, "e3")])
        _played(conn, "amy", "e1", "501", days_ago=3)

        (card,) = _up_next(conn, amy)

        assert (card.title, card.season, card.number) == ("Pottery", 1, 2)
        assert card.play_url == f"{_BASE_URL}/watch/play/e2"
        assert card.url == f"{_BASE_URL}/show/pottery-501/season-1"
        assert (card.seen_season, card.seen_number) == (1, 1)
        assert card.seen_on == (_NOW - timedelta(days=3)).date()
        assert card.new_on is None

    def test_an_episode_begun_and_not_finished_is_the_one_to_resume(self, conn):
        amy = _person(conn)
        _show(conn, "sh1", "Pottery", [(1, "e1"), (2, "e2"), (3, "e3")])
        _played(conn, "amy", "e1", "sh1", days_ago=3)
        _played(conn, "amy", "e3", "sh1", days_ago=1, watched=False, position=300.0)

        (card,) = _up_next(conn, amy)

        assert card.number == 3

    def test_a_new_episode_from_the_calendar_comes_first_with_its_name(self, conn):
        from mediaman.domain.mail.newsletter.personal import Aired

        amy = _person(conn)
        _show(conn, "sh1", "Pottery", [(1, "e1"), (2, "e2")])
        _show(conn, "sh2", "Fiance", [(1, "f1"), (2, "f2")], tvdb_id=77)
        _played(conn, "amy", "e1", "sh1", days_ago=1)
        _played(conn, "amy", "f1", "sh2", days_ago=5)
        aired = (_NOW - timedelta(days=2)).date()

        cards = _up_next(conn, amy, {("tvdb", 77, 1, 2): Aired(aired, "The Wedding")})

        assert [c.title for c in cards] == ["Fiance", "Pottery"]
        assert (cards[0].new_on, cards[0].episode_title) == (aired, "The Wedding")

    def test_a_show_left_long_ago_hidden_since_or_seen_to_the_end_has_none(self, conn):
        amy = _person(conn)
        _show(conn, "old", "Old", [(1, "o1"), (2, "o2")])
        _played(conn, "amy", "o1", "old", days_ago=90)
        _show(conn, "hid", "Hidden", [(1, "h1"), (2, "h2")])
        _played(conn, "amy", "h1", "hid", days_ago=4)
        with conn:
            conn.execute(
                "INSERT INTO watch_dismissed (username, title_key, dismissed_at) VALUES (?, ?, ?)",
                ("amy", "hid", (_NOW - timedelta(days=1)).isoformat()),
            )
        _show(conn, "done", "Done", [(1, "d1")])
        _played(conn, "amy", "d1", "done", days_ago=2)

        assert _up_next(conn, amy) == []

    def test_another_person_s_plays_are_not_theirs(self, conn):
        amy = _person(conn)
        _person(conn, "bob")
        _show(conn, "sh1", "Pottery", [(1, "e1"), (2, "e2")])
        _played(conn, "bob", "e1", "sh1", days_ago=1)

        assert _up_next(conn, amy) == []


def _asked(conn, person, trending=()):
    from mediaman.domain.mail.newsletter.personal import asked, read_library

    library = read_library(conn, _SINCE, trending)
    return asked(conn, person, library, base_url=_BASE_URL, secret_key=_SECRET_KEY)


def _request(conn, person, tmdb_id, *, days_ago):
    with conn:
        conn.execute(
            "INSERT INTO user_download_requests (user_id, media_type, tmdb_id, requested_at)"
            " VALUES (?, 'movie', ?, ?)",
            (person.user_id, tmdb_id, (_NOW - timedelta(days=days_ago)).isoformat()),
        )


class TestAsked:
    def test_what_they_asked_for_that_came_this_week_and_they_have_not_watched(self, conn):
        amy = _person(conn)
        _request(conn, amy, 5, days_ago=4)
        _film(conn, "605", "Lamb", tmdb_id=5, added=_NOW - timedelta(days=3), year=2021)
        _request(conn, amy, 6, days_ago=4)
        _film(conn, "m6", "Seen", tmdb_id=6, added=_NOW - timedelta(days=3))
        _played(conn, "amy", "m6", None, days_ago=1)
        _request(conn, amy, 7, days_ago=40)
        _film(conn, "m7", "Earlier", tmdb_id=7, added=_NOW - timedelta(days=30))
        _request(conn, amy, 8, days_ago=50)
        _film(conn, "m8", "Later", tmdb_id=8, added=_NOW - timedelta(days=20))

        got = _asked(conn, amy, [{"media_type": "movie", "id": 5}])

        assert [(a.title, a.trending) for a in got.new] == [("Lamb", True)]
        assert got.new[0].play_url == f"{_BASE_URL}/watch/play/605"
        assert got.new[0].url == f"{_BASE_URL}/movie/lamb-2021-605"
        assert (got.earlier, got.earlier_since) == (2, (_NOW - timedelta(days=30)).date())

    def test_a_request_from_long_ago_is_no_longer_read(self, conn):
        from mediaman.domain.mail.newsletter.personal import ASKED_LONGEST

        amy = _person(conn)
        _request(conn, amy, 7, days_ago=ASKED_LONGEST.days + 30)
        _film(conn, "m7", "Old", tmdb_id=7, added=_NOW - timedelta(days=30))
        _request(conn, amy, 8, days_ago=40)
        _film(conn, "m8", "Recent", tmdb_id=8, added=_NOW - timedelta(days=30))

        assert _asked(conn, amy).earlier == 1

    def test_a_title_there_before_they_asked_did_not_come_for_them(self, conn):
        amy = _person(conn)
        _film(conn, "m5", "Lamb", tmdb_id=5, added=_NOW - timedelta(days=30))
        _request(conn, amy, 5, days_ago=3)

        got = _asked(conn, amy)

        assert (got.new, got.earlier) == ([], 0)

    def test_a_ready_note_by_their_name_counts_and_another_person_s_does_not(self, conn):
        amy = _person(conn)
        _person(conn, "bob")
        _film(conn, "m5", "Lamb", tmdb_id=5, added=_NOW - timedelta(days=1))
        _film(conn, "m6", "Other", tmdb_id=6, added=_NOW - timedelta(days=1))
        for who, tmdb_id in (("amy", 5), ("bob", 6)):
            with conn:
                conn.execute(
                    "INSERT INTO download_notifications (email, title, media_type, tmdb_id,"
                    " service, created_at, username) VALUES ('', 'x', 'movie', ?, 'radarr', ?, ?)",
                    (tmdb_id, (_NOW - timedelta(days=2)).isoformat(), who),
                )

        assert [a.title for a in _asked(conn, amy).new] == ["Lamb"]

    def test_a_title_a_ready_mail_told_them_of_since_it_came_is_no_news(self, conn):
        amy = _person(conn)
        came = _NOW - timedelta(days=2)
        for tmdb_id, title in ((5, "Lamb"), (6, "Ronin"), (7, "Heat")):
            _film(conn, f"m{tmdb_id}", title, tmdb_id=tmdb_id, added=came)
        # Mailed as it came; mailed about another copy long before; closed with no mail.
        for tmdb_id, mailed in ((5, came), (6, came - timedelta(days=30)), (7, None)):
            with conn:
                conn.execute(
                    "INSERT INTO download_notifications (email, title, media_type, tmdb_id,"
                    " service, created_at, username, notified, ready_sent_at)"
                    " VALUES ('', 'x', 'movie', ?, 'radarr', ?, 'amy', 1, ?)",
                    (
                        tmdb_id,
                        (came - timedelta(days=40)).isoformat(),
                        mailed and mailed.isoformat(),
                    ),
                )

        assert _asked(conn, amy).told == {"m5"}


def test_what_they_asked_for_comes_first_and_marked_in_one_list_with_the_rest(conn):
    from mediaman.domain.mail.newsletter.personal import read_library
    from mediaman.domain.mail.newsletter.recipients import Shared, week_for

    amy = _person(conn)
    _film(conn, "m1", "Newest", tmdb_id=1, added=_NOW - timedelta(days=1))
    _film(conn, "m2", "Asked", tmdb_id=2, added=_NOW - timedelta(days=3))
    _film(conn, "m3", "Older", tmdb_id=3, added=_NOW - timedelta(days=5))
    _request(conn, amy, 2, days_ago=4)
    library = read_library(conn, _SINCE)

    week = week_for(
        amy.email,
        amy,
        Shared(
            conn=conn,
            now=_NOW,
            since=_SINCE,
            library=library,
            library_new=library.new(base_url=_BASE_URL, secret_key=_SECRET_KEY),
            trending=[],
            calendar={},
            picks={},
            can_invite=False,
            invited=frozenset(),
            base_url=_BASE_URL,
            secret_key=_SECRET_KEY,
        ),
    )

    assert [(a.title, a.asked) for a in week.new] == [
        ("Asked", True),
        ("Newest", False),
        ("Older", False),
    ]


class TestLibraryAndTrending:
    def test_new_in_the_library_is_each_title_once_newest_first(self, conn):
        from mediaman.domain.mail.newsletter.personal import read_library

        _film(conn, "m1", "Old", tmdb_id=1, added=_NOW - timedelta(days=30))
        _film(conn, "m2", "Newer", tmdb_id=2, added=_NOW - timedelta(days=1))
        _show(conn, "sh1", "Show", [(1, "e1")], season=1, added=_NOW - timedelta(days=90))
        _show(conn, "sh1", "Show", [(1, "f1")], season=2, added=_NOW - timedelta(days=2))

        cards = read_library(conn, _SINCE).new(base_url=_BASE_URL, secret_key=_SECRET_KEY)

        assert [(c.title, c.media_type) for c in cards] == [("Newer", "movie"), ("Show", "tv")]
        assert cards[1].play_url == ""

    def test_trending_leaves_out_what_the_library_holds_and_shows_four(self, conn):
        from mediaman.domain.mail.newsletter.personal import read_library, trending

        _film(conn, "m1", "Held", tmdb_id=1, added=_NOW - timedelta(days=30))
        answers = [{"media_type": "movie", "id": 1, "title": "Held"}] + [
            {"media_type": "tv", "id": n, "name": f"T{n}", "first_air_date": "2025-01-02"}
            for n in range(10, 16)
        ]

        cards = trending(
            answers, read_library(conn, _SINCE, answers), base_url=_BASE_URL, secret_key=_SECRET_KEY
        )

        assert [c.title for c in cards] == ["T10", "T11", "T12", "T13"]
        assert cards[0].url == f"{_BASE_URL}/show/t10-tmdb10"
