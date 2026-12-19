"""What was evicted for room and is not back: never an admin's deletion, and not once the library
holds the title again."""

from __future__ import annotations

from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.web.repository import watch_library as lib
from tests.helpers.factories import insert_media_item, insert_settings


def _removed(
    conn,
    key: str,
    title: str,
    *,
    action: str = "evicted",
    tmdb_id: int | None = None,
    tvdb_id: int | None = None,
    season: int | None = None,
) -> int:
    audit_id = log_audit(conn, key, action, "for:Quiet Engines", space_bytes=14 << 30)
    record_deleted_media(
        conn,
        audit_id,
        media_type="movie" if season is None else "tv_season",
        tmdb_id=tmdb_id,
        tvdb_id=tvdb_id,
        season_number=season,
        title=title,
    )
    conn.commit()
    return audit_id


def _held(conn, key: str, tmdb_id: int, added_at: str) -> None:
    insert_media_item(conn, id=key, plex_rating_key=key, title="Lantern", added_at=added_at)
    conn.execute("UPDATE media_items SET tmdb_id = ? WHERE id = ?", (tmdb_id, key))
    conn.commit()


def _evicted(conn) -> list[tuple[str, int | None]]:
    return [(e.title, e.season_number) for e in lib.evicted_titles(conn, ["1"])]


def test_an_evicted_film_and_season_are_listed_and_an_admin_s_deletion_is_not(conn):
    insert_settings(conn, plex_libraries='["1"]')
    _removed(conn, "10", "The Lantern Keepers", tmdb_id=42)
    _removed(conn, "11", "Hand Picked", action="deleted", tmdb_id=43)
    _removed(conn, "20", "The Long Coast", tvdb_id=7, season=2)

    assert _evicted(conn) == [("The Long Coast", 2), ("The Lantern Keepers", None)]
    (coast, lantern) = lib.evicted_titles(conn, ["1"])
    assert (lantern.kind, lantern.detail, lantern.size_bytes) == (
        "movie",
        "for:Quiet Engines",
        14 << 30,
    )
    assert coast.kind == "tv"


def test_a_film_an_admin_deleted_after_its_eviction_is_no_longer_evicted(conn):
    _removed(conn, "10", "The Lantern Keepers", tmdb_id=42)
    _removed(conn, "12", "The Lantern Keepers", action="deleted", tmdb_id=42)

    assert _evicted(conn) == []


def test_a_film_the_library_holds_again_under_a_new_key_is_back(conn):
    insert_settings(conn, plex_libraries='["1"]')
    _removed(conn, "10", "The Lantern Keepers", tmdb_id=42)
    _held(conn, "99", 42, "2020-01-01T00:00:00+00:00")

    assert _evicted(conn) == []


def test_the_film_s_own_row_left_from_before_the_eviction_does_not_make_it_back(conn):
    insert_settings(conn, plex_libraries='["1"]')
    _held(conn, "10", 42, "2020-01-01T00:00:00+00:00")
    _removed(conn, "10", "The Lantern Keepers", tmdb_id=42)

    assert _evicted(conn) == [("The Lantern Keepers", None)]


def test_a_download_asked_for_since_by_its_id_or_by_its_title_is_noted(conn):
    _removed(conn, "10", "The Lantern Keepers", tmdb_id=42)
    _removed(conn, "11", "Sundial", tmdb_id=43)
    _removed(conn, "12", "Windward", tmdb_id=44)
    log_audit(conn, "tmdb:42", "re_downloaded", "Re-downloaded")
    log_audit(conn, "Sundial", "downloaded", "Added 'Sundial' to Radarr")
    conn.commit()

    asked = {e.title: e.asked for e in lib.evicted_titles(conn, [])}

    assert asked == {"The Lantern Keepers": True, "Sundial": True, "Windward": False}


def test_a_film_asked_for_from_search_under_another_case_of_its_title_is_noted(conn):
    _removed(conn, "10", "The Lord Of The Lanterns", tmdb_id=42)
    log_audit(conn, "The Lord of the Lanterns", "downloaded", "Added it to Radarr")
    conn.commit()

    (film,) = lib.evicted_titles(conn, [])

    assert film.asked is True


def test_asked_for_only_the_titles_of_some_ids_the_others_are_left_out(conn):
    _removed(conn, "10", "The Lantern Keepers", tmdb_id=42)
    _removed(conn, "11", "Sundial", tmdb_id=43)
    # The show's later removal holds no TMDB id: it still ends the eviction asked for by one.
    _removed(conn, "20", "The Long Coast", tmdb_id=70, tvdb_id=7, season=2)
    _removed(conn, "21", "The Long Coast", action="deleted", tvdb_id=7, season=2)
    _removed(conn, "22", "The Long Coast", tmdb_id=70, tvdb_id=7, season=3)

    found = lib.evicted_titles(conn, [], tmdb_ids=[42, 70])

    assert [(e.title, e.season_number) for e in found] == [
        ("The Long Coast", 3),
        ("The Lantern Keepers", None),
    ]
    assert [e.title for e in lib.evicted_titles(conn, [], tvdb_ids=[7])] == ["The Long Coast"]


def test_the_reads_do_not_grow_with_the_number_of_evicted_titles(conn):
    insert_settings(conn, plex_libraries='["1"]')
    for n in range(50):
        _removed(conn, str(n), f"Film {n}", tmdb_id=1000 + n)
        _removed(conn, f"s{n}", f"Show {n}", tvdb_id=2000 + n, season=1)
    reads: list[str] = []
    conn.set_trace_callback(reads.append)
    try:
        found = lib.evicted_titles(conn, ["1"])
    finally:
        conn.set_trace_callback(None)

    assert len(found) == 100
    assert len(reads) <= 5


def test_a_title_asked_for_under_another_case_is_noted_beyond_ascii(conn):
    _removed(conn, "10", "Élan Vital", tmdb_id=42)
    log_audit(conn, "élan vital", "downloaded", "Added it to Radarr")
    conn.commit()

    (film,) = lib.evicted_titles(conn, [])

    assert film.asked is True


def test_a_download_asked_for_before_the_eviction_is_not_noted(conn):
    log_audit(conn, "Lantern", "downloaded", "Added it to Radarr")
    log_audit(conn, "tmdb:42", "re_downloaded", "Again")
    _removed(conn, "10", "Lantern", tmdb_id=42)

    (film,) = lib.evicted_titles(conn, [])

    assert film.asked is False


def test_a_different_film_of_the_same_title_asked_for_later_does_not_mark_an_evicted_one(conn):
    _removed(conn, "10", "Lantern", tmdb_id=42)
    log_audit(conn, "Lantern", "downloaded", "Added 'Lantern' to Radarr by amy [tmdb:99]")
    conn.commit()

    (film,) = lib.evicted_titles(conn, [])

    assert film.asked is False


def test_the_same_film_asked_for_from_search_by_its_tmdb_id_is_noted_and_an_older_row_by_title(
    conn,
):
    _removed(conn, "10", "Lantern", tmdb_id=42)
    _removed(conn, "11", "Sundial", tmdb_id=43)
    log_audit(conn, "Lantern", "downloaded", "Added 'Lantern' to Radarr by amy [tmdb:42]")
    log_audit(conn, "sundial", "downloaded", "Added it to Radarr by amy")
    conn.commit()

    assert {e.title: e.asked for e in lib.evicted_titles(conn, [])} == {
        "Lantern": True,
        "Sundial": True,
    }
