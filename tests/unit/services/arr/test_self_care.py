"""The half-hourly look at Radarr and Sonarr, against stub services: what it tells Activity, the
commands it sends and the caps that keep it from looping."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import requests

from mediaman.services.arr import self_care
from mediaman.services.arr.self_care import care_lines, look_after_arrs, unmonitored_series

NOON = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
GB = 2**30


class StubArr:
    """Answers what a test sets; every command sent is kept."""

    def __init__(self) -> None:
        self.health: list[dict] = []
        self.roots: list[dict] = []
        self.disks: list[dict] = []
        self.queue: list[dict] = []
        self.history: list[dict] = []
        self.movies: list[dict] = []
        self.series: list[dict] = []
        self.sent: list[dict] = []
        self.down: set[str] = set()

    def _answer(self, path: str, value):
        if any(path.startswith(p) for p in self.down):
            raise requests.ConnectionError(path)
        return value

    def _get_list(self, path: str):
        lists = {"/api/v3/health": self.health, "/api/v3/rootfolder": self.roots}
        return self._answer(path, lists.get(path, self.disks))

    def _get_page(self, path: str):
        return self._answer(path, (self.history, len(self.history)))

    def get_queue(self):
        return self._answer("/api/v3/queue", self.queue)

    def get_movies(self):
        return self._answer("/api/v3/movie", self.movies)

    def get_series(self):
        return self._answer("/api/v3/series", self.series)

    def send_command(self, command):
        self.sent.append(dict(command))


@pytest.fixture
def arrs(monkeypatch):
    sonarr, radarr = StubArr(), StubArr()
    monkeypatch.setattr(self_care, "build_sonarr_from_db", lambda _c, _k: sonarr)
    monkeypatch.setattr(self_care, "build_radarr_from_db", lambda _c, _k: radarr)
    return sonarr, radarr


def run(conn, at: datetime) -> list[str]:
    look_after_arrs(conn, "k", now=at)
    return [c["line"] for c in care_lines(conn)]


def test_a_health_warning_is_told_from_its_second_poll_and_cleared_when_it_goes(conn, arrs):
    sonarr, _ = arrs
    sonarr.health = [
        {
            "source": "IndexerStatusCheck",
            "type": "error",
            "message": "All indexers are unavailable",
        },
        {"source": "IndexerStatusCheck", "type": "error", "message": "Again"},
        {"source": "UpdateCheck", "type": "notice", "message": "An update"},
    ]
    assert run(conn, NOON) == []
    said = run(conn, NOON + timedelta(minutes=30))
    assert said == ["Sonarr can’t reach any indexer, so nothing new will download."]
    assert care_lines(conn)[0]["needs_you"] is True
    sonarr.health = []
    assert run(conn, NOON + timedelta(hours=1)) == []
    # Back again, it waits a poll once more.
    sonarr.health = [{"source": "IndexerStatusCheck", "type": "error", "message": "x"}]
    assert run(conn, NOON + timedelta(hours=2)) == []


def test_a_read_that_fails_leaves_what_was_told(conn, arrs):
    sonarr, _ = arrs
    sonarr.health = [{"source": "RootFolderCheck", "type": "warning", "message": "Missing /tv"}]
    run(conn, NOON)
    run(conn, NOON + timedelta(minutes=30))
    sonarr.down = {"/api/v3/health"}
    assert run(conn, NOON + timedelta(hours=1)) == [
        "Sonarr can’t find a library folder, so new episodes can’t be imported."
    ]


def test_a_root_folder_low_on_space_is_told_by_size_or_share(conn, arrs):
    sonarr, radarr = arrs
    sonarr.roots = [{"path": "/tv", "freeSpace": 6 * GB}]
    sonarr.disks = [{"path": "/", "freeSpace": 6 * GB, "totalSpace": 20 * GB}]
    radarr.roots = [
        {"path": "/films/a", "freeSpace": 40 * GB},
        {"path": "/films/b", "freeSpace": 400 * GB},
    ]
    radarr.disks = [
        {"path": "/", "freeSpace": 1, "totalSpace": 1},
        {"path": "/films/a", "freeSpace": 40 * GB, "totalSpace": 1000 * GB},
        {"path": "/films/b", "freeSpace": 400 * GB, "totalSpace": 1000 * GB},
    ]
    assert run(conn, NOON) == [
        "Your TV folder has 6.0 GB left; new episodes will stop importing soon.",
        "Your film folder /films/a has 40.0 GB left; new films will stop importing soon.",
        "mediaman holds its own searches in Radarr until there is more room.",
        "mediaman holds its own searches in Sonarr until there is more room.",
    ]


def _blocked(
    state: str = "importBlocked",
    message: str = "Access to the path '/tv/Show' is denied.",
    tracked: str = "warning",
) -> dict:
    return {
        "status": "completed",
        "trackedDownloadState": state,
        "trackedDownloadStatus": tracked,
        "statusMessages": [{"title": "x", "messages": [message]}] if message else [],
        "downloadId": "ABC",
        "outputPath": "/downloads/Show.S01",
        "series": {"title": "Show"},
    }


def _cleared() -> dict:
    return _blocked(state="importPending", message="", tracked="ok")


def test_a_setup_fault_is_told_after_an_hour_and_scanned_at_most_three_times_once_cleared(
    conn, arrs
):
    sonarr, _ = arrs
    sonarr.queue = [_blocked()]
    assert run(conn, NOON) == []
    assert run(conn, NOON + timedelta(hours=1)) == [
        "Sonarr can’t move Show into your library: no permission on /tv/Show."
    ]
    assert sonarr.sent == []
    sonarr.queue = [_cleared()]
    for n in range(1, 6):
        run(conn, NOON + timedelta(hours=1, minutes=30 * n))
    assert (
        sonarr.sent
        == [
            {
                "name": "DownloadedEpisodesScan",
                "path": "/downloads/Show.S01",
                "downloadClientId": "ABC",
                "importMode": "Auto",
            }
        ]
        * 3
    )
    # Imported at last, it is forgotten.
    sonarr.queue = []
    run(conn, NOON + timedelta(hours=5))
    assert conn.execute("SELECT COUNT(*) FROM arr_care").fetchone()[0] == 0


def test_a_fault_that_clears_before_it_was_told_is_left_to_the_service(conn, arrs):
    sonarr, _ = arrs
    sonarr.queue = [_blocked()]
    run(conn, NOON)
    sonarr.queue = [_cleared()]
    run(conn, NOON + timedelta(minutes=30))
    assert sonarr.sent == []


def test_an_unreachable_download_client_is_told_once_after_an_hour(conn, arrs):
    sonarr, _ = arrs
    sonarr.queue = [{"status": "downloadClientUnavailable", "downloadId": "A"}]
    sonarr.health = [
        {"source": "DownloadClientCheck", "type": "error", "message": "Unable to communicate"}
    ]
    assert run(conn, NOON) == []
    assert run(conn, NOON + timedelta(minutes=30)) == []
    assert run(conn, NOON + timedelta(hours=1)) == [
        "Sonarr can’t reach the download client; downloads are on hold."
    ]


def test_a_title_failing_more_than_five_times_in_a_day_is_told(conn, arrs):
    sonarr, _ = arrs

    def failed(series_id, hours_ago, message="Unpacking failed"):
        return {
            "date": (NOON - timedelta(hours=hours_ago)).isoformat(),
            "seriesId": series_id,
            "series": {"title": f"Show {series_id}"},
            "data": {"message": message},
        }

    sonarr.history = [failed(1, h) for h in range(6)] + [failed(2, h) for h in range(5)]
    sonarr.history += [failed(2, 30), failed(2, 31)]  # yesterday's
    assert run(conn, NOON) == [
        "Downloads of Show 1 keep failing to unpack (6 in the last 24 hours);"
        " Sonarr keeps trying other copies."
    ]
    # Sonarr is mending it itself: an admin is called only once it has gone on for days.
    assert care_lines(conn)[0]["needs_you"] is False
    assert care_lines(conn)[0]["by"] == "Sonarr"
    sonarr.history = [failed(1, h - 48) for h in range(6)]
    run(conn, NOON + timedelta(days=2))
    told = care_lines(conn)[0]
    assert told["needs_you"] is True and "2 days" in told["line"]


def _in_plex(conn, *, radarr_id=None, sonarr_id=None):
    conn.execute(
        "INSERT INTO media_items (id, title, media_type, season_number, plex_library_id,"
        " plex_rating_key, added_at, file_path, file_size_bytes, radarr_id, sonarr_id)"
        " VALUES (?, 't', ?, ?, 1, 'k', '2026-01-01', '/x', 100, ?, ?)",
        (
            f"m{radarr_id}{sonarr_id}",
            "movie" if radarr_id else "season",
            None if radarr_id else 1,
            radarr_id,
            sonarr_id,
        ),
    )
    conn.commit()


def test_a_film_plex_has_but_radarr_misses_is_refreshed_daily_twice_then_left_to_an_admin(
    conn, arrs
):
    _, radarr = arrs
    _in_plex(conn, radarr_id=7)
    radarr.movies = [
        {"id": 7, "title": "Film", "monitored": True, "hasFile": False},
        {"id": 8, "title": "Other", "monitored": True, "hasFile": False},  # not in Plex
    ]
    run(conn, NOON)
    run(conn, NOON + timedelta(hours=12))
    assert radarr.sent == [{"name": "RefreshMovie", "movieIds": [7]}]
    for day in range(1, 5):
        said = run(conn, NOON + timedelta(days=day))
    assert radarr.sent == [{"name": "RefreshMovie", "movieIds": [7]}] * 2
    assert said == [
        "Plex has Film but Radarr still lists it as missing; check where Radarr looks for it."
    ]
    assert care_lines(conn)[0]["needs_you"] is True


def test_a_show_plex_has_but_sonarr_misses_is_rescanned_and_unmonitored_ones_are_noted(conn, arrs):
    sonarr, _ = arrs
    _in_plex(conn, sonarr_id=3)
    sonarr.series = [
        {
            "id": 3,
            "title": "Show",
            "monitored": True,
            "statistics": {"episodeFileCount": 0, "episodeCount": 8},
        },
        {"id": 4, "title": "Off", "monitored": False, "statistics": {}},
    ]
    said = run(conn, NOON)
    assert sonarr.sent == [{"name": "RescanSeries", "seriesId": 3}]
    assert said == [
        "Plex has Show but Sonarr listed it as missing; mediaman asked Sonarr to look again."
    ]
    assert unmonitored_series(conn) == {4}
    sonarr.series[1]["monitored"] = True
    run(conn, NOON + timedelta(minutes=30))
    assert unmonitored_series(conn) == set()


def test_one_pass_sends_a_service_no_more_than_its_budget(conn, arrs):
    _, radarr = arrs
    for movie_id in range(1, 9):
        _in_plex(conn, radarr_id=movie_id)
        radarr.movies.append({"id": movie_id, "title": "F", "monitored": True, "hasFile": False})
    run(conn, NOON)
    assert len(radarr.sent) == self_care.COMMANDS_PER_PASS


def test_a_service_no_longer_set_up_has_its_lines_cleared(conn, arrs, monkeypatch):
    sonarr, _ = arrs
    sonarr.roots = [{"path": "/tv", "freeSpace": GB}]
    assert run(conn, NOON)
    monkeypatch.setattr(self_care, "build_sonarr_from_db", lambda _c, _k: None)
    assert run(conn, NOON + timedelta(minutes=30)) == []


def test_a_card_of_a_show_sonarr_does_not_monitor_says_so(conn, arrs):
    from mediaman.services.downloads.download_queue import UNMONITORED_HINT, _mark_unmonitored

    sonarr, _ = arrs
    sonarr.series = [{"id": 4, "title": "Off", "monitored": False}]
    run(conn, NOON)
    searching = {
        "id": "sonarr:Off",
        "arr_id": 4,
        "state": "searching",
        "search_hint": "Searched 2×",
    }
    downloading = {"id": "sonarr:Off2", "arr_id": 4, "state": "downloading", "search_hint": ""}
    film = {"id": "radarr:Film", "arr_id": 4, "state": "searching", "search_hint": "Searched"}
    _mark_unmonitored(conn, [searching, downloading, film])
    assert searching["search_hint"] == UNMONITORED_HINT == "Not monitored in Sonarr"
    assert downloading["unmonitored"] is True and downloading["search_hint"] == ""
    assert "unmonitored" not in film


def test_a_service_low_on_space_has_mediamans_own_searches_held_and_says_so(
    conn, arrs, monkeypatch
):
    from types import SimpleNamespace

    from mediaman.services.arr import search_trigger as st

    sonarr, radarr = arrs
    sonarr.roots = [{"path": "/tv", "freeSpace": 2 * GB}]
    radarr.roots = [{"path": "/films", "freeSpace": 500 * GB}]
    said = run(conn, NOON)
    assert "mediaman holds its own searches in Sonarr until there is more room." in said
    assert not any("Radarr until" in line for line in said)
    held = [c for c in care_lines(conn) if "holds its own searches" in str(c["line"])]
    assert [c["by"] for c in held] == ["mediaman"]

    cards = [{"dl_id": "sonarr:Show", "arr_id": 3}, {"dl_id": "radarr:Film", "arr_id": 7}]
    fetched = SimpleNamespace(cards=cards, unreachable=())
    searched, partial = [], []
    monkeypatch.setattr(st, "fetch_arr_queue_result", lambda *a, **k: fetched)
    monkeypatch.setattr(st, "retry_stuck_imports", lambda *a: None)
    monkeypatch.setattr(st, "maybe_auto_abandon", lambda *a, **k: None)
    monkeypatch.setattr(
        st, "maybe_trigger_search", lambda _c, item, **k: searched.append(item["dl_id"])
    )
    monkeypatch.setattr(
        st, "_trigger_sonarr_partial_missing", lambda *a: partial.append(1) or set()
    )
    st.trigger_pending_searches(conn, "k")
    assert (searched, partial) == (["radarr:Film"], [])

    # Room again, the searches go on.
    sonarr.roots[0]["freeSpace"] = 500 * GB
    run(conn, NOON + timedelta(minutes=30))
    searched.clear()
    st.trigger_pending_searches(conn, "k")
    assert (searched, partial) == (["sonarr:Show", "radarr:Film"], [1])


def test_a_setup_warning_from_an_indexer_or_download_client_is_not_told_as_unreachable(conn, arrs):
    sonarr, _ = arrs
    sonarr.health = [
        {
            "source": "IndexerRssCheck",
            "type": "warning",
            "message": "No indexers available with RSS sync enabled",
        },
        {
            "source": "DownloadClientSortingCheck",
            "type": "warning",
            "message": "Download client SABnzbd has TV sorting enabled",
        },
        {"source": "IndexerStatusCheck", "type": "warning", "message": "Indexers unavailable: A"},
        {"source": "DownloadClientStatusCheck", "type": "error", "message": "All unavailable"},
    ]
    run(conn, NOON)
    said = run(conn, NOON + timedelta(hours=1))
    unreachable = [line for line in said if "can’t reach" in line]
    assert len(unreachable) == 2
    assert any("RSS sync" in line for line in said)
    assert any("TV sorting" in line for line in said)


def test_a_big_disk_with_a_small_share_but_plenty_of_room_is_not_low(conn, arrs):
    sonarr, _ = arrs
    sonarr.roots = [{"path": "/tv"}]
    sonarr.disks = [{"path": "/", "freeSpace": 400 * GB, "totalSpace": 10_000 * GB}]
    assert run(conn, NOON) == []
    assert self_care.searches_paused(conn) == set()


def test_a_folder_is_low_by_what_is_available_not_by_what_is_free(conn, arrs, monkeypatch):
    sonarr, radarr = arrs
    sonarr.roots = [{"path": "/tv", "freeSpace": 400 * GB}]
    sonarr.disks = [{"path": "/", "freeSpace": 400 * GB, "totalSpace": 1000 * GB}]
    radarr.roots = [{"path": "/films", "freeSpace": 2 * GB}]
    radarr.disks = [{"path": "/", "freeSpace": 2 * GB, "totalSpace": 1000 * GB}]
    available = {"/tv": 3 * GB, "/films": 300 * GB}
    monkeypatch.setattr(self_care, "available_on", lambda _c, _k, paths, **kw: available[paths[0]])

    said = run(conn, NOON)

    assert "Your TV folder has 3.0 GB left; new episodes will stop importing soon." in said
    assert not any("film folder" in line for line in said)
    assert self_care.searches_paused(conn) == {"sonarr"}


def test_a_folder_on_no_library_disk_is_judged_by_the_free_space_the_service_reports(
    conn, arrs, monkeypatch
):
    sonarr, _ = arrs
    sonarr.roots = [{"path": "/tv", "freeSpace": 2 * GB}]
    monkeypatch.setattr(self_care, "available_on", lambda *a, **k: None)

    assert run(conn, NOON) == [
        "Your TV folder has 2.0 GB left; new episodes will stop importing soon.",
        "mediaman holds its own searches in Sonarr until there is more room.",
    ]


def _evicting_onto(conn, monkeypatch, *disks):
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES ('eviction_mode', '\"on\"', 'x')"
    )
    monkeypatch.setattr(self_care, "library_disks", lambda _conn: list(disks))


def _tv_disk(*, trusted=True):
    from mediaman.services.eviction.disks import LibraryDisk

    return LibraryDisk("/media/tv", ("2",), ("/media/tv",), 4000 * GB, 0, trusted)


def _held_for_space() -> dict:
    record = _blocked(message="Not enough free space")
    record["series"]["path"] = "/tv/Show"
    return record


def test_an_import_held_for_lack_of_space_is_not_told_nor_scanned_again(conn, arrs, monkeypatch):
    _evicting_onto(conn, monkeypatch, _tv_disk())
    sonarr, _ = arrs
    sonarr.queue = [_held_for_space()]
    assert run(conn, NOON) == []
    assert run(conn, NOON + timedelta(hours=2)) == []
    sonarr.queue = [_cleared()]
    run(conn, NOON + timedelta(hours=3))
    assert sonarr.sent == []


def test_an_import_held_for_lack_of_space_on_a_disk_eviction_does_not_manage_is_told(
    conn, arrs, monkeypatch
):
    # A library with no folder set is never evicted, so nothing makes room on its disk.
    from mediaman.services.eviction.disks import LibraryDisk

    films = LibraryDisk("/media/films", ("1",), ("/media/films",), 9000 * GB, 0, True)
    _evicting_onto(conn, monkeypatch, films)
    sonarr, _ = arrs
    sonarr.queue = [_held_for_space()]
    sonarr.disks = [{"path": "/tv", "freeSpace": 0, "totalSpace": 4000 * GB}]
    assert run(conn, NOON) == []
    assert run(conn, NOON + timedelta(hours=1)) == [
        "Sonarr can’t move Show into your library: the disk is full."
    ]


def test_an_import_held_on_an_untrusted_library_disk_is_told(conn, arrs, monkeypatch):
    _evicting_onto(conn, monkeypatch, _tv_disk(trusted=False))
    sonarr, _ = arrs
    sonarr.queue = [_held_for_space()]
    run(conn, NOON)
    assert run(conn, NOON + timedelta(hours=1)) == [
        "Sonarr can’t move Show into your library: the disk is full."
    ]


@pytest.mark.parametrize("mode", ["trial", "off"])
def test_an_import_held_for_lack_of_space_is_told_where_nothing_makes_room(conn, arrs, mode):
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES ('eviction_mode', ?, 'x')",
        (f'"{mode}"',),
    )
    sonarr, _ = arrs
    sonarr.queue = [_blocked(message="Not enough free space")]
    assert run(conn, NOON) == []
    assert run(conn, NOON + timedelta(hours=1)) == [
        "Sonarr can’t move Show into your library: the disk is full."
    ]


def test_a_folder_is_not_measured_against_a_disk_whose_path_only_starts_the_same(conn, arrs):
    sonarr, _ = arrs
    sonarr.roots = [{"path": "/data2/tv", "freeSpace": 20 * GB}]
    sonarr.disks = [{"path": "/data", "freeSpace": 9000 * GB, "totalSpace": 100_000 * GB}]
    assert run(conn, NOON) == []


def test_a_title_missing_in_radarr_is_said_to_be_looked_at_again_only_when_it_was_asked(conn, arrs):
    _, radarr = arrs
    for movie_id in range(1, 9):
        _in_plex(conn, radarr_id=movie_id)
        radarr.movies.append(
            {"id": movie_id, "title": f"F{movie_id}", "monitored": True, "hasFile": False}
        )
    said = run(conn, NOON)
    asked = [line for line in said if "asked Radarr" in line]
    assert len(asked) == len(radarr.sent) == self_care.COMMANDS_PER_PASS
    assert len(said) == 8


def test_a_fault_seen_a_hair_under_the_hour_at_the_second_pass_is_told_then(conn, arrs):
    sonarr, _ = arrs
    sonarr.queue = [_blocked()]
    run(conn, NOON)
    assert run(conn, NOON + timedelta(minutes=59, seconds=59)) != []


def test_once_three_scans_have_not_imported_a_download_an_admin_is_told(conn, arrs):
    sonarr, _ = arrs
    sonarr.queue = [_blocked()]
    run(conn, NOON)
    run(conn, NOON + timedelta(hours=1))
    sonarr.queue = [_cleared()]
    for n in range(1, 5):
        said = run(conn, NOON + timedelta(hours=1, minutes=30 * n))
    assert len(sonarr.sent) == 3
    assert care_lines(conn) == [{"line": said[0], "needs_you": True, "by": "mediaman"}]
    assert "Show" in said[0] and "3 times" in said[0]


def test_a_cleared_fault_now_failed_is_left_to_the_stuck_import_retries(conn, arrs):
    sonarr, _ = arrs
    sonarr.queue = [_blocked()]
    run(conn, NOON)
    run(conn, NOON + timedelta(hours=1))
    sonarr.queue = [_blocked(message="No files found are eligible for import")]
    run(conn, NOON + timedelta(hours=1, minutes=30))
    assert sonarr.sent == []


def test_an_owner_is_told_what_to_do_once_an_import_or_a_download_has_been_stuck_for_long(
    conn, arrs
):
    sonarr, _ = arrs
    sonarr.queue = [_blocked()]
    run(conn, NOON)
    run(conn, NOON + timedelta(hours=1))
    sonarr.queue = [_cleared()]
    for n in range(1, 5):
        said = run(conn, NOON + timedelta(hours=1, minutes=30 * n))
    assert "Import it by hand in Sonarr's Activity" in said[0]


def _failures(count, *, hours_ago=0, series_id=1):
    return [
        {
            "date": (NOON - timedelta(hours=hours_ago + h)).isoformat(),
            "seriesId": series_id,
            "series": {"title": f"Show {series_id}"},
            "data": {"message": "No seeders"},
        }
        for h in range(count)
    ]


def test_a_title_failing_for_two_days_is_told_what_to_do_next(conn, arrs):
    sonarr, _ = arrs
    sonarr.history = _failures(6, hours_ago=48)
    run(conn, NOON - timedelta(days=2))
    sonarr.history = _failures(6)
    said = run(conn, NOON)
    assert "for 2 days" in said[0]
    assert "Pick a different release in Sonarr, or remove the title." in said[0]


def test_a_title_that_dips_to_a_few_failures_keeps_its_clock(conn, arrs):
    sonarr, _ = arrs
    sonarr.history = _failures(6)
    run(conn, NOON)
    sonarr.history = _failures(3)
    assert run(conn, NOON + timedelta(hours=12)) == []
    sonarr.history = _failures(6, hours_ago=-48)
    assert run(conn, NOON + timedelta(days=2))[0].count("for 2 days") == 1
    assert care_lines(conn)[0]["needs_you"] is True


def test_a_title_with_no_failure_for_a_day_starts_its_clock_again(conn, arrs):
    sonarr, _ = arrs
    sonarr.history = _failures(6)
    run(conn, NOON)
    sonarr.history = []
    run(conn, NOON + timedelta(hours=12))
    assert conn.execute("SELECT COUNT(*) FROM arr_care").fetchone()[0] == 0


def test_a_long_health_message_is_cut_on_a_word_and_the_line_ends_properly(conn, arrs):
    sonarr, _ = arrs
    message = " ".join(f"word{n}" for n in range(60))
    sonarr.health = [{"source": "IndexerRssCheck", "type": "warning", "message": message}]
    run(conn, NOON)
    line = run(conn, NOON + timedelta(minutes=30))[0]
    shown = line.split("check: ", 1)[1]
    assert shown.endswith("…") and not shown.endswith(" …")
    assert shown[:-1].split()[-1] in message.split()
    sonarr.health = [{"source": "IndexerRssCheck", "type": "warning", "message": "Short one"}]
    run(conn, NOON + timedelta(hours=1))
    assert run(conn, NOON + timedelta(hours=2))[0].endswith("Short one.")


def test_a_folder_with_no_room_at_all_is_said_to_have_no_space_left(conn, arrs):
    sonarr, _ = arrs
    sonarr.roots = [{"path": "/tv", "freeSpace": 0}]
    assert run(conn, NOON)[0].startswith("Your TV folder has no space left;")


def test_a_windows_drive_is_matched_with_either_slash_and_any_case_of_its_letter(conn, arrs):
    assert self_care._on("d:\\TV\\Shows", "D:\\")
    assert self_care._on("D:/tv", "d:\\")
    assert not self_care._on("D:\\TV2", "D:\\TV")
    sonarr, _ = arrs
    sonarr.roots = [{"path": "d:\\tv"}]
    sonarr.disks = [{"path": "D:\\", "freeSpace": 5 * GB, "totalSpace": 100 * GB}]
    assert "Your TV folder has 5.0 GB left" in run(conn, NOON)[0]
