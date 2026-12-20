"""The TV tools: names in words, only the caller's own TVs, plays that restart resumes."""

# The fixtures of test_tv are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

import json
import sqlite3

import pytest

from mediaman.domain.tv.players import NotPlaying
from mediaman.web.mcp.caller import McpCaller, reset_caller, set_caller
from mediaman.web.mcp.tools import _shared
from mediaman.web.mcp.tools import tv as tools
from mediaman.web.repository import tv as repo
from mediaman.web.routes import tv as tv_routes
from tests.unit.web.test_tv import (  # noqa: F401
    Tv,
    _restart,
    _still_showing,
    amy,
    app,
    bob,
    clock,
    home,
    lookups,
    person,
    plex,
    tv,
)


@pytest.fixture(autouse=True)
def _tools(monkeypatch, app):
    """The tool module registers its tools on import; the test's registry starts empty."""
    monkeypatch.setattr(_shared, "config", lambda: app.state.config)
    token = None

    def as_user(name):
        nonlocal token
        token = set_caller(McpCaller(1, name, "viewer", 7, "Claude on iPhone", "pub"))

    yield as_user
    if token is not None:
        reset_caller(token)


@pytest.fixture
def as_user(_tools):
    return _tools


def _library(conn, key, title, media_type="movie", show_key=None, show_title=None):
    conn.execute(
        "INSERT INTO media_items (id, title, media_type, show_title, plex_library_id,"
        " plex_rating_key, show_rating_key, added_at, file_path, file_size_bytes)"
        " VALUES (?, ?, ?, ?, 1, ?, ?, 'x', '/m', 1)",
        (key, title, media_type, show_title, key, show_key),
    )
    conn.commit()


def _call(fn, *args, **kwargs):
    return fn(*args, **kwargs)


def _text(result) -> str:
    return result.content[0].text.splitlines()[0]


def test_my_tvs_lists_only_the_callers_tvs_by_name(conn, tv, home, amy, bob, as_user):
    as_user("amy")
    result = tools.my_tvs()
    assert [t["tv_id"] for t in result.structured_content["tvs"]] == [home]
    assert "TV" in _text(result)
    as_user("bob")
    assert tools.my_tvs().structured_content["tvs"] == []


@pytest.mark.parametrize("said", ["TV", "tv", "  tV "])
def test_an_exact_name_matches_without_regard_to_case(conn, tv, home, amy, bob, as_user, said):
    as_user("amy")
    held = tools._own(said, control_list(conn, "amy"))
    assert held["id"] == home


def control_list(conn, name):
    from mediaman.domain.tv import control

    return control.list_tvs(conn, name)


def _two_tvs(conn, app, tv, amy):
    first = tv.pair(amy)
    second = Tv(app).pair(amy)
    conn.execute("UPDATE tvs SET name = 'Living Room TV' WHERE id = ?", (first,))
    conn.execute("UPDATE tvs SET name = 'Living Room Annex' WHERE id = ?", (second,))
    conn.commit()
    return first, second


def test_a_part_of_a_name_asks_did_you_mean_and_plays_nothing(conn, app, tv, plex, amy, as_user):
    first, second = _two_tvs(conn, app, tv, amy)
    tvs = control_list(conn, "amy")
    assert tools._own("living room tv", tvs)["id"] == first
    _library(conn, "101", "Sample Film")
    as_user("amy")

    asked = tools.play_on_tv("101", "annex")

    assert asked.is_error and "Did you mean" in _text(asked)
    assert f"tv_id {second}" in _text(asked) and "Living Room TV" not in _text(asked)
    with pytest.raises(NotPlaying):
        tv_routes.get_players().current(repo.find(conn, second).token_hash)
    assert conn.execute("SELECT 1 FROM audit_log WHERE action = 'sec:mcp.play'").fetchone() is None
    both = tools.tv_control("pause", "living room")
    assert both.is_error and "Living Room TV" in _text(both) and "Living Room Annex" in _text(both)


def test_an_unknown_name_gives_no_such_tv_with_the_callers_own_list(conn, app, tv, amy, as_user):
    _two_tvs(conn, app, tv, amy)
    refused = tools._own("bedroom", control_list(conn, "amy"))
    assert refused.is_error
    assert _text(refused).startswith("No such TV")
    assert "Living Room TV" in _text(refused)


def test_another_users_tv_is_never_matched_or_mentioned(conn, tv, home, amy, bob, as_user):
    conn.execute("UPDATE tvs SET name = 'Garage Cinema' WHERE id = ?", (home,))
    conn.commit()
    as_user("bob")
    refused = tools.play_on_tv("101", "garage cinema")
    assert refused.is_error
    assert "Garage" not in _text(refused)
    assert "no TVs" in _text(refused)
    controlled = tools.tv_control("pause", "garage")
    assert controlled.is_error and "Garage" not in _text(controlled)


def test_a_play_starts_records_history_and_leaks_no_url(conn, tv, home, plex, amy, as_user):
    _library(conn, "101", "Sample Film")
    as_user("amy")
    result = tools.play_on_tv("101", "tv")
    assert not result.is_error
    assert result.structured_content["title"] == "Sample Film"
    blob = json.dumps(result.structured_content) + _text(result)
    for word in ("http", "ticket", "token", "stream"):
        assert word not in blob.lower()
    assert tv_routes.get_players().current(repo.find(conn, home).token_hash).rating_key == "101"
    row = conn.execute(
        "SELECT actor, detail FROM audit_log WHERE action = 'sec:mcp.play'"
    ).fetchone()
    assert row["actor"] == "amy"
    assert "Sample Film" in row["detail"] and "Claude" in row["detail"]


def test_a_play_that_started_still_succeeds_when_its_history_row_cannot_be_written(
    conn, tv, home, plex, amy, as_user, monkeypatch, caplog
):
    def broken(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(tools, "mcp_play_event", broken)
    _library(conn, "101", "Sample Film")
    as_user("amy")

    result = tools.play_on_tv("101", "tv")

    assert not result.is_error and result.structured_content["title"] == "Sample Film"
    assert tv_routes.get_players().current(repo.find(conn, home).token_hash).rating_key == "101"
    assert "mcp.play_event_failed" in caplog.text


def test_a_play_started_here_is_picked_up_after_a_restart(
    conn, tv, home, plex, clock, amy, as_user, monkeypatch
):
    _library(conn, "101", "Sample Film")
    as_user("amy")
    tools.play_on_tv("101", "tv")
    lost = tv.poll("playing", 900, 700)["play"]["play_id"]
    _restart(monkeypatch, plex, clock)
    assert tv.poll()["play"] is None
    assert _still_showing(tv, lost, position_s=905)["play"]["start_s"] == 905


def test_a_title_not_in_the_library_says_so_and_suggests_a_request(conn, tv, home, amy, as_user):
    as_user("amy")
    for key in ("999", "301"):
        if key == "301":
            _library(conn, "301", "Elsewhere")
        refused = tools.play_on_tv(key, "tv")
        assert refused.is_error
        assert "`request`" in _text(refused)
    assert conn.execute("SELECT 1 FROM audit_log WHERE action = 'sec:mcp.play'").fetchone() is None


def test_a_show_plays_what_is_next_or_the_episode_asked_for(
    conn, tv, home, plex, amy, as_user, monkeypatch
):
    from mediaman.domain.tv import control

    asked = []

    def picked(conn, config, username, ref, season, episode, next_up):
        asked.append((ref, season, episode, next_up))
        return "101"

    monkeypatch.setattr(control, "_title_key", picked)
    _library(conn, "s1", "Season 1", "tv_season", show_key="9", show_title="Orchard")
    as_user("amy")
    result = tools.play_on_tv("s1", "tv")
    assert not result.is_error, _text(result)
    assert "Orchard" in _text(result)
    tools.play_on_tv("s1", "tv", season=2, episode=2)
    assert asked == [("9", None, None, True), ("9", 2, 2, False)]
    assert tools.play_on_tv("s1", "tv", episode=2).is_error


def test_playing_a_show_names_the_episode_that_started(
    conn, tv, home, plex, amy, as_user, monkeypatch
):
    from mediaman.domain.tv import control

    monkeypatch.setattr(control, "_title_key", lambda *args: "501")
    _library(conn, "s1", "Season 1", "tv_season", show_key="9", show_title="Orchard")
    as_user("amy")

    result = tools.play_on_tv("s1", "tv")

    assert _text(result).splitlines()[0] == "Playing Orchard S1E4 'The Knife' on TV."
    assert result.structured_content["episode"] == {
        "season": 1,
        "episode": 4,
        "title": "The Knife",
    }
    played = conn.execute("SELECT detail FROM audit_log WHERE action = 'sec:mcp.play'").fetchone()
    assert '"episode": "S1E4"' in played[0] or '"episode":"S1E4"' in played[0]


def test_playing_a_film_names_no_episode(conn, tv, home, plex, amy, as_user):
    _library(conn, "101", "Sample Film")
    as_user("amy")

    result = tools.play_on_tv("101", "tv")

    assert _text(result).splitlines()[0] == "Playing Sample Film on TV."
    assert "episode" not in result.structured_content


def test_control_reaches_the_named_tv(conn, tv, home, plex, amy, as_user):
    _library(conn, "101", "Sample Film")
    as_user("amy")
    tools.play_on_tv("101", "tv")
    tv.poll("playing", 10, 10)
    result = tools.tv_control("pause", "tv")
    assert not result.is_error
    assert [c["kind"] for c in tv.poll()["commands"]] == ["pause"]
    tools.tv_control("resume", "tv")
    assert [c["kind"] for c in tv.poll()["commands"]] == ["play"]


def test_a_film_is_refused_a_season_or_episode_and_nothing_starts(
    conn, tv, home, plex, amy, as_user
):
    _library(conn, "101", "Sample Film")
    as_user("amy")
    for extra in ({"season": 1}, {"episode": 2}, {"season": 1, "episode": 2}):
        refused = tools.play_on_tv("101", "tv", **extra)
        assert refused.is_error and "film" in _text(refused)
    assert conn.execute("SELECT 1 FROM audit_log WHERE action = 'sec:mcp.play'").fetchone() is None


def test_two_tvs_of_one_name_are_told_apart_by_tv_id(conn, app, tv, plex, amy, as_user):
    first = tv.pair(amy)
    other = Tv(app)
    second = other.pair(amy)
    conn.execute("UPDATE tvs SET name = 'Living Room'")
    conn.commit()
    as_user("amy")

    asked = tools.tv_control("pause", "living room")
    assert asked.is_error and f"tv_id {first}" in _text(asked) and f"tv_id {second}" in _text(asked)

    _library(conn, "101", "Sample Film")
    assert not tools.play_on_tv("101", tv_id=second).is_error
    other.poll("playing", 10, 10)
    done = tools.tv_control("pause", tv_id=second)
    assert not done.is_error and done.structured_content["tv_id"] == second
    assert [c["kind"] for c in other.poll()["commands"]] == ["pause"]
    assert tv.poll()["commands"] == []


def test_a_tv_id_of_another_users_tv_is_not_found_and_not_named(conn, tv, home, amy, bob, as_user):
    as_user("bob")
    refused = tools.tv_control("pause", tv_id=home)
    assert refused.is_error and str(home) not in _text(refused)
    assert tools.play_on_tv("101", tv_id=home).is_error
