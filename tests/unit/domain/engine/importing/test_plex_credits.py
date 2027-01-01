"""The credits of imported files: Plex is asked once for each, as soon as it has matched it."""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from plexapi.exceptions import BadRequest, NotFound

from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.importing import plex_credits
from mediaman.domain.library.metadata.plex import PlexClient
from mediaman.platform.http import SafeHTTPError

START = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
DUE = START + timedelta(seconds=plex_credits.WAIT_SECONDS)
FILM = "/media/films/Example Film (2020)/Example Film.mkv"
EPISODES = "/media/tv/Example Show/Season 1/Example Show S01E01-E02.mkv"


class _Server:
    """Answers as Plex does through plexapi: a listing by file gives every path that contains it."""

    def __init__(self) -> None:
        self.libraries = {"1": ("movie", "/media/films"), "2": ("show", "/media/tv")}
        #: The library, guid and file of each item, by its key.
        self.items: dict[str, tuple[str, str, str]] = {}
        self.calls: list[str] = []
        self.asked: list[str] = []
        #: What Plex was asked to detect, and of which item, in the order asked.
        self.detects: list[tuple[str, str]] = []
        self.refuses_intros: set[str] = set()
        self.down = False
        #: What asking for the items of a file raises, by the file.
        self.errors: dict[str, Exception] = {}
        self.as_asked = lambda: None

    def query(self, path, method=None, headers=None):
        self.calls.append(path)
        if self.down:
            raise requests.ConnectionError("down")
        url = urlsplit(path)
        root = ET.Element("MediaContainer")
        if url.path == "/library/sections":
            for key, (kind, folder) in self.libraries.items():
                node = ET.SubElement(root, "Directory", key=key, type=kind)
                ET.SubElement(node, "Location", path=folder)
            return root
        if url.path.endswith(("/credits", "/intro")):
            assert method.__name__ == "put"
            item, what = url.path.split("/")[3:]
            if what == "intro" and item in self.refuses_intros:
                raise NotFound(f"(404) not_found; {path} ")
            self.detects.append((what, item))
            if what == "credits":
                self.asked.append(item)
                self.as_asked()
            raise BadRequest(f"(202) accepted; {path} ")
        section, query = url.path.split("/")[3], parse_qs(url.query)
        assert query["type"] == ["4" if self.libraries[section][0] == "show" else "1"]
        if error := self.errors.get(query["file"][0]):
            raise error
        for key, (library, guid, file) in self.items.items():
            if library == section and query["file"][0] in file:
                video = ET.SubElement(root, "Video", ratingKey=key, guid=guid)
                ET.SubElement(ET.SubElement(video, "Media"), "Part", file=file)
        return root


@pytest.fixture
def server():
    return _Server()


@pytest.fixture
def ask(conn, server):
    """One round at the given time."""
    with patch("mediaman.domain.library.metadata.plex.PlexServer", return_value=server):
        client = PlexClient("http://plex:32400", "test-token")
    return lambda now: plex_credits.ask_due(conn, lambda _conn: client, now)


def _note(conn, file, now=START, to_plex=None):
    plex_credits.note(conn, to_plex or PathMapper([]), file, now)


def _noted(conn):
    return [r[0] for r in conn.execute("SELECT file FROM engine_plex_credits ORDER BY noted_at")]


def test_plex_is_not_even_connected_to_before_a_file_has_waited(conn):
    _note(conn, FILM)

    def connect(_conn):
        raise AssertionError("connected to Plex")

    plex_credits.ask_due(conn, connect, DUE - timedelta(seconds=1))
    assert _noted(conn) == [FILM]


def test_a_matched_file_is_asked_for_once(conn, server, ask):
    server.items["11"] = ("1", "plex://movie/a", FILM)
    _note(conn, FILM)
    ask(DUE)
    ask(DUE + timedelta(minutes=1))
    assert server.asked == ["11"]
    assert _noted(conn) == []


@pytest.mark.parametrize("guid", ["local://11", ""])
def test_a_file_plex_has_not_matched_is_asked_for_once_it_has(conn, server, ask, guid):
    _note(conn, FILM)
    ask(DUE)  # not listed yet
    server.items["11"] = ("1", guid, FILM)
    ask(DUE + timedelta(minutes=1))
    assert (server.asked, _noted(conn)) == ([], [FILM])

    server.items["11"] = ("1", "plex://movie/a", FILM)
    ask(DUE + timedelta(minutes=2))
    assert (server.asked, _noted(conn)) == (["11"], [])


def test_a_file_of_two_episodes_waits_for_both_and_is_asked_for_both(conn, server, ask):
    server.items["21"] = ("2", "plex://episode/a", EPISODES)
    server.items["22"] = ("2", "local://22", EPISODES)
    _note(conn, EPISODES)
    ask(DUE)
    assert server.asked == []

    server.items["22"] = ("2", "plex://episode/b", EPISODES)
    ask(DUE + timedelta(minutes=1))
    assert server.asked == ["21", "22"]


def test_an_episode_is_asked_for_intros_then_credits_and_a_film_for_credits_alone(
    conn, server, ask
):
    server.items["11"] = ("1", "plex://movie/a", FILM)
    server.items["21"] = ("2", "plex://episode/a", EPISODES)
    _note(conn, FILM)
    _note(conn, EPISODES, START + timedelta(seconds=1))
    ask(DUE + timedelta(seconds=1))
    assert server.detects == [("credits", "11"), ("intro", "21"), ("credits", "21")]


def test_a_refused_intro_request_costs_no_credits_and_keeps_the_file(conn, server, ask, caplog):
    server.items["21"] = ("2", "plex://episode/a", EPISODES)
    server.items["22"] = ("2", "plex://episode/b", EPISODES)
    server.items["11"] = ("1", "plex://movie/a", FILM)
    server.refuses_intros = {"21", "22"}
    _note(conn, EPISODES)
    _note(conn, FILM, START + timedelta(seconds=1))
    with caplog.at_level(logging.WARNING, logger=plex_credits.logger.name):
        ask(DUE + timedelta(seconds=1))
    assert (server.asked, _noted(conn)) == (["21", "22", "11"], [EPISODES])
    assert [r.args for r in caplog.records] == [("NotFound",)]


def test_an_item_whose_path_only_contains_the_files_is_not_taken_for_it(conn, server, ask):
    server.items["12"] = ("1", "plex://movie/b", FILM + ".extended.mkv")
    _note(conn, FILM)
    ask(DUE)
    assert (server.asked, _noted(conn)) == ([], [FILM])


def test_a_file_outside_every_library_is_dropped_with_a_warning(conn, server, ask, caplog):
    server.items["11"] = ("1", "plex://movie/a", FILM)
    _note(conn, "/elsewhere/Another Film/Another Film.mkv")
    _note(conn, FILM)
    with caplog.at_level(logging.WARNING, logger=plex_credits.logger.name):
        ask(DUE)
    assert "/elsewhere/Another Film" in caplog.text
    assert (server.asked, _noted(conn)) == (["11"], [])


def test_a_file_plex_never_matches_is_given_up_on_whether_or_not_plex_answers(conn, server, ask):
    server.items["11"] = ("1", "local://11", FILM)
    server.down = True
    _note(conn, FILM)
    late = START + timedelta(seconds=plex_credits.GIVE_UP_SECONDS)
    ask(late)
    assert _noted(conn) == [FILM]
    ask(late + timedelta(seconds=1))
    assert _noted(conn) == []


def test_a_plex_that_does_not_answer_ends_the_round_and_keeps_the_files(conn, server, ask, caplog):
    server.items["11"] = ("1", "plex://movie/a", FILM)
    _note(conn, FILM)
    _note(conn, EPISODES)
    server.down = True
    with caplog.at_level(logging.WARNING, logger=plex_credits.logger.name):
        ask(DUE)
    assert [r.args for r in caplog.records] == [("ConnectionError",)]
    assert len(server.calls) == 1
    assert sorted(_noted(conn)) == sorted([FILM, EPISODES])

    server.down = False
    ask(DUE + timedelta(minutes=1))
    assert (server.asked, _noted(conn)) == (["11"], [EPISODES])


@pytest.mark.parametrize(
    "error",
    [
        NotFound("(404) not_found; http://plex:32400/"),
        ET.ParseError("no element found"),
        SafeHTTPError(200, "body too large", "http://plex:32400/"),
    ],
    ids=lambda error: type(error).__name__,
)
def test_a_file_plex_refuses_does_not_hold_up_the_next(conn, server, ask, caplog, error):
    server.errors[EPISODES] = error
    server.items["11"] = ("1", "plex://movie/a", FILM)
    _note(conn, EPISODES)
    _note(conn, FILM, START + timedelta(seconds=1))
    with caplog.at_level(logging.WARNING, logger=plex_credits.logger.name):
        ask(DUE + timedelta(seconds=1))
    assert (server.asked, _noted(conn)) == (["11"], [EPISODES])
    assert [r.args for r in caplog.records] == [(type(error).__name__,)]


def test_a_plex_out_of_reach_at_one_file_is_not_tried_for_the_next(conn, server, ask):
    server.errors[EPISODES] = requests.ConnectionError("down")
    server.items["11"] = ("1", "plex://movie/a", FILM)
    _note(conn, EPISODES)
    _note(conn, FILM, START + timedelta(seconds=1))
    ask(DUE + timedelta(seconds=1))
    assert (server.asked, _noted(conn)) == ([], [EPISODES, FILM])


def test_files_wait_while_plex_lists_no_library(conn, server, ask, caplog):
    server.libraries = {}
    _note(conn, FILM)
    _note(conn, EPISODES, START + timedelta(seconds=1))
    with caplog.at_level(logging.WARNING, logger=plex_credits.logger.name):
        ask(DUE + timedelta(seconds=1))
    assert _noted(conn) == [FILM, EPISODES]
    assert len(caplog.records) == 1


def test_how_many_files_were_given_up_on_is_logged_and_nothing_when_none_were(conn, ask, caplog):
    _note(conn, FILM)
    _note(conn, EPISODES)
    late = START + timedelta(seconds=plex_credits.GIVE_UP_SECONDS + 1)
    with caplog.at_level(logging.INFO, logger=plex_credits.logger.name):
        ask(late)
        ask(late)
    assert [(r.levelno, r.args[0]) for r in caplog.records] == [(logging.INFO, 2)]


def test_files_wait_while_plex_is_not_set_up(conn):
    _note(conn, FILM)
    plex_credits.ask_due(conn, lambda _conn: None, DUE)
    assert _noted(conn) == [FILM]


def test_a_file_imported_again_starts_its_wait_again(conn, server, ask):
    server.items["11"] = ("1", "plex://movie/a", FILM)
    _note(conn, FILM)
    _note(conn, FILM, DUE)
    ask(DUE)
    assert (server.asked, _noted(conn)) == ([], [FILM])


def test_a_file_imported_again_while_plex_is_asked_is_asked_for_again(conn, server, ask):
    server.items["11"] = ("1", "plex://movie/a", FILM)
    _note(conn, FILM)
    server.as_asked = lambda: _note(conn, FILM, DUE)
    ask(DUE)
    assert _noted(conn) == [FILM]


def test_a_file_is_noted_by_the_path_plex_knows_it_by(conn):
    _note(conn, "/library/films/Example Film (2020)/Example Film.mkv",
          to_plex=PathMapper([("/library/films", "/media/films")]))  # fmt: skip
    assert _noted(conn) == [FILM]


@pytest.mark.parametrize(
    ("file", "mapped"),
    [
        ("../films/film.mkv", "/media/films"),
        ("Example Film/film.mkv", "/media/films"),
        ("/films/film.mkv", "D:\\films"),
    ],
    ids=["outside-its-folder", "relative", "a-windows-plex"],
)
def test_a_file_at_no_usable_path_is_not_noted(conn, caplog, file, mapped):
    with caplog.at_level(logging.WARNING, logger=plex_credits.logger.name):
        _note(conn, file, to_plex=PathMapper([("/films", mapped)]))
    assert _noted(conn) == []
    assert len(caplog.records) == 1
