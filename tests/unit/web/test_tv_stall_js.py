"""tv.js under node: a film whose stream fails as it waits on the network."""

from __future__ import annotations

from functools import partial
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "tv_harness.js"


_run = partial(run_harness, HARNESS, node_args=("--expose-internals",), timeout=60)


@pytest.mark.parametrize("film", ["ok", "plain"])
def test_a_stream_lost_in_a_wait_is_started_again_from_its_place_and_its_format_not_kept(
    film,
) -> None:
    out = _run("waitFails", film)
    assert out["kept"] is None
    assert "error" not in out["reports"]
    # Asked once, playing on from where it was, with nothing said of what this TV decodes.
    assert out["asked"] == [{"play_id": "p1", "what": "again", "paused": False}]
    assert 100 <= out["start"] < 102 and out["src"]
    said = "Plex stopped sending the picture Your place is kept. Trying again by itself."
    assert out["waiting"] == out["says"] == said


def test_a_stream_lost_in_a_wait_that_cannot_reach_plex_says_so() -> None:
    out = _run("waitFails", "unreachable")
    assert "error" not in out["reports"] and out["kept"] is None
    assert "couldn’t reach Plex" in out["says"] and "open the picture" not in out["says"]


def test_a_wait_with_plex_out_of_reach_says_so_and_goes_on_trying_until_it_starts() -> None:
    out = _run("waitFails", "down")
    assert out["down"].startswith("mediaman couldn’t reach Plex")
    assert "Trying again by itself" in out["down"]
    # Asked again at each break, no sooner than the spacing allows: three by the first check,
    # and once more, which is answered, after the next 45 s without a picture.
    assert (out["again"], out["back"]) == (3, 4)
    assert "error" not in out["reports"] and out["src"]
    assert out["says"].startswith("Plex stopped sending the picture")


@pytest.mark.parametrize("plex", ["network", "down"])
def test_a_stream_that_fails_as_hls_plays_on_its_buffer_is_started_again_and_never_called_the_tvs(
    plex,
) -> None:
    out = _run("hlsFails", plex)
    assert out["moving"] == "playing"
    assert out["asks"] == [{"play_id": "p1", "what": "again", "paused": False}]
    assert "error" not in out["reports"] and out["kept"] is None
    said = (
        "Plex stopped sending the picture" if plex == "network" else "mediaman couldn’t reach Plex"
    )
    assert out["says"].startswith(said)


def test_a_film_whose_starts_again_never_come_says_it_stopped_coming() -> None:
    out = _run("hlsFails", "again")
    # Plex's, it is started again till its three minutes are up, every play in turn.
    assert [ask["play_id"] for ask in out["asks"]][:3] == ["p1", "p2", "p3"]
    # It played before Plex stopped sending it: it stopped coming, not that it never started, nor
    # that Plex was out of reach or that the TV could not open the picture.
    assert (
        "This stopped coming" in out["says"]
        and "couldn’t get the rest of it from Plex" in out["says"]
    )
    assert "reach Plex" not in out["says"] and "open the picture" not in out["says"]


def test_a_film_plex_stopped_sending_says_so_while_it_tries_again_and_gives_up_in_time() -> None:
    out = _run("hlsCut")
    assert out["early"].startswith("Plex stopped sending the picture")
    assert "Trying again by itself" in out["early"]
    # Its new stream has not played yet, but it is the same film going on, not a start.
    assert out["restarted"].startswith("Plex stopped sending the picture")
    assert "is starting it" not in out["restarted"]
    assert out["error"] and "open the picture" not in out["late"]
    assert ">Try again<" in out["html"] and ">Back<" in out["html"]
    # Tried again by hand, it is still Plex that is waited for, never this TV's picture.
    assert out["retried"].startswith("Plex stopped sending the picture")
    assert out["blamed"] is None


PLEX_STOPPED = "Plex stopped sending the picture Your place is kept. Trying again by itself."


# "broken": the TV saw the stream break before mediaman said it had ended.
@pytest.mark.parametrize("how", ["playing", "broken"])
def test_a_film_whose_stream_ends_on_the_server_waits_over_its_last_picture_and_plays_on(
    how,
) -> None:
    out = _run("goneMidFilm", how)
    # From the ask to the new stream, one wait: not a start, nor an error that mends itself.
    assert out["said"] == [PLEX_STOPPED]
    # Taken once, while the video still had it.
    assert (out["frames"], out["taken"]) == (["on"], 1)
    assert out["asks"] == [{"play_id": "p1", "what": "again", "paused": False}]
    assert out["back"] == {"pill": "nw on", "frame": ""}
    assert out["after"]["pill"] == "nw" and "Pause" in out["after"]["says"]


def test_a_paused_film_whose_stream_ends_on_the_server_waits_and_stays_paused() -> None:
    out = _run("goneMidFilm", "paused")
    assert (out["said"], out["frames"]) == (["Waiting for the picture"], ["on"])
    assert out["asks"] == [{"play_id": "p1", "what": "again", "paused": True}]
    assert "Paused" in out["after"]["says"]
    # Minutes later too: a paused film is not one that stopped coming.
    assert "Paused" in out["late"] and out["paused"]


def test_a_pause_as_the_ended_stream_is_waited_for_is_kept_by_the_new_one() -> None:
    out = _run("goneMidFilm", "pauses")
    assert out["said"] == [PLEX_STOPPED]
    assert "Paused" in out["after"]["says"] and out["paused"]
    # Minutes later too: its new stream came, so it did not stop coming.
    assert "Paused" in out["late"]


def test_a_start_again_that_brings_no_new_stream_ends_the_wait_with_try_again() -> None:
    [waited, ended] = _run("goneMidFilm", "nothing")["said"]
    assert waited == PLEX_STOPPED
    assert "It stopped on the server" in ended and "Try again" in ended


def test_a_start_again_that_is_refused_ends_the_wait_with_why_and_try_again() -> None:
    out = _run("goneMidFilm", "refused")
    [waited, ended] = out["said"]
    assert waited == PLEX_STOPPED
    assert "couldn’t reach Plex" in ended and "Try again" in ended
    assert out["late"] == ended


def test_the_stop_key_as_the_ended_stream_is_waited_for_stops_the_film() -> None:
    out = _run("goneMidFilm", "stops")
    assert [ask["what"] for ask in out["asks"]] == ["again", "stop"]
    assert "Glass Orchard" not in out["after"]["says"] and out["paused"]


def test_a_film_whose_stream_ends_before_its_picture_played_is_still_starting() -> None:
    out = _run("goneMidFilm", "never")
    assert out["said"][0] == "Starting" and "maren is starting it" in out["said"][-1]
    assert not any("Plex" in said for said in out["said"])


def test_a_film_stopped_as_its_ended_stream_is_waited_for_tells_mediaman_where_it_got_to() -> None:
    out = _run("goneStop")
    assert out["told"]["state"] == "paused" and abs(out["told"]["at"] - out["at"]) <= 2


def test_a_film_plex_stopped_sending_is_never_blamed_on_the_tv_as_it_starts_again() -> None:
    out = _run("nativeCut")
    assert out["kept"] is None and "tv" not in out["errors"]
    assert out["says"].startswith("Plex stopped sending the picture")


def test_a_restart_that_plays_a_moment_before_failing_again_still_says_plex_stopped() -> None:
    out = _run("nativeCutBlip")
    assert out["says"].startswith("Plex stopped sending the picture")


def test_a_film_paused_as_it_comes_back_from_the_wait_for_plex_stays_paused() -> None:
    out = _run("nativeCutBlip", "pause")
    assert out["waiting"].startswith("Plex stopped sending the picture")
    assert "Paused" in out["says"] and out["errors"] == []


def test_the_controls_title_makes_way_for_the_wait_s_pill_in_its_corner_and_comes_back() -> None:
    out = _run("waitOverTitle")
    assert (
        out["waiting"]["pill"] == "nw on" and "Waiting for the picture" in out["waiting"]["words"]
    )
    # Drawn again as the pill fades, the title waits for it to go before it shows.
    assert out["fading"] == {"pill": "nw", "title": "0"}
    assert (out["shown"], out["after"]) == ("", "")


def test_the_wait_for_plex_stays_on_screen_through_restarts_that_play_a_moment() -> None:
    out = _run("cutSteady")
    assert out["first"] == 0 and out["offs"] == 0
    # One page behind it, not the controls each time a restart plays a moment.
    assert out["pages"] == ["buf"]


def test_a_restart_that_plays_on_shows_its_film_under_the_pill_till_it_has_played_a_while() -> None:
    out = _run("cutRecovers")
    assert out["frozen"] == 0 and out["pill"] == ["nw on"]
    assert out["after"] == {"at": 7960, "pill": "nw", "frame": ""}


@pytest.mark.parametrize("after", ["500", "1500"])
def test_ok_as_a_film_starts_moving_under_the_long_wait_s_page_does_not_stop_it(after) -> None:
    out = _run("cutLongRecovers", after)
    assert out["long"]
    assert "stop" not in out["asks"] and out["src"] and not out["paused"]


def test_ok_as_a_film_comes_back_from_a_long_wait_for_plex_does_not_stop_it() -> None:
    out = _run("cutLongRecovers")
    assert out["long"]
    assert "stop" not in out["asks"] and out["src"] and not out["paused"]
    # The wait's page holds under the pill, its Stop gone with the dark.
    assert (out["screen"], out["stop"], out["pill"]) == ("buf", False, "nw on")


def test_mediaman_out_of_reach_is_never_said_to_be_plex_before_or_after() -> None:
    out = _run("outage")
    assert not any("Plex" in said for said in out["during"] + out["after"])
    assert any("Waiting for the picture" in said for said in out["during"])


def test_a_stream_that_fails_with_more_of_it_in_hand_plays_that_and_goes_on_from_its_end() -> None:
    out = _run("breakAhead")
    # It plays to within the last two seconds it holds, and the stream loaded anew starts where
    # the picture stopped: nothing played twice.
    assert out["ran"] >= 8 and out["from"] == out["stopped"]


def test_plex_failing_every_segment_is_tried_again_for_three_minutes_before_the_error() -> None:
    out = _run("plexDownLong")
    assert out["words"] and all(
        w.startswith("Plex stopped sending the picture") for w in out["words"]
    )
    assert "Try again" not in out["said"]["minute"] and "Try again" not in out["said"]["late"]
    # A film that played: it stopped coming, not that it did not start.
    assert out["ended"] and "This stopped coming" in out["said"]["end"]
    # Started again no faster than one ask in 5 s, further apart as it goes on.
    assert out["gaps"] and min(out["gaps"]) >= 5000 and max(out["gaps"]) >= 20000


def test_a_film_stopped_while_plex_is_waited_for_tells_mediaman_where_it_got_to() -> None:
    out = _run("cutStop")
    assert out["long"] and ["paused", out["at"]] in out["told"]
    # Told once its stop is answered, so that a title beneath shows Resume at that place.
    assert out["ended"] == [1]


@pytest.mark.parametrize(
    ("how", "over"), [("played", "This stopped coming"), ("never", "This didn&rsquo;t start")]
)
def test_plex_out_of_reach_reads_as_a_wait_for_plex_and_ends_as_the_film_went(how, over) -> None:
    out = _run("plexUnreachable", how)
    # Not the title of a TV that cannot open the picture, beside words that it is trying again.
    assert out["trying"].startswith("mediaman Waiting for Plex") and "by itself" in out["trying"]
    assert "play here" not in out["over"] and over in out["over"]


def test_the_long_wait_s_page_holds_through_a_start_again_that_plays_a_second() -> None:
    out = _run("longBlip")
    assert out["before"] and out["gone"] == 0


def test_a_film_broken_by_mediaman_restarting_is_never_said_to_be_plex() -> None:
    out = _run("restartBlip")
    assert not any("Plex" in said for said in out["said"])


def test_once_plex_is_waited_for_each_break_asks_for_the_film_again() -> None:
    out = _run("slowBreaks")
    # A break of hls.js comes after half a minute of its own retries: each is enough, not three.
    assert out["asked"][:3] == [30, 60, 90]


@pytest.mark.parametrize("when", ["shown", "frozen"])
def test_a_picture_that_fails_to_decode_after_it_showed_is_converted_and_its_sort_not_kept(
    when,
) -> None:
    out = _run("decodeLate", when)
    [asked] = out["asks"]
    # Converted for this play: a sort that showed its picture here is never kept as failing.
    assert asked["decodes"]["failed"] == ["hevc-mp4"]
    assert out["kept"] is None and out["told"] == []


def test_hls_that_cannot_decode_an_original_it_showed_converts_it_and_keeps_nothing() -> None:
    out = _run("hlsFails", "decode")
    [asked] = out["asks"]
    assert asked["decodes"]["failed"] == ["hevc-mp4"] and out["kept"] is None


def test_a_converted_stream_hls_cannot_decode_is_not_started_again_or_blamed_on_plex() -> None:
    out = _run("hlsFails", "converted")
    assert out["asks"] == [] and out["kept"] is None
    assert "error" in out["reports"]
    assert "couldn’t open the picture" in out["says"] and "Plex" not in out["says"]


def test_an_original_that_freezes_again_once_its_stream_came_is_converted_for_this_play_alone() -> (
    None
):
    out = _run("freezes", "original")
    [asked] = out["asks"]
    assert asked["decodes"]["failed"] == ["hevc-mp4"]
    # Only suspected: nothing is kept, and the next play is asked for as it is.
    assert out["kept"] is None and out["told"] == []


def test_a_converted_picture_that_keeps_freezing_with_plex_answering_soon_says_it_cant_play() -> (
    None
):
    out = _run("freezes", "converted")
    assert out["asks"] == [] and out["erredAt"] < 150
    assert "open the picture" in out["says"] and "Plex" not in out["says"]


def test_network_blips_a_minute_or_more_apart_are_each_forgiven() -> None:
    out = _run("blips", "3", "70")
    # Each is loaded anew where it stands; none is taken for a stream that keeps breaking.
    assert out["asks"] == []
    assert out["reloads"] == 3


def test_network_blips_in_quick_succession_still_ask_the_server_to_start_again() -> None:
    out = _run("blips", "3", "10")
    assert out["asks"] == ["again"]
