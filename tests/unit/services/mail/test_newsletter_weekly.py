"""What the week held: evicted titles, new titles, the storage line."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from mediaman.core.deleted_media import record_deleted_media
from mediaman.services.eviction.line import Storage
from mediaman.services.mail.newsletter.weekly import (
    _build_redownload_index,
    _size,
    build_storage_line,
    count_evictions,
    load_coming_up,
    load_evicted_items,
    load_new_titles,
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


class TestNewTitles:
    def _add(self, conn, mi_id, title, *, days_ago, media_type="movie", show=None, season=None):
        insert_media_item(
            conn,
            id=mi_id,
            title=title,
            plex_rating_key=f"rk-{mi_id}",
            file_path=f"/m/{mi_id}",
            file_size_bytes=1,
            media_type=media_type,
            show_title=show,
            season_number=season,
            show_rating_key=f"show-{show}" if show else None,
            added_at=(_NOW - timedelta(days=days_ago)).isoformat(),
        )
        conn.execute("UPDATE media_items SET tmdb_id = ? WHERE id = ?", (int(mi_id[-1]), mi_id))

    def test_only_titles_added_this_week_are_new_and_each_links_to_watch(self, conn):
        self._add(conn, "m1", "Fresh", days_ago=1)
        self._add(conn, "m2", "Old", days_ago=30)

        items, more = load_new_titles(conn, _SECRET_KEY, _BASE_URL, _NOW)

        assert [i["title"] for i in items] == ["Fresh"]
        assert more == 0
        assert items[0]["watch_url"].startswith("http://mediaman.local/movie/fresh")

    def test_a_show_with_two_new_seasons_is_one_title(self, conn):
        self._add(conn, "s1", "Show S1", days_ago=1, media_type="tv_season", show="Show", season=1)
        self._add(conn, "s2", "Show S2", days_ago=2, media_type="tv_season", show="Show", season=2)

        items, more = load_new_titles(conn, _SECRET_KEY, _BASE_URL, _NOW)

        assert [(i["title"], i["media_type"]) for i in items] == [("Show", "tv")]
        assert more == 0

    def test_titles_past_the_shown_few_are_counted(self, conn):
        for n in range(5):
            self._add(conn, f"m{n}", f"Film {n}", days_ago=1)

        items, more = load_new_titles(conn, _SECRET_KEY, _BASE_URL, _NOW)

        assert (len(items), more) == (3, 2)


def _storage(*, would_be: bool) -> Storage:
    return Storage(
        disks=(),
        total_bytes=1638 * _GB,
        free_bytes=45 * _GB,
        keep_free_bytes=40 * _GB,
        reclaimable_bytes=1189 * _GB,
        available_bytes=1194 * _GB,
        stays_bytes=404 * _GB,
        other_bytes=0,
        would_be=would_be,
        by_kind={},
    )


class TestStorageLine:
    def test_it_reads_free_reclaimable_and_total(self):
        line = build_storage_line(_storage(would_be=False), evicted=0)

        assert (line["free"], line["total"]) == ("45 GB", "1.6 TB")
        assert line["rword"] == "reclaimable"
        assert [p[0] for p in line["parts"]] == ["Stays", "Reclaimable", "Free"]
        assert line["note"] == []

    def test_a_trial_or_off_line_says_it_would_be_reclaimable(self):
        line = build_storage_line(_storage(would_be=True), evicted=0)

        assert line["rword"] == "would be reclaimable"
        assert line["note"] == []

    def test_the_week_s_real_evictions_are_told_whatever_the_mode_is_now(self):
        line = build_storage_line(_storage(would_be=True), evicted=3)

        assert line["note"][0] == "3 titles were evicted this week"

    def test_the_note_does_not_say_every_eviction_was_for_a_new_title(self):
        line = build_storage_line(_storage(would_be=False), evicted=1)

        # Keeping a disk's free space is no room for a new title.
        assert " ".join(line["note"]) == "1 title was evicted this week to make room."

    def test_a_trial_run_says_how_many_titles_it_would_have_evicted(self):
        line = build_storage_line(_storage(would_be=True), evicted=0, would_have=6)

        assert line["note"] == ["In this trial run, 6 titles", "would have been evicted."]

    def test_a_real_run_never_carries_the_trial_note(self):
        line = build_storage_line(_storage(would_be=False), evicted=0, would_have=6)

        assert line["note"] == []

    def test_sizes_read_as_the_app_s_storage_figures_do(self):
        assert _size(1189 * _GB) == "1.2\u00a0TB"
        assert _size(45 * _GB) == "45\u00a0GB"


def test_evictions_count_titles_once_and_leave_out_disk_rows_old_ones_and_the_other_kind(conn):
    for item, days, action in (
        ("a", 1, "evicted_trial"),
        ("a", 2, "evicted_trial"),
        ("b", 3, "evicted_trial"),
        ("_disk:/media/tv", 1, "evicted_trial"),
        ("c", 9, "evicted_trial"),
        ("d", 1, "evicted"),
    ):
        insert_audit_log(
            conn,
            media_item_id=item,
            action=action,
            created_at=(_NOW - timedelta(days=days)).isoformat(),
        )

    week_ago = _NOW - timedelta(days=7)
    assert count_evictions(conn, week_ago, trial=True) == 2
    assert count_evictions(conn, week_ago) == 1


class TestComingUp:
    def _due(self, conn, monkeypatch, *cards):
        monkeypatch.setattr(
            "mediaman.services.arr.fetcher.fetch_arr_queue_result",
            lambda *a, **k: SimpleNamespace(cards=list(cards)),
        )
        return load_coming_up(conn, _SECRET_KEY, _BASE_URL, _NOW)

    def _card(self, title, label, kind="movie"):
        return {"title": title, "kind": kind, "is_upcoming": True, "release_label": label}

    def test_only_the_next_seven_days_are_listed_soonest_first_by_weekday(self, conn, monkeypatch):
        # _NOW is Thursday 14 May 2026.
        items = self._due(
            conn,
            monkeypatch,
            self._card("Later", "Releases 20 May 2026"),
            self._card("Far", "Releases 30 Jun 2026"),
            self._card("Past", "Releases 1 May 2026"),
            self._card("Tomorrow", "Premieres 15 May 2026", kind="series"),
            self._card("Today", "Releases 14 May 2026"),
            self._card("Undated", "Not yet released"),
        )

        assert [(i["title"], i["when"]) for i in items] == [
            ("Today", "Today"),
            ("Tomorrow", "Friday"),
            ("Later", "Wednesday"),
        ]
