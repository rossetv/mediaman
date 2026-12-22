"""dl-panel.js run under node against a fake DOM: what the download pill opens."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

HARNESS = Path(__file__).parent / "js" / "dl_panel_harness.js"


def _run(scenario: str):
    result = subprocess.run(
        ["node", str(HARNESS), scenario], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _heads(groups) -> list[str]:
    return [g["head"] for g in groups]


def test_an_admin_sees_everybody_s_downloads_grouped_with_who_asked_and_the_speed() -> None:
    groups = _run("admin")["groups"]
    assert _heads(groups) == [
        "Downloading218.4\u00a0MB/s",
        "Importing1",
        "Needs attention1",
        "Waiting to download2",
        "Coming up3",
    ]
    down = groups[0]["rows"]
    assert [(r["top"], r["line"], r["who"]) for r in down] == [
        ("T164%", "12 min left · 2.8 of 4.4 GB", "Asked by sam"),
        ("T2S1 E631%", "<1m left · 600 MB of 1.9 GB", "Asked by you"),
    ]
    assert groups[1]["rows"][0]["top"] == "T3S2 E1–3"
    stuck = groups[2]["rows"][0]
    assert (stuck["line"], stuck["hint"], stuck["who"]) == (
        "Stalled: no progress for 6 hours",
        "Fix it in Radarr: Activity → Queue",
        "Asked by sam and 2 others",
    )


def test_a_link_or_picture_with_control_characters_is_not_followed_or_drawn() -> None:
    rows = _run("unsafeHrefs")
    assert rows == [
        ["T10%", None, None],
        ["T20%", None, "/api/poster/2?w=100"],
        ["SoonFri", None, None],
    ]


def test_an_admin_is_offered_try_again_and_abandon_only_where_the_server_allows_them() -> None:
    groups = _run("admin")["groups"]
    acts = {r["top"]: r["acts"] for g in groups for r in g["rows"] if r["acts"]}
    assert acts == {"T4": ["Try T4 again"], "T5": ["Abandon T5"]}


def test_abandon_opens_its_dialog_and_try_again_asks_before_it_is_sent() -> None:
    out = _run("tryAgain")
    assert out["asked"]["posted"] == [["abandon", "5"]]
    assert out["asked"]["label"] == "Confirm: try T4 again"
    assert out["asked"]["focused"] is True
    assert out["asked"]["held"] is True
    assert out["posted"] == [["abandon", "5"], ["/api/downloads/4/try-again", {}]]


def test_once_tried_again_the_row_says_it_is_looking_and_offers_it_no_more() -> None:
    row = _run("tryAgain")["row"]
    assert row["line"] == "Looking for another copy"
    assert row["acts"] == []


def test_a_row_says_it_is_looking_for_another_copy_until_it_hears_and_says_how_that_went() -> None:
    out = _run("engineTryAgain")
    assert (out["sent"]["line"], out["sent"]["acts"]) == ("Looking for another copy", [])
    assert out["refused"]["acts"] == ["Try Tengine:t1 again"]
    assert out["toasts"] == ["Couldn’t try it again. Try again."]
    assert out["waiting"] == [
        ["Looking for another copy", None],
        ["No other copy found yet", "mediaman keeps looking"],
        ["No other copy found yet", "The file you have is kept"],
    ]


def test_a_confirmed_try_again_hands_the_focus_to_the_panel_not_the_row() -> None:
    assert _run("tryAgain")["focused"] == "dl-pop__panel"


def test_a_try_again_the_server_did_not_take_is_offered_again_on_the_next_answer() -> None:
    out = _run("tryAgainNotTaken")
    assert out["marked"]["line"] == "Looking for another copy"
    assert out["olderAnswer"]["line"] == "Looking for another copy"
    assert out["nextAnswer"]["line"] == "Stalled: no progress for 6 hours"
    assert out["nextAnswer"]["acts"] == ["Try T4 again"]


def test_a_try_again_asked_about_is_let_go_by_escape_or_a_press_elsewhere() -> None:
    out = _run("tryAgainLetGo")
    assert out["afterEscape"] == {"label": "Try T4 again", "taken": True, "focused": True}
    assert out["idleEscape"] is False
    assert out["afterPress"] == "Try T4 again"
    assert out["posted"] == []


def test_an_item_that_needs_attention_is_never_offered_abandon() -> None:
    assert _run("attentionAbandon") == []


def test_the_panel_stops_asking_while_the_tab_is_hidden_and_asks_at_once_when_shown() -> None:
    out = _run("hidden")
    assert out["open"] == {"asks": 1, "pending": 1}
    assert out["hiding"] == 0
    assert out["whileHidden"] == 1
    assert out["shown"] == 2
    assert out["pending"] == 1


def test_an_answer_that_comes_while_the_tab_is_hidden_asks_for_no_other() -> None:
    assert _run("hiddenAnswer") == 0


def test_a_row_with_no_poster_draws_the_stand_in_a_card_draws() -> None:
    rows = [r for g in _run("admin")["groups"] for r in g["rows"]]
    assert [r["top"] for r in rows if r["noart"]] == [
        "T5",
        "BrightwaterS1 E7 · Tomorrow",
        "Orchard RoadFri",
        "Kite SeasonFri 18 Dec",
    ]


def test_a_viewer_sees_only_their_own_and_never_what_radarr_says_or_who_asked() -> None:
    groups = _run("viewer")["groups"]
    rows = [r for g in groups for r in g["rows"]]
    assert [r["top"] for r in rows] == ["T2S1 E631%", "T4", "T5", "Orchard RoadFri"]
    assert rows[1]["line"] == "Won’t finish until an admin sorts it out"
    assert all(r["who"] is None and r["acts"] == [] for r in rows)
    assert "MB/s" not in "".join(_heads(groups))


def test_a_download_waiting_for_room_is_amber_with_no_bar_and_names_the_disk_to_an_admin_alone() -> (
    None
):
    out = _run("space")
    admin = out["admin"]["rows"]
    assert [(r["top"], r["line"]) for r in admin] == [
        ("T1", "Waiting for space"),
        ("T2Season 2", "Making room"),
        ("T3", "Moving into your library"),
    ]
    assert out["admin"]["bars"] == out["viewer"]["bars"] == [False, False, True]
    assert all("is-looking" in r["tone"] and "is-alert" not in r["tone"] for r in admin[:2])
    assert [r["hint"] for r in admin[:2]] == [
        "Needs 38 GB on /media/movies. Nothing there is reclaimable.",
        "Evicting older titles from /media/tv, 51 GB",
    ]
    viewer = out["viewer"]["rows"]
    assert [r["hint"] for r in viewer[:2]] == [
        "It carries on by itself once there is room. An admin has been told.",
        "A moment: older titles are being evicted",
    ]
    assert "/media/" not in "".join(r["hint"] or "" for r in viewer)


def test_coming_up_is_split_into_this_week_and_later_by_the_day() -> None:
    coming = _run("admin")["groups"][-1]
    assert coming["when"] == ["This week", "Later"]
    assert [r["top"] for r in coming["rows"]] == [
        "BrightwaterS1 E7 · Tomorrow",
        "Orchard RoadFri",
        "Kite SeasonFri 18 Dec",
    ]


def test_nothing_downloading_says_so_in_the_reader_s_own_words() -> None:
    out = _run("empty")
    assert out["admin"] == {
        "words": "Nothing downloadingAnything anyone asks for shows up here.",
        "groups": 0,
    }
    assert out["viewer"]["words"] == "Nothing downloadingAnything you ask for shows up here."


def test_before_its_answer_the_panel_draws_no_row_it_would_redraw_in_another_shape() -> None:
    # What the pill knows has no Asked by and no controls; its titles that are done are drawn,
    # as the panel's own answer leaves those out (proved on their own below).
    out = _run("first")
    assert [g["head"] for g in out["groups"]] == ["Ready1"]


def test_a_reopened_panel_draws_the_last_answer_at_once() -> None:
    out = _run("reopen")
    assert out["again"] == out["first"] == [["T10%"]]


def test_shut_the_panel_reads_ahead_as_the_pill_s_downloads_change_and_opens_drawn_from_it() -> (
    None
):
    out = _run("ahead")
    assert sorted(out["first"]) == ["/api/downloads", "/api/downloads/coming-up"]
    assert out["same"] == []
    assert out["changed"] == ["/api/downloads"]
    row = out["opened"][0]["rows"][0]
    assert row["line"] == "Looking for a copy · searched 20×"
    assert row["who"] == "Asked by sam"
    assert row["acts"] == ["Abandon T5"]
    assert out["opened"][-1]["head"].startswith("Coming up")
    assert "/api/downloads" not in out["whileOpen"]


def test_the_panel_draws_the_small_poster_from_the_pill_and_the_same_from_its_own_answer() -> None:
    out = _run("small")
    assert out["before"] == ["/api/poster/9?w=100"]
    assert out["after"][0] == out["before"][0]


def test_shut_the_panel_reads_a_stale_answer_again_and_as_the_pointer_comes_to_the_pill() -> None:
    out = _run("aheadAgain")
    assert (out["fresh"], out["stale"]) == (0, 1)
    assert (out["hoveredSoon"], out["hovered"], out["focused"]) == (0, 1, 1)


def test_shut_the_panel_waits_a_while_after_a_failed_read() -> None:
    out = _run("aheadAgain")
    assert (out["failed"], out["soonAfter"], out["muchLater"]) == (1, 0, 1)


def test_a_download_with_no_small_poster_is_drawn_with_its_poster() -> None:
    assert _run("small")["after"][1:] == [
        "/api/watch/img/tmdb/w185/5.jpg",
        "/api/watch/img/tmdb/w342/6.jpg",
    ]


def test_the_abandon_question_is_given_the_small_poster() -> None:
    assert _run("small")["abandon"] == "/api/watch/img/tmdb/w185/5.jpg"


def test_an_address_or_picture_off_this_site_is_never_used() -> None:
    rows = [r for g in _run("admin")["groups"] for r in g["rows"]]
    t5 = next(r for r in rows if r["top"] == "T5")
    assert (t5["href"], t5["poster"]) == (None, None)


def test_a_service_that_does_not_answer_is_said_at_the_top() -> None:
    assert _run("outage") == "Downloads aren’t available right now"


def test_a_panel_that_cannot_vouch_for_the_downloads_never_says_nothing_is_downloading() -> None:
    out = _run("unknown")
    assert out["failed"] == "Can’t check downloads right now."
    assert out["outage"] == "Radarr can’t be reached"


def test_titles_the_pill_says_are_ready_are_listed_first_with_play_where_playable() -> None:
    groups = _run("ready")["admin"]["groups"]
    rows = {r["top"]: r for r in groups[0]["rows"]}
    # Only the reader's own, as the pill announces them: an admin too.
    assert list(rows) == ["Glass Harbour", "Elsewhere", "Quiet Show"]
    assert groups[0]["head"] == "Ready3"
    harbour = rows["Glass Harbour"]
    assert (harbour["line"], harbour["href"]) == ("Ready to watch", "/movie/glass-harbour-tmdb7")
    assert (harbour["play"], harbour["acts"]) == ("/watch/movie/7", ["Play Glass Harbour"])
    # Not playable yet: in its normal group, said so in a neutral colour, with nothing to play.
    waiting = groups[1]["rows"][0]
    assert (groups[1]["head"], waiting["top"]) == ("Importing1", "Low Tide")
    assert (waiting["line"], waiting["acts"], waiting["tone"]) == (
        "In your library soon",
        [],
        "dl-pop__line",
    )
    assert rows["Glass Harbour"]["tone"] == "dl-pop__line is-ready"
    # An address off this site is never offered.
    assert rows["Elsewhere"]["play"] is None


def test_a_viewer_is_shown_only_their_own_ready_titles_and_no_empty_card_beside_them() -> None:
    out = _run("ready")["viewer"]
    assert [r["top"] for r in out["groups"][0]["rows"]] == [
        "Glass Harbour",
        "Elsewhere",
        "Quiet Show",
    ]
    assert "Nothing downloading" not in out["words"]


def test_a_title_the_pill_hears_is_ready_is_drawn_without_waiting_for_the_next_answer() -> None:
    assert _run("readyLater") == ["Ready1"]


def test_a_poll_that_fails_later_says_so_and_keeps_the_last_list() -> None:
    out = _run("laterFailure")
    assert out["empty"] == {"words": "Can’t check downloads right now.", "heads": []}
    listed = out["listed"]
    assert listed["words"].startswith("Can’t check downloads right now.")
    assert listed["heads"][0] == "Downloading218.4\u00a0MB/s"


def test_a_failed_asking_is_said_to_an_admin_and_a_viewer_alike() -> None:
    out = _run("failureByRole")
    for role in ("admin", "viewer"):
        assert out[role]["first"] == "Can’t check downloads right now."
        assert out[role]["later"] == "Can’t check downloads right now."


def test_a_show_with_no_poster_gets_the_tv_glyph_not_the_film_one() -> None:
    rows = {r["top"]: r for r in _run("ready")["admin"]["groups"][0]["rows"]}
    assert rows["Quiet Show"]["tv"] is True
    assert rows["Quiet Show"]["href"] == "/show/quiet-show-tmdb5"
    assert rows["Elsewhere"]["tv"] is False


def test_a_download_held_for_room_offers_try_again_and_stop_waited_for_or_not() -> None:
    out = _run("heldForRoom")
    waits, stuck = sorted(out["admin"], key=lambda r: r["line"] != "Waiting for space")
    assert waits["acts"] == ["Try T8 again", "Stop T8"]
    assert stuck["acts"] == ["Try T7 again", "Stop T7"]
    # A viewer is offered nothing, and told the truth of one that is not waited for.
    assert [r["acts"] for r in out["viewer"]] == [[], []]
    assert ("There’s no room on the disk for it", "It’s added by itself once there is room") in [
        (r["line"], r["hint"]) for r in out["viewer"]
    ]


def test_a_try_for_another_copy_that_is_over_is_not_counted_as_waiting_and_can_be_cleared() -> None:
    out = _run("finished")
    assert _heads(out["groups"]) == ["Waiting to download1", "Finished1"]
    (row,) = out["groups"][1]["rows"]
    assert (row["line"], row["hint"]) == ("No better copy was found", "The file you have stays")
    assert row["acts"] == ["Clear Tengine:replace-movie-4"]
    assert out["posted"] == [["/api/downloads/engine%3Areplace-movie-4/clear", {}]]
    assert out["after"] == ["Waiting to download1"]


def test_a_kept_download_stands_apart_with_remove_as_its_one_action() -> None:
    out = _run("kept")
    assert _heads(out["groups"]) == ["Waiting to download1", "Couldn’t be placed1"]
    assert out["groups"][1]["rows"][0]["acts"] == ["Remove Tengine:t1"]
    assert out["posted"] == [["/api/downloads/engine%3At1/remove", {}]]
    assert out["after"] == ["Waiting to download1"]
    assert "Removed the download of Tengine:t1" in json.dumps(out["toasts"])
