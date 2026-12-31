"""Plex partial scans: path scans only, debounced, rate limited, held while refreshing."""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from mediaman.domain.engine import config_store
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.importing import plex_scan
from mediaman.domain.engine.importing.plex_scan import PlexScanner, Section, section_for
from mediaman.domain.engine.library import plex_paths, store
from tests.helpers.factories import insert_settings

START = datetime(2026, 1, 1, 12, 0, tzinfo=UTC).timestamp()


class _Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> float:
        return self.now


class _Server:
    def __init__(self) -> None:
        self.libraries = {"1": ["/media/tv"], "2": ["/media/movies"]}
        self.refreshing: set[str] = set()
        self.calls: list[str] = []
        self.fail = False

    def query(self, path: str):
        self.calls.append(path)
        if path != "/library/sections":
            if self.fail:
                raise requests.ConnectionError("down")
            return None
        root = ET.Element("MediaContainer")
        for key, paths in self.libraries.items():
            node = ET.SubElement(
                root, "Directory", key=key, refreshing="1" if key in self.refreshing else "0"
            )
            for path_ in paths:
                ET.SubElement(node, "Location", path=path_)
        return root

    def refreshes(self) -> list[tuple[str, str]]:
        """(section id, folder) of each refresh asked for."""
        found = []
        for call in self.calls:
            if call != "/library/sections":
                url = urlsplit(call)
                assert url.path.endswith("/refresh")
                found.append((url.path.split("/")[3], parse_qs(url.query)["path"][0]))
        return found


class _Plex:
    def __init__(self, server: _Server) -> None:
        self.server = server


@pytest.fixture
def server():
    return _Server()


@pytest.fixture
def clock():
    return _Clock()


@pytest.fixture
def scanner(conn, server, clock):
    return PlexScanner(lambda: conn, lambda _conn: _Plex(server), clock=clock)


def _states(conn):
    return [r[0] for r in conn.execute("SELECT state FROM engine_plex_scans ORDER BY id")]


def test_a_folder_maps_to_the_library_whose_folder_holds_it_never_to_the_library_itself():
    sections = {
        "1": Section("1", ("/media/tv",), False),
        "2": Section("2", ("/media/tv/anime",), False),
    }
    assert section_for(sections, "/media/tv/Show/Season 1") == "1"
    assert section_for(sections, "/media/tv/anime/Show") == "2"
    assert section_for(sections, "/media/tv") is None
    assert section_for(sections, "/media/tvx/Show") is None
    assert section_for(sections, "/elsewhere/Show") is None


def test_a_scan_asks_plex_for_that_folder_only_after_the_debounce(scanner, conn, server, clock):
    assert scanner.request("/media/tv/Show A/Season 1") is not None
    clock.now += 4.9
    assert scanner.send_due() is False
    assert server.refreshes() == []
    clock.now += 0.2
    assert scanner.send_due() is True
    assert server.refreshes() == [("1", "/media/tv/Show A/Season 1")]
    assert _states(conn) == ["sent"]


def test_requests_for_one_folder_inside_the_debounce_make_one_scan(scanner, conn, server, clock):
    scanner.request("/media/tv/Show A")
    clock.now += 2
    scanner.request("/media/tv/Show A/")
    clock.now += 4
    scanner.send_due()
    clock.now += 60
    assert scanner.send_due() is False
    assert server.refreshes() == [("1", "/media/tv/Show A")]


def test_at_most_one_scan_goes_out_per_gap_whatever_the_sections(scanner, server, clock):
    scanner.request("/media/tv/Show A")
    scanner.request("/media/movies/Film B (2020)")
    clock.now += 5
    assert scanner.send_due() is True
    clock.now += 9.9
    assert scanner.send_due() is False
    clock.now += 0.2
    assert scanner.send_due() is True
    assert [f for _, f in server.refreshes()] == ["/media/tv/Show A", "/media/movies/Film B (2020)"]


def test_a_scan_waits_while_its_section_refreshes_and_another_section_goes_first(
    scanner, conn, server, clock
):
    scanner.request("/media/tv/Show A")
    scanner.request("/media/movies/Film B (2020)")
    server.refreshing = {"1"}
    clock.now += 5
    assert scanner.send_due() is True
    assert server.refreshes() == [("2", "/media/movies/Film B (2020)")]
    clock.now += 10
    assert scanner.send_due() is False
    assert _states(conn) == ["planned", "sent"]
    server.refreshing = set()
    assert scanner.send_due() is True
    assert _states(conn) == ["sent", "sent"]


def test_a_pack_scans_its_first_episode_folder_and_then_its_end_folder(scanner, server, clock):
    scanner.request("/media/tv/Show A/Season 1")
    clock.now += 5
    scanner.send_due()
    scanner.request("/media/tv/Show A")
    clock.now += 10
    scanner.send_due()
    assert [f for _, f in server.refreshes()] == ["/media/tv/Show A/Season 1", "/media/tv/Show A"]


def test_a_library_root_or_a_folder_outside_every_library_is_never_scanned(
    scanner, conn, server, clock
):
    for folder in ("/media/tv", "/media/tv/../movies", "/somewhere/else"):
        scanner.request(folder)
    assert scanner.request("Show A") is None
    clock.now += 60
    assert scanner.send_due() is False
    assert server.refreshes() == []
    assert _states(conn) == ["failed", "failed", "failed"]


def test_a_request_plans_the_scan_without_asking_plex(scanner, conn, server):
    def down(path):
        raise requests.ConnectionError("down")

    server.query = down
    assert scanner.request("/media/tv/Show A") is not None
    assert _states(conn) == ["planned"]


def test_a_failed_send_is_planned_again_and_given_up_after_five_tries(scanner, conn, server, clock):
    scanner.request("/media/tv/Show A")
    clock.now += 5
    server.fail = True
    for _ in range(plex_scan.MAX_ATTEMPTS - 1):
        assert scanner.send_due() is False
        assert _states(conn) == ["planned"]
        clock.now += 10
    assert scanner.send_due() is False
    assert _states(conn) == ["failed"]
    server.fail = False
    clock.now += 10
    assert scanner.send_due() is False


def test_a_scan_for_a_library_plex_no_longer_has_is_failed_not_sent(scanner, conn, server, clock):
    scanner.request("/media/tv/Show A")
    del server.libraries["1"]
    clock.now += 5
    assert scanner.send_due() is False
    assert _states(conn) == ["failed"]
    assert server.refreshes() == []


def test_start_takes_back_a_scan_a_crash_left_sending_and_stop_ends_the_thread(
    scanner, conn, server, clock
):
    scanner.request("/media/tv/Show A")
    conn.execute("UPDATE engine_plex_scans SET state = 'sending'")
    conn.commit()
    scanner.start()
    scanner.stop()
    assert _states(conn) == ["planned"]
    assert scanner._thread is None


def test_nothing_runs_before_start(conn, server, clock):
    import threading

    before = set(threading.enumerate())
    PlexScanner(lambda: conn, lambda _c: _Plex(server), clock=clock)
    assert set(threading.enumerate()) == before
    assert server.calls == []


def test_a_folder_is_scanned_by_the_path_plex_knows_it_by(conn, server, clock):
    scanner = PlexScanner(
        lambda: conn,
        lambda _c: _Plex(server),
        to_plex=PathMapper([("/library/tv", "/media/tv")]),
        clock=clock,
    )
    assert scanner.request("/library/tv/Show A/Season 1") is not None
    clock.now += 5
    assert scanner.send_due() is True
    assert server.refreshes() == [("1", "/media/tv/Show A/Season 1")]
    assert conn.execute("SELECT folder FROM engine_plex_scans").fetchone()[0] == (
        "/media/tv/Show A/Season 1"
    )


def test_a_folder_no_library_holds_is_logged_as_a_warning(scanner, server, clock, caplog):
    scanner.request("/library/tv/Show A")
    clock.now += 5
    with caplog.at_level(logging.WARNING, logger=plex_scan.logger.name):
        assert scanner.send_due() is False
    assert any(
        r.levelno == logging.WARNING and "/library/tv/Show A" in r.message for r in caplog.records
    )


def _scan_row(conn, state, requested_at, sent_at=None):
    conn.execute(
        "INSERT INTO engine_plex_scans (section_id, folder, requested_at, sent_at, state)"
        " VALUES ('1', '/media/tv/x', ?, ?, ?)",
        (requested_at, sent_at, state),
    )
    conn.commit()


def test_scans_sent_or_given_up_on_long_ago_are_deleted_and_the_rest_kept(scanner, conn, clock):
    day = 86400
    old = plex_scan._iso(clock.now - (plex_scan.KEEP_DAYS + 1) * day)
    recent = plex_scan._iso(clock.now - day)
    _scan_row(conn, "sent", old, old)
    _scan_row(conn, "failed", old)
    _scan_row(conn, "sent", recent, recent)
    _scan_row(conn, "failed", recent)
    scanner.send_due()
    assert _states(conn) == ["sent", "failed"]
    assert [r[0] for r in conn.execute("SELECT requested_at FROM engine_plex_scans")] == [
        recent,
        recent,
    ]


def test_a_scan_left_planned_long_ago_while_plex_is_not_set_up_is_deleted(conn, clock):
    scanner = PlexScanner(lambda: conn, lambda _conn: None, clock=clock)
    day = 86400
    _scan_row(conn, "planned", plex_scan._iso(clock.now - (plex_scan.KEEP_DAYS + 1) * day))
    _scan_row(conn, "planned", plex_scan._iso(clock.now - day))
    scanner.send_due()
    assert _states(conn) == ["planned"]


def test_a_folder_plex_names_its_own_way_is_scanned_by_plexs_path(conn, server, clock):
    root = store.add_root_folder(conn, "tv", "/tv", "2026-03-01T12:00:00+00:00")
    config_store.set_library_settings(conn, "1", kind="tv", root_folder_id=root)
    insert_settings(conn, setup_plex_locations='{"1": ["/media/tv"]}')
    scanner = PlexScanner(
        lambda: conn,
        lambda _conn: _Plex(server),
        to_plex=plex_paths.ToPlex(lambda: conn),
        clock=clock,
    )

    scanner.request("/tv/Show A")
    clock.now += 5.1
    scanner.send_due()

    assert server.refreshes() == [("1", "/media/tv/Show A")]


def test_with_no_plex_set_up_nothing_can_drop_a_title(conn):
    assert PlexScanner(lambda: conn, lambda _conn: None).trash_stays() is True
