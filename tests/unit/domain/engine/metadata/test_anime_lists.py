"""Anime mapping lists: the parsed lookup, the weekly conditional fetch, and degrading to empty."""

from __future__ import annotations

import json
import logging
import os
import tracemalloc
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

from mediaman.domain.engine.metadata.anime_lists import (
    REFRESH_AFTER_S,
    RETRY_AFTER_S,
    AnimeEntry,
    AnimeLists,
)
from mediaman.platform.http.client import SafeHTTPError

XML = b"""<anime-list>
<anime anidbid="10" tvdbid="500" defaulttvdbseason="2" episodeoffset="12" tmdbtv="900" tmdbseason="1" tmdboffset="-3"/>
<anime anidbid="11" tvdbid="500" defaulttvdbseason="a"/>
<anime anidbid="12" tvdbid="movie" tmdbid="77"/>
</anime-list>"""
NEW_XML = b'<anime-list><anime anidbid="20" tvdbid="600" defaulttvdbseason="1"/></anime-list>'


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def _response(body: bytes, **headers: str) -> MagicMock:
    response = MagicMock()
    response.content = body
    response.headers = headers
    return response


def _lists(tmp_path: Path, *answers: object) -> tuple[AnimeLists, MagicMock, Clock]:
    http, clock = MagicMock(), Clock()
    http.get.side_effect = list(answers)
    return AnimeLists(tmp_path, http=http, clock=clock), http, clock


def _not_modified() -> SafeHTTPError:
    return SafeHTTPError(304, "", "https://example.invalid/list.xml")


def test_lookup_maps_tvdb_and_tmdb_ids_with_season_and_offset(tmp_path: Path) -> None:
    lists, _, _ = _lists(tmp_path, _response(XML))
    assert lists.refresh()
    lookup = lists.lookup()
    assert lookup.for_tvdb(500) == (AnimeEntry(10, 2, 12), AnimeEntry(11, None, 0, absolute=True))
    assert lookup.for_tmdb(900) == (AnimeEntry(10, 1, -3),)
    assert lookup.for_tvdb(12) == () and lookup.for_tmdb(77) == ()


def test_a_fresh_copy_is_not_fetched_again_within_a_week(tmp_path: Path) -> None:
    lists, http, clock = _lists(tmp_path, _response(XML, ETag='"a"'))
    lists.refresh()
    clock.now += REFRESH_AFTER_S - 1
    assert lists.refresh()
    assert http.get.call_count == 1


def test_an_old_copy_is_asked_for_again_conditionally_and_kept_on_304(tmp_path: Path) -> None:
    lists, http, clock = _lists(
        tmp_path,
        _response(XML, ETag='"a"', **{"Last-Modified": "Mon, 01 Jan 2024 00:00:00 GMT"}),
        _not_modified(),
    )
    lists.refresh()
    clock.now += REFRESH_AFTER_S + 1
    assert lists.refresh()
    sent = http.get.call_args.kwargs["headers"]
    assert sent["If-None-Match"] == '"a"'
    assert sent["If-Modified-Since"] == "Mon, 01 Jan 2024 00:00:00 GMT"
    assert lists.lookup().for_tvdb(500)
    # the 304 counts as a check: no new fetch until another week has passed
    clock.now += REFRESH_AFTER_S - 1
    lists.refresh()
    assert http.get.call_count == 2


def test_a_changed_list_replaces_the_copy(tmp_path: Path) -> None:
    lists, _, clock = _lists(tmp_path, _response(XML), _response(NEW_XML))
    lists.refresh()
    clock.now += REFRESH_AFTER_S + 1
    lists.refresh()
    assert lists.lookup().for_tvdb(600) and not lists.lookup().for_tvdb(500)


@pytest.mark.parametrize(
    "failure",
    [
        SafeHTTPError(500, "", "https://example.invalid/list.xml"),
        requests.ConnectionError("down"),
        _response(b"<html>not the list</html>"),
        _response(b"\x00garbage"),
    ],
)
def test_a_failed_fetch_keeps_the_last_good_copy_and_warns_once(
    tmp_path: Path, failure: object, caplog: pytest.LogCaptureFixture
) -> None:
    lists, http, clock = _lists(tmp_path, _response(XML), failure)
    lists.refresh()
    clock.now += REFRESH_AFTER_S + 1
    with caplog.at_level(logging.WARNING):
        assert not lists.refresh()
        assert not lists.refresh()
    assert lists.lookup().for_tvdb(500)
    assert len(caplog.records) == 1
    # no hammering: the failure is not retried within the hour...
    assert http.get.call_count == 2
    # ...but is after it
    http.get.side_effect = [_response(NEW_XML)]
    clock.now += RETRY_AFTER_S + 1
    assert lists.refresh() and lists.lookup().for_tvdb(600)


def test_a_missing_or_corrupt_file_gives_an_empty_lookup_with_one_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    lists, _, _ = _lists(tmp_path)
    with caplog.at_level(logging.WARNING):
        assert lists.lookup().for_tvdb(1) == ()
        (tmp_path / "anime-list-master.xml").write_bytes(b"<anime-list><oops")
        assert lists.lookup().for_tmdb(1) == ()
    assert len(caplog.records) == 1


UNKNOWN_ENCODING = b'<?xml version="1.0" encoding="made-up"?><anime-list/>'


def test_a_list_in_an_unknown_encoding_is_refused_like_any_unreadable_one(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    lists, _, clock = _lists(tmp_path, _response(XML), _response(UNKNOWN_ENCODING))
    lists.refresh()
    clock.now += REFRESH_AFTER_S + 1
    with caplog.at_level(logging.WARNING):
        assert not lists.refresh()
    assert len(caplog.records) == 1
    assert lists.lookup().for_tvdb(500)
    # and one already on disk maps nothing
    (tmp_path / "anime-list-master.xml").write_bytes(UNKNOWN_ENCODING)
    assert lists.lookup().for_tvdb(500) == ()


def test_a_304_whose_check_cannot_be_recorded_is_a_failure_not_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lists, _, clock = _lists(tmp_path, _response(XML), _not_modified())
    lists.refresh()
    clock.now += REFRESH_AFTER_S + 1

    def full_disk(*_: object) -> None:
        raise OSError("no space left")

    monkeypatch.setattr(os, "replace", full_disk)
    assert not lists.refresh()


def test_an_entity_bomb_is_refused_as_corrupt(tmp_path: Path) -> None:
    bomb = b'<!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;">]><anime-list>&b;</anime-list>'
    (tmp_path / "anime-list-master.xml").write_bytes(bomb)
    lists, _, _ = _lists(tmp_path)
    assert lists.lookup().for_tvdb(1) == ()


def test_a_refused_download_leaves_no_partial_file(tmp_path: Path) -> None:
    lists, _, _ = _lists(tmp_path, _response(b"<anime-list"))
    assert not lists.refresh()
    assert list(tmp_path.iterdir()) == []


def test_the_download_has_a_size_cap_and_a_total_deadline(tmp_path: Path) -> None:
    lists, http, _ = _lists(tmp_path, _response(XML))
    lists.refresh()
    assert http.get.call_args.kwargs["max_bytes"] == 10 * 1024 * 1024
    assert http.get.call_args.kwargs["total_timeout"] == 60.0
    assert json.loads((tmp_path / "anime-list-master.json").read_text())["checked_at"]


def test_the_list_is_parsed_once_until_the_file_changes(tmp_path: Path) -> None:
    lists, _, _ = _lists(tmp_path, _response(XML))
    lists.refresh()
    first = lists.lookup()
    assert lists.lookup() is first
    (tmp_path / "anime-list-master.xml").write_bytes(NEW_XML)
    assert lists.lookup().for_tvdb(600) == (AnimeEntry(20, 1, 0),)


def test_a_malformed_number_skips_its_row_and_keeps_the_rest(tmp_path: Path) -> None:
    xml = (
        b"<anime-list>"
        b'<anime anidbid="--5" tvdbid="1"/>'
        b'<anime anidbid="30" tvdbid="' + b"9" * 5000 + b'"/>'
        b'<anime anidbid="31" tvdbid="700" defaulttvdbseason="--2" episodeoffset="1-"/>'
        b"</anime-list>"
    )
    lists, _, _ = _lists(tmp_path, _response(xml))
    assert lists.refresh()
    lookup = lists.lookup()
    assert lookup.by_tvdb == {700: (AnimeEntry(31, None, 0),)}


def test_only_an_explicit_a_marks_an_entry_absolute_numbered(tmp_path: Path) -> None:
    xml = (
        b"<anime-list>"
        b'<anime anidbid="40" tvdbid="800" defaulttvdbseason="a" tmdbtv="810" tmdbseason="a"/>'
        b'<anime anidbid="41" tvdbid="801" tmdbtv="811"/>'
        b'<anime anidbid="42" tvdbid="802" defaulttvdbseason="x" tmdbtv="812" tmdbseason="b"/>'
        b"</anime-list>"
    )
    lists, _, _ = _lists(tmp_path, _response(xml))
    assert lists.refresh()
    lookup = lists.lookup()
    absolute = {
        anidb: (lookup.for_tvdb(tvdb)[0].absolute, lookup.for_tmdb(tmdb)[0].absolute)
        for anidb, tvdb, tmdb in ((40, 800, 810), (41, 801, 811), (42, 802, 812))
    }
    assert absolute == {40: (True, True), 41: (False, False), 42: (False, False)}


def test_a_corrupt_copy_is_replaced_without_a_conditional_request(tmp_path: Path) -> None:
    lists, http, clock = _lists(tmp_path, _response(XML, ETag='"a"'), _response(NEW_XML))
    lists.refresh()
    (tmp_path / "anime-list-master.xml").write_bytes(b"<anime-list><oops")
    clock.now += 60  # well inside the week: only the corrupt copy makes this a fetch
    assert lists.refresh()
    assert "If-None-Match" not in http.get.call_args.kwargs["headers"]
    assert "If-Modified-Since" not in http.get.call_args.kwargs["headers"]
    assert lists.lookup().for_tvdb(600)


def test_a_corrupt_file_is_parsed_once_until_it_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mediaman.domain.engine.metadata import anime_lists

    calls = []
    real = anime_lists.parse
    monkeypatch.setattr(anime_lists, "parse", lambda xml: calls.append(1) or real(xml))
    (tmp_path / "anime-list-master.xml").write_bytes(b"<anime-list><oops")
    lists, _, _ = _lists(tmp_path)
    lists.lookup()
    lists.lookup()
    assert len(calls) == 1
    (tmp_path / "anime-list-master.xml").write_bytes(NEW_XML)
    assert lists.lookup().for_tvdb(600)


@pytest.mark.parametrize(
    "prolog",
    [
        # an entity declared but not used: only the refusal of declarations can stop it
        b'<!DOCTYPE anime-list [<!ENTITY a "aaaa">]><anime-list>',
        # an entity an unread external DTD would have to declare
        b'<!DOCTYPE anime-list SYSTEM "https://example.invalid/list.dtd"><anime-list>&a;',
    ],
)
def test_a_list_with_entities_maps_nothing(tmp_path: Path, prolog: bytes) -> None:
    xml = prolog + b'<anime anidbid="1" tvdbid="2"/></anime-list>'
    (tmp_path / "anime-list-master.xml").write_bytes(xml)
    lists, _, _ = _lists(tmp_path)
    assert lists.lookup().for_tvdb(2) == ()


def test_reading_the_list_holds_neither_the_file_nor_its_tree(tmp_path: Path) -> None:
    row = b'<anime anidbid="1" tvdbid="movie"><name>Made Up Show</name></anime>\n'
    last = b'<anime anidbid="9" tvdbid="2"/>'
    xml = b"<anime-list>" + row * 20_000 + last + b"</anime-list>"
    (tmp_path / "anime-list-master.xml").write_bytes(xml)
    lists, _, _ = _lists(tmp_path)
    tracemalloc.start()
    try:
        lookup = lists.lookup()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < len(xml) / 2
    assert lookup.for_tvdb(2)
