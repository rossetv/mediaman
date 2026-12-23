"""A TV's quality steps on Automatic: what is allowed, what is kept, and what a restart goes on with."""

# ruff: noqa: F811

from __future__ import annotations

from dataclasses import replace

import pytest

from mediaman.domain.tv import players
from mediaman.web.repository import tv as repo
from mediaman.web.routes import tv as tv_routes
from tests.unit.web.test_cast import HEVC_PLAYLIST
from tests.unit.web.test_tv import (  # noqa: F401
    clock,
    lookups,
    person,
    plex,
)
from tests.unit.web.test_tv_device_app import amy, app, bob, home, tv  # noqa: F401


def _adapt(step="best", asked="auto", original_ok=True, hevc=False):
    return {
        "from": asked,
        "step": step,
        "run": "r1",
        "ladder": [],
        "file_kbps": 12000,
        "original_ok": original_ok,
        "hevc": hevc,
    }


def _adapting(tv, quality="auto", **adapt):
    """Start a play and say it adapts, as a start of Automatic does."""
    tv.post("play", {"rating_key": "101"})
    tv.poll("playing", 70)
    play = players.get_players().current(tv_routes.hash_token(tv.token))
    play.choice = replace(play.choice, quality=quality)
    play.tracks = {**play.tracks, "adapt": _adapt(**adapt)}
    return play


def _step(tv, play, what, to, kbps=3000):
    return tv.post("step", {"play_id": play.id, "what": what, "to": to, "kbps": kbps})


def _now(tv):
    return players.get_players().current(tv_routes.hash_token(tv.token))


def test_a_step_down_restarts_at_the_place_keeps_the_ask_and_is_remembered(tv, home, conn, caplog):
    play = _adapting(tv)
    caplog.set_level("INFO")

    resp = _step(tv, play, "down", "medium")

    assert resp.status_code == 200, resp.text
    after = _now(tv)
    assert after.id != play.id
    assert (after.choice.quality, after.choice.step, after.choice.adapt_run) == (
        "auto",
        "medium",
        "r1",
    )
    assert after.start_s == 70
    assert repo.adapt_quality(conn, home) == "medium"
    # The person's own choice for the TV is not touched by a step.
    assert repo.quality(conn, home, "amy") is None
    assert f"tv.step tv={home} play={play.id} down best->medium kbps=3000" in caplog.text


def test_a_step_up_restarts_but_does_not_write_the_memory(tv, home, conn):
    play = _adapting(tv, step="medium")

    assert _step(tv, play, "up", "best").status_code == 200

    assert _now(tv).choice.step == "best"
    assert repo.adapt_quality(conn, home) is None


def test_a_play_that_held_proves_its_step_without_a_restart(tv, home, conn):
    play = _adapting(tv, step="medium")

    assert _step(tv, play, "proven", "medium").status_code == 200

    assert _now(tv).id == play.id
    assert repo.adapt_quality(conn, home) == "medium"


@pytest.mark.parametrize(
    ("what", "to", "play"),
    [
        ("down", "best", {}),  # not lower
        ("up", "low", {}),  # not higher
        ("down", "nonsense", {}),
        ("down", "medium", {"quality": "low"}),  # hand-picked: never moves by itself
        ("up", "original", {}),  # Automatic never goes to Original
        ("up", "original", {"asked": "original", "step": "medium", "original_ok": False}),
        ("proven", "low", {}),  # not the step that plays
    ],
)
def test_a_step_that_is_not_allowed_is_refused_and_changes_nothing(tv, home, conn, what, to, play):
    started = _adapting(tv, **play)

    assert _step(tv, started, what, to).status_code == 409

    assert _now(tv).id == started.id
    assert repo.adapt_quality(conn, home) is None


def test_a_step_for_a_play_that_is_over_is_refused(tv, home, conn):
    play = _adapting(tv)
    assert tv.post("tracks", {"play_id": play.id, "quality": "low"}).status_code == 200

    assert _step(tv, play, "down", "low").status_code == 409
    assert repo.adapt_quality(conn, home) is None


def test_original_returns_when_it_was_asked_for_and_still_decodes(tv, home):
    play = _adapting(tv, quality="original", asked="original", step="medium")

    assert _step(tv, play, "up", "original").status_code == 200
    assert _now(tv).choice.step == "original"


def test_hevc_failing_marks_the_tv_by_its_browser_and_restarts_in_h264_at_the_same_step(
    tv, home, conn
):
    play = _adapting(tv, step="medium", hevc=True)
    tv.client.headers["User-Agent"] = "SomeTV/1.0"

    assert _step(tv, play, "nohevc", "medium").status_code == 200

    after = _now(tv)
    assert (after.choice.h264_only, after.choice.step, after.start_s) == (True, "medium", 70)
    assert repo.hevc_allowed(conn, home, "SomeTV/1.0") is False
    assert repo.hevc_allowed(conn, home, "SomeTV/2.0") is True


def test_nohevc_on_an_automatic_h264_play_is_refused_without_a_mark_or_restart(tv, home, conn):
    play = _adapting(tv, step="medium", hevc=False)
    tv.client.headers["User-Agent"] = "SomeTV/1.0"

    assert _step(tv, play, "nohevc", "medium").status_code == 409

    assert _now(tv).id == play.id
    assert repo.hevc_allowed(conn, home, "SomeTV/1.0") is True


def test_a_step_down_that_is_refused_leaves_the_memory_as_it_was(tv, home, conn, monkeypatch):
    play = _adapting(tv)
    monkeypatch.setattr(
        tv_routes, "_change_play", lambda *a, **k: tv_routes.respond_err("busy", status=409)
    )

    assert _step(tv, play, "down", "medium").status_code == 409

    assert repo.adapt_quality(conn, home) is None


def test_hand_picking_1080p_5000_is_stored_for_the_person_and_starts_at_that_step(tv, home, conn):
    play = _adapting(tv)

    assert tv.post("tracks", {"play_id": play.id, "quality": "1080p-5000"}).status_code == 200

    assert repo.quality(conn, home, "amy") == "1080p-5000"
    assert _now(tv).choice.quality == "1080p-5000"
    assert repo.adapt_quality(conn, home) is None


def _hand_picked(tv, hevc):
    tv.post("play", {"rating_key": "101"})
    tv.poll("playing", 70)
    play = players.get_players().current(tv_routes.hash_token(tv.token))
    play.choice = replace(play.choice, quality="low")
    play.tracks = {**play.tracks, "adapt": None, "hevc": hevc}
    return play


def test_hevc_failing_on_a_hand_picked_play_restarts_in_h264_at_its_quality(tv, home, conn):
    play = _hand_picked(tv, True)
    tv.client.headers["User-Agent"] = "SomeTV/1.0"

    assert _step(tv, play, "nohevc", "low").status_code == 200

    after = _now(tv)
    assert (after.choice.h264_only, after.choice.quality, after.start_s) == (True, "low", 70)
    assert repo.hevc_allowed(conn, home, "SomeTV/1.0") is False
    assert repo.adapt_quality(conn, home) is None
    assert repo.quality(conn, home, "amy") != "low"


def test_a_hand_picked_play_that_is_not_hevc_refuses_nohevc_and_every_step(tv, home, conn):
    play = _hand_picked(tv, False)
    assert _step(tv, play, "nohevc", "low").status_code == 409
    play = _hand_picked(tv, True)
    assert _step(tv, play, "down", "low").status_code == 409
    assert _now(tv).id == play.id
    assert repo.hevc_allowed(conn, home, "SomeTV/1.0") is True


def test_a_quality_picked_by_hand_starts_afresh_and_never_writes_the_memory(tv, home, conn):
    play = _adapting(tv, step="medium")

    assert tv.post("tracks", {"play_id": play.id, "quality": "low"}).status_code == 200

    after = _now(tv)
    assert (after.choice.quality, after.choice.step, after.choice.adapt_run) == ("low", None, None)
    assert repo.adapt_quality(conn, home) is None
    assert repo.quality(conn, home, "amy") == "low"


def test_the_step_a_play_is_on_shows_to_the_tv_and_the_phone(tv, home, amy):
    _adapting(tv, step="medium")

    assert tv.poll()["play"]["adapt"]["step"] == "medium"
    assert amy.get(f"/api/tvs/{home}").json()["tv"]["play"]["adapt"]["step"] == "medium"


def test_a_play_with_nothing_to_adapt_says_adapt_is_null(tv, home):
    tv.post("play", {"rating_key": "101"})
    assert tv.poll()["play"]["adapt"] is None


def test_what_a_restart_resumes_keeps_the_step_the_run_and_h264(tv, home):
    play = _adapting(tv)
    play.choice = replace(play.choice, step="low", adapt_run="r9", h264_only=True)

    state = tv_routes._resume_state(players.get_players(), play)
    choice = tv_routes._resumed_choice(state)

    assert (choice.step, choice.adapt_run, choice.h264_only) == ("low", "r9", True)


def test_a_resume_record_from_before_steps_still_loads():
    old = {"quality": "auto", "subtitle": None, "audio": "21", "autoplay": True}

    choice = tv_routes._resumed_choice(old)

    assert choice == players.Choice(quality="auto", audio="21")


def test_a_hand_picked_hevc_play_can_fall_back_to_h264_without_the_tracks_set_by_hand(
    tv, home, amy, plex, conn
):
    plex.video_decision = "transcode"
    plex.playlist = HEVC_PLAYLIST
    tv.poll(decodes={"hevc_mp4": True})
    started = amy.post(f"/api/tvs/{home}/play", json={"rating_key": "101", "quality": "medium"})
    assert started.status_code == 200, started.text

    play = tv.poll()["play"]
    assert play["hevc"] is True
    tv.client.headers["User-Agent"] = "SomeTV/1.0"

    assert _step(tv, _now(tv), "nohevc", "medium").status_code == 200

    assert _now(tv).choice.h264_only is True
    assert repo.hevc_allowed(conn, home, "SomeTV/1.0") is False


def test_a_step_down_right_after_mediaman_was_slow_to_answer_the_tv_waits_and_changes_nothing(
    tv, home, conn, monkeypatch, clock
):
    play = _adapting(tv)
    with monkeypatch.context() as slow:
        slow.setattr(tv_routes, "_SLOW_POLL_S", 0.0)
        tv.poll("playing", 71)

    # A 5xx has the TV ask again later, should its picture still stall by then.
    assert _step(tv, play, "down", "medium").status_code == 503
    assert _now(tv).id == play.id
    assert repo.adapt_quality(conn, home) is None

    clock.now += 61
    tv.poll("playing", 132)
    assert _step(tv, play, "down", "medium").status_code == 200
