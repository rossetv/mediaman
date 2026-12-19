"""Opening Plex for a request, and planning a start of a title."""

# ruff: noqa: F811

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from mediaman.domain.library.metadata.plex_stream import get_stream_manager
from mediaman.domain.library.metadata.plex_watch import PlexNotConfigured, PlexWatch
from mediaman.shared import scrub_filter
from mediaman.shared.scrub_filter import ScrubFilter
from mediaman.web.routes.watch import pages
from mediaman.web.routes.watch.stream_api import plan_start
from tests.helpers.factories import insert_settings
from tests.unit.web.watch.test_watch_stream_api import PLEX_URL, TOKEN, app, clock, plex  # noqa: F401

# An English text subtitle beside the video, which mediaman cannot read here.
UNREADABLE_SRT = '<Stream id="31" streamType="3" index="2" codec="srt" languageCode="eng"/>'


def _request() -> SimpleNamespace:
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(config=SimpleNamespace(secret_key="k" * 32)))
    )


def test_opening_plex_keeps_its_token_out_of_the_logs(conn, monkeypatch):
    scrub = ScrubFilter([])
    monkeypatch.setattr(scrub_filter, "_root_filter", scrub)
    insert_settings(conn, plex_url="http://plex.invalid:32400", plex_token="tok-open-plex-7Qx")

    pages.open_plex(_request(), conn, timeout=(1.0, 2.0))

    record = logging.LogRecord(
        "t", logging.INFO, __file__, 1, "Plex said %s", ("tok-open-plex-7Qx",), None
    )
    scrub.filter(record)
    assert "tok-open-plex-7Qx" not in record.getMessage()


def test_opening_plex_without_a_token_says_it_is_not_set_up(conn):
    insert_settings(conn, plex_url="http://plex.invalid:32400")

    with pytest.raises(PlexNotConfigured):
        pages.open_plex(_request(), conn)


def _plan(conn, key="101", *, reads_text=False, draws_text=False, **asked):
    return plan_start(
        conn,
        PlexWatch(PLEX_URL, TOKEN),
        get_stream_manager(),
        "alice",
        key,
        reads_text=reads_text,
        draws_text=draws_text,
        **asked,
    )


@pytest.mark.parametrize("draws", [True, False])
def test_a_text_subtitle_that_cannot_be_read_is_unreadable_only_for_a_player_that_draws_it(
    app, conn, plex, draws
):
    plex.streams = UNREADABLE_SRT

    plan = _plan(conn, reads_text=True, draws_text=draws, subtitle="31")

    assert plan is not None
    assert (plan.pick.subtitle, plan.drawable, plan.unreadable) == ("31", {}, draws)


def test_a_title_outside_the_scanned_libraries_has_no_plan(app, conn, plex):
    assert _plan(conn, "301") is None
