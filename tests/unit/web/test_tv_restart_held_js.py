"""tv.js under node: a film goes on from what the TV holds of it as mediaman restarts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_harness.js"


def _run(how: str, scenario: str = "restartHeld"):
    result = run_node(
        HARNESS, "adapting", scenario, how, node_args=("--expose-internals",), timeout=60
    )
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["errors"] == []
    return out


@pytest.mark.parametrize("how", ["on", "error"])
def test_a_restart_plays_on_what_the_tv_holds_and_loads_the_new_stream_where_that_ends(
    how: str,
) -> None:
    out = _run(how)
    # 20 s were held: all but the last moments are played, and nothing of the film is skipped.
    assert out["waited"] >= 16 and 0 <= out["held"] <= 3, out
    # mediaman hears of its own play meanwhile, no controls show, and the last picture is held
    # over the change of streams.
    assert out["reported"] == "playing"
    assert not out["controls"] and "on" in out["picture"], out


def test_a_film_that_freezes_on_what_it_holds_loads_the_new_stream_at_once() -> None:
    assert 3 <= _run("stuck")["waited"] <= 6


def test_a_seek_past_what_is_held_loads_the_new_stream_there() -> None:
    out = _run("seek")
    assert out["loadedAt"] == 900 and out["waited"] <= 6, out


def test_a_change_made_on_a_phone_does_not_wait_for_what_is_held() -> None:
    assert _run("picked")["waited"] <= 2


def test_a_film_started_again_only_in_a_later_answer_plays_on_meanwhile_and_loses_no_place() -> (
    None
):
    out = _run("later", "restartUnsure")
    assert out["took"] >= 16 and 0 <= out["end"] - out["at"] <= 3, out
    # Asked for from the first answer, with where the film is by then.
    assert out["asks"][0][0] == "p1" and out["asks"][0][1] >= out["lostAt"], out


def test_a_film_started_again_after_what_is_held_ran_out_goes_on_from_there() -> None:
    out = _run("late", "restartUnsure")
    assert 30 <= out["took"] <= 32 and out["end"] - out["at"] <= 3, out


def test_a_film_never_started_again_says_so_over_its_last_picture_and_goes_on_asking() -> None:
    out = _run("never", "restartUnsure")
    assert out["ended"] is None and out["pill"] == "nw on" and len(out["asks"]) > 10, out
    assert 0 <= out["end"] - out["asks"][-1][1] <= 3, out


def test_a_paused_film_stays_paused_where_it_is_until_it_is_started_again() -> None:
    out = _run("paused", "restartUnsure")
    assert out["ended"] is None and out["paused"] and out["at"] == out["lostAt"], out
    assert out["asks"][0][2] is True


@pytest.mark.parametrize(
    ("how", "within"),
    [("refused", 2), ("stopped", 2), ("stop", 4), ("stopafter", 4), ("unpaired", 5)],
)
def test_a_film_that_was_stopped_or_is_not_to_go_on_ends_at_once(how: str, within: int) -> None:
    out = _run(how, "restartUnsure")
    assert out["ended"] is not None and out["ended"] <= within, out


def test_another_title_from_a_phone_takes_the_place_of_a_lost_film_at_once() -> None:
    assert 3 <= _run("other", "restartUnsure")["took"] <= 5


def test_hls_js_stops_asking_for_the_old_stream_and_waits_out_a_slow_segment() -> None:
    out = _run("", "restartHls")
    assert out["early"] == ["stopLoad"] and out["kept"], out
    assert out["streams"] == 2 and "destroy" in out["then"], out
    assert 0 <= out["end"] - out["place"] <= 3, out
    # hls.js drops a segment not begun in 10 s and asks anew, so one that takes 15 s never came.
    assert out["wait"]["default"]["maxTimeToFirstByteMs"] >= 20000
