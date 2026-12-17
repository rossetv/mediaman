"""What the week held: evicted titles, and what one person's mail holds."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from mediaman.core.deleted_media import record_deleted_media
from mediaman.services.mail.newsletter.weekly import (
    _build_redownload_index,
    load_evicted_items,
)
from tests.helpers.factories import insert_audit_log, insert_media_item, insert_suggestion

_SECRET_KEY = "0123456789abcdef" * 4
_BASE_URL = "http://mediaman.local"
_NOW = datetime(2026, 5, 14, 12, 0, 0, tzinfo=UTC)
_AT = (_NOW - timedelta(days=2)).isoformat()
_GB = 1 << 30


def _evicted(conn, **fields) -> int:
    return insert_audit_log(conn, action="evicted", created_at=_AT, **fields)


def _evicted_with_identity(conn, *, media_type, tmdb_id=None, tvdb_id=None, season=None) -> None:
    audit_id = _evicted(conn, media_item_id="gone", detail="for:Brightwater")
    record_deleted_media(
        conn,
        audit_id,
        media_type=media_type,
        tmdb_id=tmdb_id,
        tvdb_id=tvdb_id,
        season_number=season,
        title="Dune",
    )
    conn.commit()


def _titles(conn) -> list[str]:
    return [i["title"] for i in load_evicted_items(conn, _SECRET_KEY, _BASE_URL, _NOW)]


def test_an_admin_deletion_is_not_listed_as_evicted(conn):
    insert_audit_log(
        conn, media_item_id="m1", action="deleted", detail="Deleted: Heat", created_at=_AT
    )
    evicted_id = _evicted(conn, media_item_id="m2", detail="for:Brightwater")

    cards = load_evicted_items(conn, _SECRET_KEY, _BASE_URL, _NOW)

    assert [c["audit_id"] for c in cards] == [evicted_id]


def test_a_disk_level_eviction_names_no_title_and_is_not_listed(conn):
    _evicted(conn, media_item_id="_disk:/media/movies", detail="keep_free:/media/movies")

    assert _titles(conn) == []


def test_an_eviction_older_than_a_week_is_not_listed(conn):
    insert_audit_log(
        conn,
        media_item_id="m1",
        action="evicted",
        detail="for:X",
        created_at=(_NOW - timedelta(days=8)).isoformat(),
    )

    assert _titles(conn) == []


def test_a_season_is_not_taken_for_a_movie_of_the_same_title(conn):
    audit_id = _evicted(conn, media_item_id="gone", detail="for:Brightwater")
    record_deleted_media(
        conn,
        audit_id,
        media_type="tv_season",
        tmdb_id=60622,
        tvdb_id=269613,
        season_number=2,
        title="Fargo",
    )
    insert_suggestion(conn, title="Fargo", media_type="movie", tmdb_id=275)

    (card,) = load_evicted_items(conn, _SECRET_KEY, _BASE_URL, _NOW)

    assert (card["title"], card["media_type"], card["tmdb_id"]) == ("Fargo", "tv", 60622)
    assert (card["audit_id"], card["season_number"], card["kind"]) == (audit_id, 2, "TV · Season 2")
    assert card["evicted_on"] == "on Tuesday"


def test_a_show_recorded_by_its_tvdb_id_alone_gets_the_tmdb_id_sonarr_holds_it_under(
    conn, monkeypatch
):
    from mediaman.services import watch_catalog
    from mediaman.services.media_meta.tmdb import TmdbClient

    _evicted_with_identity(conn, media_type="tv_season", tvdb_id=269613, season=2)
    held = SimpleNamespace(tmdb_id_for_tvdb={269613: 60622}.get)
    monkeypatch.setattr(watch_catalog, "arr_view", lambda *_a, **_k: held)
    monkeypatch.setattr(TmdbClient, "from_db", classmethod(lambda *_a: None))

    (card,) = load_evicted_items(conn, _SECRET_KEY, _BASE_URL, _NOW)

    assert card["tmdb_id"] == 60622


def test_an_eviction_with_no_recorded_identity_gets_no_id_from_its_title(conn):
    insert_media_item(
        conn, id="mi1", title="Heat", plex_rating_key="rk1", file_path="/m/h.mkv", file_size_bytes=1
    )
    _evicted(conn, media_item_id="mi1", detail="for:X")
    insert_suggestion(conn, title="Heat", media_type="movie", tmdb_id=949)

    (card,) = load_evicted_items(conn, _SECRET_KEY, _BASE_URL, _NOW)

    assert card["tmdb_id"] is None


class TestRedownloadedTitlesDropOut:
    def _redownload(self, conn, token, days_ago=1):
        insert_audit_log(
            conn,
            media_item_id=token,
            action="re_downloaded",
            created_at=(_NOW - timedelta(days=days_ago)).isoformat(),
        )

    def test_movie_redownloaded_by_tmdb_id_is_dropped(self, conn):
        _evicted_with_identity(conn, media_type="movie", tmdb_id=438631)
        assert _titles(conn) == ["Dune"]
        self._redownload(conn, "tmdb:438631")
        assert _titles(conn) == []

    def test_other_movie_redownload_keeps_the_item(self, conn):
        _evicted_with_identity(conn, media_type="movie", tmdb_id=438631)
        self._redownload(conn, "tmdb:1")
        assert _titles(conn) == ["Dune"]

    def test_season_redownload_matches_only_its_season(self, conn):
        _evicted_with_identity(conn, media_type="tv_season", tvdb_id=77, season=2)
        self._redownload(conn, "tvdb:77:s1")
        assert _titles(conn) == ["Dune"]
        self._redownload(conn, "tvdb:77:s2")
        assert _titles(conn) == []

    def test_redownload_before_the_eviction_keeps_the_item(self, conn):
        _evicted_with_identity(conn, media_type="movie", tmdb_id=438631)
        self._redownload(conn, "tmdb:438631", days_ago=4)
        assert _titles(conn) == ["Dune"]

    def test_the_index_ignores_a_redownload_outside_the_window(self, conn):
        self._redownload(conn, "old", days_ago=8)
        self._redownload(conn, "recent", days_ago=2)

        index = _build_redownload_index(conn, (_NOW - timedelta(days=7)).isoformat())

        assert set(index) == {"recent"}


# ---- what one person's mail holds

_SINCE = _NOW - timedelta(days=7)


def _person(conn, username="amy"):
    from mediaman.services.mail.newsletter.personal import Person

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
    from mediaman.services.mail.newsletter.personal import up_next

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
        from mediaman.services.mail.newsletter.personal import Aired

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
    from mediaman.services.mail.newsletter.personal import asked, read_library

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


class TestLibraryAndTrending:
    def test_new_in_the_library_is_each_title_once_newest_first(self, conn):
        from mediaman.services.mail.newsletter.personal import read_library

        _film(conn, "m1", "Old", tmdb_id=1, added=_NOW - timedelta(days=30))
        _film(conn, "m2", "Newer", tmdb_id=2, added=_NOW - timedelta(days=1))
        _show(conn, "sh1", "Show", [(1, "e1")], season=1, added=_NOW - timedelta(days=90))
        _show(conn, "sh1", "Show", [(1, "f1")], season=2, added=_NOW - timedelta(days=2))

        cards = read_library(conn, _SINCE).new(base_url=_BASE_URL, secret_key=_SECRET_KEY)

        assert [(c.title, c.media_type) for c in cards] == [("Newer", "movie"), ("Show", "tv")]
        assert cards[1].play_url == ""

    def test_trending_leaves_out_what_the_library_holds_and_shows_four(self, conn):
        from mediaman.services.mail.newsletter.personal import read_library, trending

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

    def test_a_calendar_that_will_not_answer_makes_no_episode_new(self):
        from mediaman.services.mail.newsletter.personal import read_calendar

        class _Down:
            def get_calendar(self, start, end):
                raise ConnectionError("down")

        assert read_calendar(_Down(), _SINCE, _NOW) == {}

    def test_the_calendar_keeps_what_came_out_in_the_window(self):
        from mediaman.services.mail.newsletter.personal import Aired, read_calendar

        class _Sonarr:
            def get_calendar(self, start, end):
                return [
                    {
                        "series": {"tvdbId": 7, "tmdbId": 70},
                        "seasonNumber": 2,
                        "episodeNumber": 3,
                        "title": "Glaze",
                        "airDateUtc": (_NOW - timedelta(days=1)).isoformat(),
                    },
                    {
                        "series": {"tvdbId": 8},
                        "seasonNumber": 1,
                        "episodeNumber": 1,
                        "airDateUtc": (_NOW + timedelta(days=3)).isoformat(),
                    },
                ]

        got = read_calendar(_Sonarr(), _SINCE, _NOW)

        aired = Aired((_NOW - timedelta(days=1)).date(), "Glaze")
        assert got == {("tvdb", 7, 2, 3): aired, ("tmdb", 70, 2, 3): aired}
