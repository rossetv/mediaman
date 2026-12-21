"""Steering a person's TVs through the service, against the web's own fake Plex and TV page."""

# The fixtures of test_tv are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from mediaman.domain.library.metadata.plex_watch import PlexEpisode, PlexShow
from mediaman.domain.tv import control
from mediaman.web.repository import tv as repo
from mediaman.web.repository.watch_progress import save_progress
from mediaman.web.routes import tv as tv_routes
from tests.unit.web.test_tv import (  # noqa: F401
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


def _play(conn, app, name, tv_id, ref="101", **kwargs):
    kwargs.setdefault("confirm", False)
    return control.play(
        conn, app.state.config, name, tv_id, ref, client_ip="198.51.100.7", origin="mcp", **kwargs
    )


def _command(conn, app, name, tv_id, kind, **kwargs):
    return control.command(conn, app.state.config, name, tv_id, kind, **kwargs)


def test_list_tvs_shows_the_persons_tv_as_the_web_does(conn, app, tv, home, amy):
    listed = control.list_tvs(conn, "amy")
    assert listed == amy.get("/api/tvs").json()["tvs"]
    assert [t["id"] for t in listed] == [home]


def test_list_tvs_leaves_out_a_tv_paired_with_someone_else(conn, app, tv, home, bob):
    assert control.list_tvs(conn, "bob") == []


def test_a_play_started_here_is_picked_up_by_the_tv_and_kept_for_a_restart(
    conn, app, tv, home, plex, clock, monkeypatch
):
    shown = _play(conn, app, "amy", home, position_s=200)
    assert shown["play"]["rating_key"] == "101"
    key = repo.find(conn, home).token_hash
    assert repo.resume_state(conn, key)["rating_key"] == "101"

    lost = tv.poll("playing", 900, 700)["play"]["play_id"]
    _restart(monkeypatch, plex, clock)
    assert tv.poll()["play"] is None
    # The server picks the TV up on its next report, from where the poll of it was.
    assert _still_showing(tv, lost, position_s=905)["play"]["start_s"] == 905


def test_a_stop_given_here_is_not_resumed_after_a_restart(
    conn, app, tv, home, plex, clock, monkeypatch
):
    _play(conn, app, "amy", home)
    lost = tv.poll("playing", 900, 700)["play"]["play_id"]
    sent = _command(conn, app, "amy", home, "stop")
    assert isinstance(sent.id, int)
    _restart(monkeypatch, plex, clock)
    assert _still_showing(tv, lost, position_s=905)["play"] is None


@pytest.mark.parametrize("kind", ["pause", "play", "next"])
def test_a_command_reaches_the_tv(conn, app, tv, home, kind):
    _play(conn, app, "amy", home, ref="501" if kind == "next" else "101")
    tv.poll("playing", 10, 10)
    sent = _command(conn, app, "amy", home, kind)
    assert sent.id is not None
    if kind != "next":
        assert [c["kind"] for c in tv.poll()["commands"]] == [kind]


def test_a_seek_carries_its_place_and_asks_for_one(conn, app, tv, home):
    _play(conn, app, "amy", home)
    tv.poll("playing", 10, 10)
    _command(conn, app, "amy", home, "seek", value=500)
    assert [c["position_s"] for c in tv.poll()["commands"]] == [500]
    with pytest.raises(control.TvError) as refused:
        _command(conn, app, "amy", home, "seek")
    assert (refused.value.code, refused.value.status) == ("invalid", 422)


def test_a_tv_that_is_not_the_persons_is_not_found(conn, app, tv, home, bob):
    for act in (
        lambda: _play(conn, app, "bob", home),
        lambda: _command(conn, app, "bob", home, "pause"),
    ):
        with pytest.raises(control.NotYours) as refused:
            act()
        assert refused.value.status == 404


def test_a_tv_unpaired_from_the_person_is_gone(conn, app, tv, home, amy):
    amy_id = conn.execute("SELECT id FROM admin_users WHERE username = 'amy'").fetchone()[0]
    conn.execute("DELETE FROM tv_people WHERE user_id = ?", (amy_id,))
    conn.commit()
    tv_routes.get_players().mark_gone(amy_id, home, "removed", {})
    with pytest.raises(control.Gone) as refused:
        _play(conn, app, "amy", home)
    assert refused.value.status == 410


def test_a_title_outside_the_scanned_libraries_is_not_in_the_library(conn, app, tv, home):
    with pytest.raises(control.NotInLibrary) as refused:
        _play(conn, app, "amy", home, ref="301")
    assert refused.value.status == 404


def test_what_someone_else_plays_is_left_on_unless_confirmed(conn, app, tv, home, amy, bob):
    tv.pair(bob)
    _play(conn, app, "amy", home)
    with pytest.raises(control.InUse) as refused:
        _play(conn, app, "bob", home, ref="102")
    assert (refused.value.status, refused.value.extra["by"]) == (409, "amy")
    assert tv_routes.get_players().current(repo.find(conn, home).token_hash).user == "amy"

    shown = _play(conn, app, "bob", home, ref="102", confirm=True)
    assert shown["play"]["rating_key"] == "102"
    (detail,) = conn.execute(
        "SELECT detail FROM audit_log WHERE action = 'sec:tv.play_replaced'"
    ).fetchone()
    assert json.loads(detail[detail.index("{") :]) == {
        "device": "TV",
        "user": "amy",
        "origin": "mcp",
    }


def test_commands_are_limited_per_person(conn, app, tv, home, monkeypatch):
    monkeypatch.setattr(tv_routes, "_COMMAND_LIMITER", tv_routes.RateLimiter(1, 60, key="actor"))
    _play(conn, app, "amy", home)
    with pytest.raises(control.RateLimited) as refused:
        _command(conn, app, "amy", home, "pause")
    assert refused.value.status == 429
    assert "retry-after" in {k.lower() for k in refused.value.headers}


class _Plex:
    """A show of two seasons, as far as picking an episode reads it."""

    def get_show(self, key):
        seasons = [
            type("S", (), {"rating_key": "s1", "index": 1})(),
            type("S", (), {"rating_key": "s2", "index": 2})(),
        ]
        return PlexShow(key, "Orchard", "", None, None, None, "1", None, seasons)

    def get_season_episodes(self, key):
        first = 500 if key == "s1" else 510
        return [PlexEpisode(str(first + n), n, f"E{n}", 60, None) for n in (1, 2)]

    def next_episode(self, key):
        return PlexEpisode(str(int(key) + 1), 2, "Next", 60, None)


@pytest.fixture
def show(monkeypatch):
    monkeypatch.setattr(tv_routes, "open_plex", lambda *a, **k: _Plex())


def _seen(conn, key, *, position_s):
    save_progress(
        conn,
        username="amy",
        rating_key=key,
        media_item_id=None,
        show_rating_key="9",
        position_s=position_s,
        duration_s=60,
        played_s=position_s,
        now=datetime(2026, 1, 1, tzinfo=UTC),
    )


def _picked(conn, app, **kwargs) -> str:
    return control._title_key(conn, app.state.config, "amy", "9", None, None, **kwargs)


def test_an_episode_is_named_by_season_and_number(conn, app, show, amy):
    key = control._title_key(conn, app.state.config, "amy", "9", 2, 2, False)
    assert key == "512"


def test_next_up_starts_a_show_never_watched_from_its_first_episode(conn, app, show, amy):
    assert _picked(conn, app, next_up=True) == "501"


def test_next_up_goes_on_with_what_was_left_part_way(conn, app, show, amy):
    _seen(conn, "502", position_s=20)
    assert _picked(conn, app, next_up=True) == "502"


def test_next_up_moves_to_the_episode_after_one_watched(conn, app, show, amy):
    _seen(conn, "502", position_s=60)
    assert _picked(conn, app, next_up=True) == "503"
