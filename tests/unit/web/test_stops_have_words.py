"""Whatever stops all downloading is told on Downloads in words of its own, true for an admin and for
a member: from the engine's problem, through the list's answer, to the page's own script."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from mediaman.domain.downloads import titles
from mediaman.domain.engine import current, problems
from mediaman.domain.engine.api import Health
from mediaman.domain.engine.fake import FakeEngine
from mediaman.shared.time import now_utc
from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "downloads_say_harness.js"

#: Those that are only ever a warning, or stop but the asking for new titles.
NEVER_STOPS = {
    "nzbget_news_unproven", "nzbget_renames", "nzbget_second", "indexer_expiring",
    "indexer_expired", "may_not_delete", "not_moved_over", "folder_checking", "no_tmdb",
}  # fmt: skip
STOPS = [code for code in problems.CODES if code not in NEVER_STOPS]


@pytest.fixture
def told(conn, monkeypatch):
    """What Downloads says of the problem *code* while it stops everything."""
    engine = FakeEngine(now=now_utc() - timedelta(minutes=5))
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])

    def tell(code: str, *, admin: bool) -> tuple[str, list[dict[str, str]]]:
        part, about = problems._CODES[code]
        problem = problems.Problem(code, "stop", part, about, "It stopped.")
        monkeypatch.setattr(engine, "health", lambda: Health((problem.text,), (problem,)))
        titles.forget_built()
        chip = titles.glance(conn, "0" * 64, "amy", admin=admin)["chip"]
        asked = json.dumps([chip["outage"] or "", chip["stops"], admin])
        ran = run_node(HARNESS, "notesOf", asked, node_args=("--expose-internals",))
        assert ran.returncode == 0, ran.stderr
        return chip["outage"] or "", json.loads(ran.stdout)

    yield tell
    titles.forget_built()


@pytest.mark.parametrize("code", STOPS)
def test_an_admin_is_told_what_each_thing_that_stops_downloading_is(told, code):
    _, notes = told(code, admin=True)

    assert notes
    assert "mediaman says why in Settings" not in str(notes)
    finds = {"Nothing new can be found", "Searches are used up for now"}
    assert (notes[0]["title"] in finds) is (problems._CODES[code][0] == "find")


@pytest.mark.parametrize("code", STOPS)
def test_a_member_is_told_that_new_titles_cannot_be_found_only_where_that_is_so(told, code):
    outage, notes = told(code, admin=False)

    assert notes
    finds = {"New titles can’t be found right now", "Looking goes on by itself"}
    searching_only = problems._CODES[code][0] == "find"
    assert (notes[0]["title"] in finds) is searching_only
    # What is on its way stands still then, or cannot be put in the library.
    assert bool(outage) is not searching_only
    assert not any(word in str(notes) for word in ("NZBGet", "ndexer", "Settings"))


def test_what_cannot_be_put_in_the_library_is_said_so_to_both(told):
    outage, (admins,) = told("cannot_file", admin=True)
    _, (members,) = told("cannot_file", admin=False)

    assert outage == "filing"
    assert (admins["title"], admins["href"]) == (
        "Nothing can be put in the library",
        "/settings#setg-downloading",
    )
    assert (members["title"], members["line"], members["href"]) == (
        "Nothing new gets into the library right now",
        "It goes on once that is mended.",
        None,
    )
