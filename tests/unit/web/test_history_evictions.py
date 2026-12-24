"""History's eviction lines and its Evictions filter, read through the API."""

from __future__ import annotations

import time
from zoneinfo import ZoneInfo

import pytest

from mediaman.domain.eviction.disks import LibraryDisk
from mediaman.web.repository.history import EvictedFacts, recorded_facts
from mediaman.web.routes._history_view import describe, eviction_facts
from mediaman.web.routes.history import router as history_router
from tests.helpers.factories import insert_audit_log, insert_media_item, insert_settings

GB = 1 << 30


@pytest.fixture
def client(app_factory, authed_client, conn):
    return authed_client(app_factory(history_router, conn=conn), conn)


def _items(client, query: str = "") -> list[dict]:
    return client.get(f"/api/history?{query}").json()["items"]


def _evicted(conn, title: str, detail: str, *, action: str = "evicted", gb: float = 19) -> None:
    insert_media_item(conn, id=f"m-{title}", title=title, media_type="movie")
    insert_audit_log(
        conn,
        media_item_id=f"m-{title}",
        action=action,
        detail=detail,
        space_reclaimed_bytes=int(gb * GB),
    )


def _fields(item: dict) -> dict[str, str]:
    return {f["label"]: f["value"] for f in item["fields"]}


def test_an_eviction_names_its_title_and_what_the_room_was_for(client, conn):
    _evicted(conn, "Dockside", "for:Brightwater · Season 2")

    [item] = _items(client)

    assert item["line_title"] == "Dockside"
    assert (
        item["summary"]
        == "To make room for Brightwater\u00a0·\u00a0Season 2\u00a0·\u00a019\u00a0GB freed"
    )
    fields = _fields(item)
    assert (fields["Room was for"], fields["Title"]) == ("Brightwater · Season 2", "Dockside")


def test_an_eviction_to_keep_space_says_how_much_and_where(client, conn):
    _evicted(conn, "Windward", "keep_free:/media/movies", gb=20.5)

    [item] = _items(client)

    assert (
        item["summary"] == "To keep 20\u00a0GB free on /media/movies\u00a0·\u00a020.5\u00a0GB freed"
    )


def test_an_eviction_says_the_room_kept_free_then_though_the_setting_changed_since(client, conn):
    audit_id = insert_audit_log(
        conn, media_item_id="m-1", action="evicted", detail="keep_free:/media/movies"
    )
    conn.execute(
        "INSERT INTO eviction_facts (audit_id, disk_key, keep_free_bytes) VALUES (?, ?, ?)",
        (audit_id, "/media/movies", 50 * GB),
    )
    conn.commit()

    [item] = _items(client)

    assert item["summary"].startswith("To keep 50\u00a0GB free on /media/movies")


def test_a_record_from_an_old_trial_run_still_says_what_would_have_been_evicted(client, conn):
    _evicted(conn, "Windward", "keep_free:/media/movies", action="evicted_trial", gb=20)

    [item] = _items(client)

    assert item["action_label"] == "would have been evicted"
    assert item["summary"].endswith("20\u00a0GB would be freed")


def test_the_evictions_filter_holds_every_eviction_event_and_no_deletion(client, conn):
    _evicted(conn, "Dockside", "for:Brightwater")
    _evicted(conn, "Windward", "keep_free:/media/movies", action="evicted_trial")
    insert_audit_log(conn, media_item_id="m-gone", action="deleted", detail="Deleted: Dune")
    insert_audit_log(
        conn, media_item_id="_disk:/media/tv", action="eviction_stopped", detail="no_rise"
    )
    insert_audit_log(conn, media_item_id="_upgrade", action="deletions_called_off", detail="3")

    assert {i["action"] for i in _items(client, "action=evictions")} == {
        "evicted",
        "evicted_trial",
        "eviction_stopped",
        "deletions_called_off",
    }
    assert {i["title"] for i in _items(client, "action=deletions")} == {"Dune"}


def test_the_filter_counts_evictions_apart_from_deletions(client, conn):
    _evicted(conn, "Dockside", "for:Brightwater")
    insert_audit_log(conn, media_item_id="m-gone", action="deleted", detail="Deleted: Dune")

    options = client.get("/api/history/menu?menu=action").json()["options"]

    counts = {o["value"]: o["count"] for o in options}
    assert (counts["evictions"], counts["deletions"]) == (1, 1)
    assert [o["label"] for o in options if o["value"] == "evictions"] == ["Evictions"]


def test_a_stopped_disk_says_why_and_is_no_title(client, conn):
    insert_audit_log(
        conn, media_item_id="_disk:/media/tv", action="eviction_stopped", detail="no_rise"
    )
    insert_audit_log(
        conn, media_item_id="_disk:/media/tv", action="eviction_stopped", detail="untrusted"
    )

    untrusted, no_rise = _items(client)

    assert {no_rise["line_title"], untrusted["line_title"]} == {"/media/tv"}
    assert no_rise["summary"] == (
        "Free space did not rise after a title was evicted; something else may have used it"
    )
    assert untrusted["summary"].startswith("The disk could not be trusted")
    labels = set(_fields(no_rise))
    assert {"Disk", "Why"} <= labels
    assert not {"Title", "Library number"} & labels
    assert _items(client, "title=/media/tv") == []


def test_a_download_waiting_for_space_is_listed_under_its_title(client, conn):
    insert_audit_log(
        conn,
        media_item_id="_disk:/media/movies",
        action="eviction_waiting",
        detail="for:Paper Lanterns",
    )

    [item] = _items(client, "title=Paper Lanterns")

    assert item["line_title"] == "Paper Lanterns"
    assert item["summary"] == "Not enough can be evicted on /media/movies to make room for it"


def test_reaching_the_limit_says_what_waits(client, conn):
    insert_audit_log(
        conn, media_item_id="_disk:/media/tv", action="eviction_limit", detail="keep_free:/media/tv"
    )

    [item] = _items(client)

    assert item["line_title"] == "/media/tv"
    assert (
        item["summary"] == "Keeping 20 GB free waits until tomorrow, or until an admin allows more"
    )


@pytest.fixture
def shared_disk(monkeypatch):
    """One disk holding /media/tv and /media/anime, keyed by the first of them."""
    disk = LibraryDisk(
        "/media/anime",
        ("1", "2"),
        ("/media/anime", "/media/tv"),
        4000,
        900,
        True,
        label="TV & Anime",
    )
    monkeypatch.setattr("mediaman.web.routes.history.library_disks", lambda conn: [disk])


def test_a_disk_is_named_by_what_it_holds_not_by_its_key(client, conn, shared_disk):
    insert_audit_log(
        conn,
        media_item_id="_disk:/media/anime",
        action="eviction_limit",
        detail="keep_free:/media/anime",
    )
    _evicted(conn, "Windward", "keep_free:/media/anime")

    limit, evicted = sorted(_items(client), key=lambda i: i["action"] != "eviction_limit")

    assert limit["line_title"] == "TV & Anime"
    assert _fields(evicted)["Kept free"].endswith("on TV & Anime")
    assert "/media/anime" not in str(_items(client))


def test_a_disk_that_is_gone_keeps_the_key_its_row_stored(client, conn, shared_disk):
    insert_audit_log(
        conn, media_item_id="_disk:/old/disk", action="eviction_limit", detail="keep_free:/old/disk"
    )

    [item] = _items(client)

    assert item["line_title"] == "/old/disk"


def test_an_admin_allowing_more_names_the_admin_and_the_size(client, conn):
    insert_audit_log(
        conn,
        media_item_id="_disk:/media/tv",
        action="eviction_allowed",
        detail=f"allowed:{250 * GB}",
        actor="admin",
    )

    [item] = _items(client)

    assert (item["line_title"], item["who"]["name"]) == ("250 GB more", "admin")
    assert _fields(item)["Allowed"] == "250 GB more today"


@pytest.mark.parametrize(
    ("count", "said"), [("15", "15 scheduled deletions"), ("1", "1 scheduled deletion")]
)
def test_the_upgrade_says_how_many_scheduled_deletions_it_called_off(client, conn, count, said):
    insert_audit_log(conn, media_item_id="_upgrade", action="deletions_called_off", detail=count)

    [item] = _items(client)

    assert item["line_title"] == said
    assert item["summary"] == "Titles are now evicted only when a disk needs the room"
    assert _fields(item)["Titles"] == f"{count}, none of them deleted"


def _removed(conn, audit_id: int, **identity) -> None:
    conn.execute(
        "INSERT INTO deleted_media (audit_id, media_type, tmdb_id, tvdb_id, season_number, title)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (
            audit_id,
            identity.get("media_type", "movie"),
            identity.get("tmdb_id"),
            identity.get("tvdb_id"),
            identity.get("season_number"),
            identity["title"],
        ),
    )
    conn.commit()


def test_a_title_the_scan_has_pruned_is_still_named_with_its_season(client, conn):
    audit_id = insert_audit_log(
        conn, media_item_id="gone-1", action="evicted", detail="for:Brightwater"
    )
    _removed(conn, audit_id, media_type="tv_season", title="Dockside", season_number=2)

    [item] = _items(client)

    assert item["line_title"] == "Dockside · Season 2"
    assert [i["id"] for i in _items(client, "title=Dockside · Season 2")] == [audit_id]


def test_a_pruned_specials_season_is_named_specials_not_season_0(client, conn):
    audit_id = insert_audit_log(
        conn, media_item_id="gone-2", action="evicted", detail="for:Brightwater"
    )
    _removed(conn, audit_id, media_type="tv_season", title="Dockside", season_number=0)

    [item] = _items(client)

    assert item["line_title"] == "Dockside · Specials"
    assert [i["id"] for i in _items(client, "title=Dockside · Specials")] == [audit_id]


def test_an_eviction_says_where_it_was_watched_last_and_whether_it_can_come_back(
    client, conn, tmp_path
):
    folder = tmp_path / "tv"
    (folder / "Dockside" / "Season 2").mkdir(parents=True)
    (folder / "Dockside" / "Season 2" / "e1.mkv").write_text("x")
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES ('plex_libraries', '[\"2\"]', '2026')"
    )
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES ('disk_thresholds', ?, '2026')",
        (f'{{"2": {{"path": "{folder}", "threshold": 80}}}}',),
    )
    audit_id = insert_audit_log(
        conn,
        media_item_id="gone-1",
        action="evicted",
        detail="for:Brightwater",
        space_reclaimed_bytes=11 * GB,
    )
    _removed(conn, audit_id, media_type="tv_season", title="Dockside", season_number=2)
    conn.execute(
        "INSERT INTO pruned_watches (media_item_id, file_path, last_watched_at)"
        " VALUES ('gone-1', ?, '2024-12-03T10:00:00+00:00')",
        (str(folder / "Dockside" / "Season 2"),),
    )
    conn.execute(
        "INSERT INTO copy_checks (media_item_id, checked_at, found)"
        " VALUES ('gone-1', '2026-12-10T08:00:00+00:00', 1)"
    )
    conn.commit()

    [item] = _items(client)

    assert item["summary"] == "To make room for Brightwater\u00a0·\u00a011\u00a0GB freed on tv"
    fields = _fields(item)
    assert fields["Last watched by anyone"] == "3\u00a0Dec 2024"
    assert fields["Can be downloaded again"] == "Yes: a copy was found on 10\u00a0Dec"
    assert fields["Room was for"] == "Brightwater on tv"
    assert fields["Freed"] == "11 GB"


def test_a_title_still_in_the_library_with_no_watch_was_never_watched(client, conn):
    _evicted(conn, "Windward", "for:Brightwater")

    [item] = _items(client)

    assert _fields(item)["Last watched by anyone"] == "Never"
    assert "Can be downloaded again" not in _fields(item)


def test_the_details_of_eviction_lines_carry_no_library_or_event_numbers(client, conn):
    _evicted(conn, "Windward", "for:Brightwater")
    insert_audit_log(
        conn, media_item_id="_disk:/media/tv", action="eviction_stopped", detail="no_rise"
    )

    for item in _items(client):
        labels = set(_fields(item))
        assert not {"Library number", "Plex number", "Event number"} & labels
        assert "Recorded as" in labels


def test_a_title_downloaded_again_says_when_it_was_evicted(client, conn):
    audit_id = insert_audit_log(
        conn,
        media_item_id="m-1",
        action="evicted",
        detail="keep_free:/media/movies",
        created_at="2026-12-09T17:01:41+00:00",
    )
    _removed(conn, audit_id, title="Copper Lane", tmdb_id=99)
    insert_audit_log(
        conn,
        media_item_id="tmdb:99",
        action="re_downloaded",
        detail="Re-downloaded 'Copper Lane' by ana",
        actor="ana",
        created_at="2026-12-12T13:02:09+00:00",
    )

    [again] = _items(client, "action=downloads")

    assert again["summary"] == "It was evicted on 9\u00a0December"
    assert _fields(again)["Evicted"].startswith("2026-12-09 17:01:41")


def test_a_title_an_admin_deleted_after_its_eviction_was_not_evicted_when_downloaded_again(
    client, conn
):
    evicted = insert_audit_log(
        conn, media_item_id="m-1", action="evicted", detail="keep_free:/media/movies"
    )
    _removed(conn, evicted, title="Copper Lane", tmdb_id=99)
    deleted = insert_audit_log(
        conn, media_item_id="m-1", action="deleted", detail="Deleted: Copper Lane"
    )
    _removed(conn, deleted, title="Copper Lane", tmdb_id=99)
    insert_audit_log(
        conn,
        media_item_id="tmdb:99",
        action="re_downloaded",
        detail="Re-downloaded 'Copper Lane' by ana",
    )

    [again] = _items(client, "action=downloads")

    assert again["summary"] == ""


def test_a_disk_that_stopped_because_free_space_did_not_rise_waits_for_an_admin(client, conn):
    insert_audit_log(
        conn, media_item_id="_disk:/media/tv", action="eviction_stopped", detail="no_rise"
    )

    [item] = _items(client)

    assert _fields(item)["Until"] == "An admin checks the disk again"


def test_an_admin_having_a_disk_checked_again_is_an_eviction_event_of_that_disk(client, conn):
    insert_audit_log(
        conn,
        media_item_id="_disk:/media/tv",
        action="eviction_resumed",
        detail="check_again",
        actor="admin",
    )

    [item] = _items(client, "action=evictions")

    assert (item["line_title"], item["who"]["name"]) == ("/media/tv", "admin")
    fields = _fields(item)
    assert (fields["Disk"], fields["Event"]) == ("/media/tv", "Disk to be checked again")
    assert not {"Title", "Details"} & set(fields)


def test_an_admin_having_room_made_names_the_admin_and_what_it_was_for(client, conn):
    insert_audit_log(
        conn,
        media_item_id="_disk:/media/tv",
        action="room_asked",
        detail="for:Brightwater",
        actor="admin",
    )

    [item] = _items(client, "action=evictions")

    assert (item["line_title"], item["who"]["name"]) == ("Brightwater", "admin")
    fields = _fields(item)
    assert fields["Room for"] == "Brightwater"
    assert not {"Title", "Details", "Disk"} & set(fields)
    assert "/media" not in item["summary"]


def test_a_title_removed_at_an_admins_press_is_told_as_their_doing_with_no_folder(client, conn):
    insert_audit_log(
        conn,
        media_item_id="gone1",
        action="evicted",
        detail="for:Brightwater",
        actor="admin",
        space_reclaimed_bytes=9 * GB,
    )
    conn.execute(
        "INSERT INTO eviction_facts (audit_id, disk_key, need_bytes, for_title, keep_free_bytes)"
        " SELECT id, '/media/tv', ?, 'Brightwater', 0 FROM audit_log WHERE action = 'evicted'",
        (8 * GB,),
    )
    conn.commit()

    [item] = _items(client, "action=evictions")

    assert item["who"]["name"] == "admin"
    assert item["summary"].startswith("To make room for Brightwater")
    assert _fields(item)["Event"] == "Removed to make room"
    assert "/media" not in str([item["summary"], item["fields"]])


def test_a_disk_mediaman_can_read_again_says_eviction_goes_on_there(client, conn):
    insert_audit_log(
        conn, media_item_id="_disk:/media/tv", action="eviction_resumed", detail="trusted"
    )

    [item] = _items(client, "action=evictions")

    assert item["who"]["name"] != "admin"
    assert "read again" in item["summary"]
    assert "read again" in _fields(item)["Event"]


def _view(conn, action, media_item_id, detail, *, raw=None, gb=11):
    audit_id = insert_audit_log(
        conn,
        media_item_id=media_item_id,
        action=action,
        detail=detail,
        space_reclaimed_bytes=gb * GB if action == "evicted" else None,
    )
    facts = eviction_facts(raw, "", recorded_facts(conn, [audit_id]).get(audit_id))
    return describe(
        event_id=audit_id,
        action=action,
        action_label=action,
        detail=detail,
        actor=None,
        created_at="2026-12-12T12:13:41+00:00",
        is_security=False,
        title="Dockside · Season 2",
        media_item_id=media_item_id,
        plex_rating_key=None,
        space_impact=f"{gb}.0 GB" if action == "evicted" else "",
        keep_free_gb=20,
        facts=facts,
    )


def _record(conn, **facts):
    audit_id = conn.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM audit_log").fetchone()[0]
    columns = ", ".join(facts)
    conn.execute(
        f"INSERT INTO eviction_facts (audit_id, {columns}) VALUES (?{', ?' * len(facts)})",
        (audit_id, *facts.values()),
    )
    conn.commit()


def _labels(view) -> dict[str, str]:
    return {f["label"]: f["value"] for f in view.fields}


def test_an_eviction_says_the_free_space_before_and_after_and_how_much_room_was_needed(conn):
    _record(
        conn,
        disk_key="/media/tv",
        need_bytes=41 * GB,
        free_before_bytes=20 * GB,
        free_after_bytes=31 * GB,
        for_title="Brightwater · Season 2",
    )

    view = _view(conn, "evicted", "m-1", "for:Brightwater · Season 2")

    fields = _labels(view)
    assert fields["Freed"] == "11 GB (20 GB free before, 31 GB after)"
    assert fields["Room was for"] == "Brightwater · Season 2, 41 GB on /media/tv"
    assert (
        view.summary
        == "To make room for Brightwater\u00a0·\u00a0Season 2\u00a0·\u00a011\u00a0GB freed on /media/tv"
    )


def test_an_eviction_with_nothing_recorded_beside_it_leaves_those_parts_out(conn):
    view = _view(conn, "evicted", "m-1", "for:Brightwater")

    fields = _labels(view)
    assert (fields["Freed"], fields["Room was for"]) == ("11 GB", "Brightwater")


def test_a_download_waiting_for_space_says_how_much_it_needs(conn):
    _record(conn, disk_key="/media/movies", need_bytes=38 * GB, for_title="Paper Lanterns")

    view = _view(conn, "eviction_waiting", "_disk:/media/movies", "for:Paper Lanterns")

    assert view.summary.startswith("Needs 38 GB on /media/movies, ")
    assert _labels(view)["Needs"] == "38 GB on /media/movies"


def test_a_download_held_by_the_limit_says_how_much_it_needs(conn):
    _record(conn, disk_key="/media/movies", need_bytes=38 * GB, for_title="Paper Lanterns")

    view = _view(conn, "eviction_limit", "_disk:/media/movies", "for:Paper Lanterns")

    assert view.summary == (
        "Needs 38 GB on /media/movies, more than was left of that day’s limit there"
    )


def test_with_no_place_of_the_viewer_s_the_last_watch_is_its_date(conn):
    raw = EvictedFacts(last_watched="2024-12-03T10:00:00+00:00")

    view = _view(conn, "evicted", "m-2", "for:B", raw=raw)

    assert _labels(view)["Last watched by anyone"] == "3\u00a0Dec 2024"


def _place(conn, username, media_id, *, minutes, at, rating_key="rk"):
    conn.execute(
        "INSERT OR IGNORE INTO admin_users (username, password_hash, created_at)"
        " VALUES (?, 'x', '2020-01-01T00:00:00+00:00')",
        (username,),
    )
    conn.execute(
        "INSERT INTO pruned_progress (username, rating_key, media_item_id, position_s, duration_s,"
        " watched, credited_at, updated_at, pruned_at, file_path)"
        " VALUES (?, ?, ?, ?, 7200, 0, ?, ?, ?, '/f')",
        (username, rating_key, media_id, minutes * 60 + 5, at, at, at),
    )
    conn.commit()


def _evicted_with_facts(conn) -> int:
    audit_id = insert_audit_log(
        conn,
        media_item_id="gone-1",
        action="evicted",
        detail="for:Brightwater",
        space_reclaimed_bytes=11 * GB,
    )
    _removed(conn, audit_id, title="Lantern Keepers")
    conn.execute(
        "INSERT INTO eviction_facts (audit_id, disk_key, need_bytes, free_before_bytes,"
        " free_after_bytes, for_title) VALUES (?, '/media/tv', ?, ?, ?, 'Brightwater')",
        (audit_id, 41 * GB, 20 * GB, 31 * GB),
    )
    conn.execute(
        "INSERT INTO pruned_watches (media_item_id, file_path, last_watched_at)"
        " VALUES ('gone-1', '/f', '2026-11-01T10:00:00+00:00')"
    )
    conn.commit()
    return audit_id


def _me(conn) -> str:
    return conn.execute("SELECT username FROM admin_users").fetchone()[0]


def test_the_history_json_carries_the_recorded_facts_and_the_viewer_s_latest_place(client, conn):
    _evicted_with_facts(conn)
    _place(conn, _me(conn), "gone-1", minutes=41, at="2026-11-20T10:00:00+00:00")
    insert_audit_log(
        conn,
        media_item_id="_disk:/media/movies",
        action="eviction_waiting",
        detail="for:Paper Lanterns",
    )
    waiting_id = conn.execute("SELECT MAX(id) FROM audit_log").fetchone()[0]
    conn.execute(
        "INSERT INTO eviction_facts (audit_id, need_bytes) VALUES (?, ?)", (waiting_id, 38 * GB)
    )
    conn.commit()

    waiting, evicted = _items(client)

    fields = _fields(evicted)
    assert fields["Freed"] == "11 GB (20 GB free before, 31 GB after)"
    assert fields["Room was for"] == "Brightwater, 41 GB on /media/tv"
    assert fields["Last watched by anyone"] == "20\u00a0Nov 2026, by you (41 minutes in)"
    assert _fields(waiting)["Needs"] == "38 GB on /media/movies"


def test_a_later_watch_by_someone_else_is_told_without_the_viewer_s_place(client, conn):
    _evicted_with_facts(conn)
    _place(conn, _me(conn), "gone-1", minutes=41, at="2026-11-20T10:00:00+00:00")
    _place(conn, "sam", "gone-1", minutes=10, at="2026-11-25T10:00:00+00:00", rating_key="rk2")

    [item] = _items(client)

    assert _fields(item)["Last watched by anyone"] == "25\u00a0Nov 2026"


def test_a_place_older_than_the_last_watch_on_record_is_not_told(client, conn):
    _evicted_with_facts(conn)
    _place(conn, _me(conn), "gone-1", minutes=41, at="2026-10-01T10:00:00+00:00")

    [item] = _items(client)

    assert _fields(item)["Last watched by anyone"] == "1\u00a0Nov 2026"


def test_a_stop_names_the_title_whose_eviction_freed_no_space(client, conn):
    audit_id = insert_audit_log(
        conn, media_item_id="_disk:/media/tv", action="eviction_stopped", detail="no_rise"
    )
    conn.execute(
        "INSERT INTO eviction_facts (audit_id, disk_key, keep_free_bytes, evicted_title)"
        " VALUES (?, '/media/tv', 0, 'Dockside · Season 2')",
        (audit_id,),
    )
    conn.commit()

    (stopped,) = _items(client)

    assert (
        stopped["summary"]
        == "Free space did not rise after Dockside\u00a0·\u00a0Season 2 was evicted;"
        " something else may have used it"
    )
    assert _fields(stopped)["Why"] == stopped["summary"]


@pytest.fixture
def utc_process(monkeypatch):
    """A process whose own zone is UTC, as in a slim container with no system zone data."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_the_day_a_title_was_evicted_is_told_in_the_scan_time_zone(client, conn, utc_process):
    insert_settings(conn, scan_timezone="America/New_York")
    # 02:00 UTC on 10 December is still 9 December in New York.
    audit_id = insert_audit_log(
        conn,
        media_item_id="m-1",
        action="evicted",
        detail="keep_free:/media/movies",
        created_at="2026-12-10T02:00:00+00:00",
    )
    _removed(conn, audit_id, title="Copper Lane", tmdb_id=99)
    insert_audit_log(
        conn,
        media_item_id="tmdb:99",
        action="re_downloaded",
        detail="Re-downloaded 'Copper Lane' by ana",
        actor="ana",
        created_at="2026-12-12T13:02:09+00:00",
    )

    [again] = _items(client, "action=downloads")

    assert again["summary"] == "It was evicted on 9\u00a0December"


def test_a_day_is_told_in_the_zone_it_is_given(utc_process):
    facts = eviction_facts(
        EvictedFacts(last_watched="2026-06-02T02:00:00+00:00"),
        "",
        zone=ZoneInfo("America/New_York"),
    )

    assert facts.last_watched == "1\u00a0Jun 2026"
