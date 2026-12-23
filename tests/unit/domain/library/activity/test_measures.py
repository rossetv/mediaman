"""A point of Activity as the page reads it: who used what, and the line on what keeps it busy."""

from __future__ import annotations

import pytest

from mediaman.domain.library.activity import live_payload, measures
from mediaman.domain.library.activity.sampler import Reading

OK = {"plex": "ok", "nzbget": "ok", "docker": "ok"}
GB = 1 << 30


def point(**more):
    return {
        "at": 100.0,
        "dl": 30e6,
        "watch": 2e6,
        "mm": 1e5,
        "cpu": 60.0,
        "mem_pct": 50.0,
        "plex_mem_pct": 10.0,
        "apps": {"plex": [35.0, None], "nzbget": [15.0, 2 * GB], "mediaman": [1.0, GB]},
        **more,
    }


def test_each_measure_is_cut_by_who_used_it_and_the_rest_is_what_is_left():
    got = measures.measured(point(), 16 * GB)

    assert got["net"] == {"total": 32.1e6, "dl": 30e6, "plex": 2e6, "mm": 1e5}
    assert got["cpu"] == {"total": 60.0, "dl": 15.0, "plex": 35.0, "mm": 1.0, "other": 9.0}
    assert got["mem"] == {"total": 50.0, "dl": 12.5, "plex": 10.0, "mm": 6.25, "other": 21.25}


def test_what_nobody_answered_for_is_unknown_and_never_nothing():
    silent = point(dl=None, watch=None, mm=None, cpu=None, mem_pct=None, plex_mem_pct=None, apps={})

    got = measures.measured(silent, None)

    assert {v for parts in got.values() for v in parts.values()} == {None}


def test_without_the_server_size_an_apps_memory_counts_as_the_rest():
    got = measures.measured(point(), None)

    assert got["mem"] == {"total": 50.0, "dl": None, "plex": 10.0, "mm": None, "other": 40.0}


@pytest.mark.parametrize(
    ("converting", "line"),
    [(0, "Mostly Plex"), (1, "Plex, converting a video"), (2, "Plex, converting 2 videos")],
)
def test_converting_is_said_only_where_a_stream_is_known_to_convert(converting, line):
    got = measures.said(measures.measured(point(), 16 * GB), sources=OK, converting=converting)

    assert got == {"net": "Mostly downloads", "cpu": line, "mem": "Plenty free"}


def test_a_past_moment_says_mostly_plex_and_nothing_of_converting():
    assert measures.told(point(), 16 * GB)["why"]["cpu"] == "Mostly Plex"


def test_an_unknown_says_whose_answer_is_missing():
    away = {**OK, "plex": "down"}
    blind = point(watch=None, cpu=None, mem_pct=None, plex_mem_pct=None)

    got = measures.said(measures.measured(blind, 16 * GB), sources=away)

    assert got == {
        "net": "Without what Plex sends",
        "cpu": "Plex isn’t answering",
        "mem": "Plex isn’t answering",
    }
    assert set(measures.told(blind, 16 * GB)["why"].values()) == {
        "Mostly downloads",
        "Nothing recorded",
    }


def now_and_before(conn, secret_key, last, sources=OK):
    reading = Reading(at=100.0, point=last, sources=sources)
    return live_payload(conn, secret_key, reading, [point()] * 4 + [last])["why"]


def test_one_odd_reading_does_not_flip_the_line(conn, secret_key):
    odd = point(apps={"plex": [2.0, None], "nzbget": [50.0, GB], "mediaman": [1.0, GB]})

    assert now_and_before(conn, secret_key, odd)["cpu"] == "Mostly Plex"


def test_a_source_that_stops_answering_is_named_at_once(conn, secret_key):
    lost = point(watch=None, cpu=None, mem_pct=None, plex_mem_pct=None)

    why = now_and_before(conn, secret_key, lost, {**OK, "plex": "down"})

    assert why["cpu"] == why["mem"] == "Plex isn’t answering"


@pytest.mark.parametrize(
    ("last", "measure", "line"),
    [
        ({"dl": 0, "watch": 0, "mm": 0}, "net", "Hardly used"),
        ({"cpu": 3.0}, "cpu", "Not busy"),
    ],
)
def test_the_line_never_tells_of_work_beside_a_figure_that_shows_none(
    last, measure, line, conn, secret_key
):
    assert now_and_before(conn, secret_key, point(**last))[measure] == line
