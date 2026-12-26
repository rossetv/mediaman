"""tv.js run under node against a fake TV browser: pairing, playing, the remote's keys, failures."""

from __future__ import annotations

import re
from functools import partial
from hashlib import sha256
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_harness
from tests.unit.web._css import contrast, px, rgb, rules, style

HARNESS = Path(__file__).parent / "js" / "tv_harness.js"
STATIC = Path(__file__).resolve().parents[3] / "src/mediaman/web/static"


_run = partial(run_harness, HARNESS, node_args=("--expose-internals",), timeout=60)


def test_what_the_tv_runs_is_es5() -> None:
    page = (STATIC.parent / "templates/tv.html").read_text()
    hls = re.search(r'data-hls="/static/([^"?]+)', page).group(1)
    assert _run("es5", hls) == dict.fromkeys(["js/core/qr.js", "js/tv.js", hls], "ES5") | {
        "let": "refused"
    }


def test_the_tv_says_once_that_reduce_loud_sounds_is_not_working() -> None:
    out = _run("loudBroken", "failed")
    assert out["whileNull"] == 0
    assert out["first"] == {
        "shown": True,
        "text": "Reduce loud sounds isn’t working on this video. The sound plays as normal.",
    }
    # Each poll says it again; the TV does not.
    assert out["polled"] == 1
    # Levelled again, then not, it is news once more.
    assert out["again"] == 2


def test_the_tv_uses_nothing_its_old_browser_lacks() -> None:
    js = (STATIC / "js/tv.js").read_text() + (STATIC / "js/core/qr.js").read_text()
    for new in (
        r"\bfetch\(",
        r"\bnew Promise\b|\bPromise\.",
        r"\.(closest|remove|append|includes|padStart|matches|startsWith|endsWith|finally)\(",
        r"\b(Object\.(assign|entries|values)|Array\.from|URLSearchParams|AbortController)\b",
        r"\be\.key\b",
    ):
        assert not re.search(new, js), new
    css = re.sub(r"/\*.*?\*/", "", (STATIC / "css/tv.css").read_text(), flags=re.S)
    for new in (
        r"var\(",
        r"(?<![\w-])(gap|inset|aspect-ratio|backdrop-filter|filter)\s*:",
        r"grid|clamp\(|min\(|max\(|color-mix|:has|:is\(|:where|:focus-visible|@layer|\b(vw|vh|dvh|rem)\b",
    ):
        assert not re.search(new, css), new


def test_a_code_is_asked_for_with_no_token_and_the_new_one_is_kept_only_once_paired() -> None:
    out = _run("pairs")
    assert "mediaman.example/pair" in out["shown"] and "482 916" in out["shown"]
    assert out["left"] == "This code works for 4:57."
    assert out["asked"] == ["new"]
    assert out["before"] == {}
    assert (out["polled"], out["after"]) == ("fresh", {"mm-tv": "fresh"})
    assert "Connected to a&#38;b" in out["said"] and "<b>Den" not in out["said"]


def test_the_qr_code_is_named_for_a_screen_reader_as_one_picture() -> None:
    picture = _run("pairs")["picture"]
    assert 'role="img"' in picture and 'aria-label="QR code to pair this TV"' in picture
    assert 'aria-hidden="true"' in picture.split("<svg", 1)[1]


def test_a_code_that_ran_out_is_renewed_and_a_tv_nobody_stands_at_stops() -> None:
    once = _run("codeRanOut")
    assert once["asked"] == 2 and once["left"].startswith("The last code ran out.")
    out = _run("codesStop")
    assert out["asked"] == 12 and "Press OK" in out["said"]
    assert out["after"] == 13 and "111 111" in out["now"]


@pytest.mark.parametrize(
    ("why", "line"),
    [
        ("wrong", "The number typed was wrong. This is a new code. It works for "),
        ("stopped", "Pairing was stopped. This is a new code. It works for "),
        ("ranOut", "The last code ran out. This one works for "),
    ],
)
def test_the_number_a_phone_asks_for_is_shown_and_the_next_code_says_why(
    why: str, line: str
) -> None:
    out = _run("numberShown", why)
    assert "Type this number" in out["shown"] and " 47 " in out["shown"]
    assert "482 916" not in out["shown"]
    assert out["line"].startswith("This number works for 4:5")
    assert "716 048" in out["now"] and out["left"].startswith(line)


def test_new_code_while_a_number_shows_ends_the_old_code_at_once() -> None:
    out = _run("numberShown", "again")
    assert out["dropped"] == ["code1"] and out["polledOld"] == 0
    assert "716 048" in out["now"] and out["left"].startswith("This code works for ")


def test_back_from_a_number_on_a_paired_tv_ends_its_code() -> None:
    out = _run("numberShown", "back")
    assert "Type this number" in out["shown"] and "is ready" in out["now"]
    assert out["dropped"] == ["code1"] and out["polledOld"] == 0


def test_a_tv_that_asked_for_too_many_codes_waits_as_long_as_it_is_told() -> None:
    out = _run("tooManyCodes")
    assert out["asked"] == 1 and "4 minutes" in out["first"] and "seconds" in out["said"]
    assert "482 916" in out["now"]


def test_an_unpaired_tv_stops_the_film_and_keeps_nothing() -> None:
    out = _run("unpairedElsewhere")
    assert "This TV was unpaired" in out["said"]
    assert (out["src"], out["store"]) == (None, {})


def test_a_refused_tv_is_signed_out_only_where_its_code_is_gone_too() -> None:
    out = _run("unpairedWithACodeShown")
    assert "482 916" in out["showing"]
    # the code may have been entered, and its pairing not yet be stored
    assert "482 916" in out["said"] and "Connected to tobias" in out["late"]
    # one it backed out of was ended with it
    assert "This TV was unpaired" in out["gone"] and out["store"] == {}


def test_a_tv_someone_joins_keeps_its_token_and_its_film_and_says_who_can_play() -> None:
    out = _run("joined")
    assert out["src"] and out["kept"] == out["src"]
    assert (out["store"]["mm-tv"], out["more"]) == ("old", 0)
    assert "maren and tobias can play here" in out["idle"] and "482 916" not in out["idle"]
    assert out["polled"] == "old"


def test_the_code_fades_into_who_can_play_here_and_back_again() -> None:
    out = _run("joinFades")
    assert out["code"] is True
    assert out["join"] == {"says": True, "entering": "in", "left": True}
    assert out["back"] == {"entering": "in", "left": True}
    assert out["again"] == {"code": True, "entering": "in", "left": True}


def test_a_paired_tvs_code_is_for_another_person_and_a_pause_is_named_only_when_shared() -> None:
    out = _run("shared")
    assert "Pair another person" in out["code"] and "482 916" in out["code"]
    assert "Watch on this TV" not in out["code"]
    assert "Paused" in out["alone"] and "Paused by" not in out["alone"]
    assert "Paused by maren" in out["both"]
    assert out["pictured"] == ["/static/avatars/avatar-05.svg"]


def test_who_paused_a_shared_tv_is_said_more_quietly_than_that_it_is_paused() -> None:
    alone, both = _run("shared")["chips"]
    assert '<span class="by">' not in alone
    assert re.search(
        r'<span class="by"> by <span class="av av--s"[^>]*>.*</span>maren</span>', both
    )
    assert style(".pz .by", "tv.css")["font-weight"] == "400"


def test_the_tv_names_and_shows_who_started_the_film_not_whose_tv_it_is() -> None:
    out = _run("starter")
    assert "tobias is starting it" in out["says"] and "maren is starting it" not in out["says"]
    assert out["pictures"] == ["/static/avatars/avatar-03.svg"]
    # With nobody named, the TV names nobody rather than whose TV it is.
    assert "Glass Orchard" in out["nameless"] and "starting it" not in out["nameless"]


def test_a_film_several_watch_together_is_theirs_as_one_on_the_tv() -> None:
    out = _run("watchedBy")
    him, her = "/static/avatars/avatar-03.svg", "/static/avatars/avatar-05.svg"
    assert "tobias and maren are starting it" in out["two"]["says"]
    assert out["two"]["pictures"] == [him, her]
    assert "tobias and 3 others are starting it" in out["four"]["says"]
    # No more faces than fit in a row, whoever they are; a name is words, whatever is in it.
    assert "tobias and 5 others are starting it" in out["six"]["says"] and out["six"]["faces"] == 4
    assert "tobias and &#60;b&#62;&#38; are starting it" in out["odd"]
    # One who says so as it loads changes the words, and the page is not drawn again.
    assert "tobias and maren are starting it" in out["joined"]["says"]
    assert (out["joined"]["drawn"], out["joined"]["pictures"]) == (0, [him, her])
    # Over the picture: their faces, then their names; one who watches alone is not named there.
    faces = [re.search(r'data-l="(.)"', face).group(1) for face in out["line"].split("</span>")[:2]]
    assert faces == ["T", "M"] and out["line"].endswith("tobias and maren</div>")
    assert out["alone"] is None
    assert out["later"].endswith("tobias and 2\xa0others</div>")
    # The last of them gone, the line keeps its words while it goes, and is emptied after.
    assert out["going"] == [True, True]
    assert out["gone"] == ["", None]
    assert out["back"] == [" is-new", True]
    # Who paused it is one of them, named alone, and the film stays theirs.
    assert out["paused"]["line"] == out["line"]
    assert out["paused"]["by"].endswith("tobias</span>") and "maren" not in out["paused"]["by"]


def test_faces_of_those_who_watch_together_stand_over_one_another_on_the_tv() -> None:
    assert style(".who .av--s + .av--s", "tv.css")["margin-left"].startswith("-")
    assert style(".ov .wg .av--s + .av--s", "tv.css")["margin-left"].startswith("-")
    line = style(".ov .wg", "tv.css")
    assert (line["white-space"], line["text-overflow"]) == ("nowrap", "ellipsis")


def test_the_line_of_who_watches_goes_in_the_time_the_tv_waits_to_empty_it() -> None:
    going = style(".ov .wg.is-gone", "tv.css")["animation"]
    assert going.startswith("fade .2s ") and going.endswith(" forwards")
    assert "var WHO_GONE_MS = 200;" in (STATIC / "js/tv.js").read_text()


def test_one_who_joins_what_plays_is_said_on_the_tv_once_as_it_happens() -> None:
    picture = "/static/avatars/avatar-05.svg"
    assert _run("watchingToo") == [
        "",
        {
            "faces": ["I"],
            "say": "<b>ines &#60;i&#62;</b> is watching too",
            "card": "tvp-join",
        },
        "",
        "",
        # As many faces as the words can name: the rest are its "others".
        {
            "faces": [f"M {picture}", "I", "O"],
            "say": "<b>maren</b> and 3\xa0others are watching too",
            "card": "tvp-join",
        },
        "",
        "tvx-toast on is-over is-join",
        # One more while it shows: the face that was there stays as it is, and the toast swells.
        {
            "faces": [f"M {picture} (was)", "I"],
            "say": "<b>maren</b> and <b>ines</b> are watching too",
            "card": "tvp-join is-more",
        },
        "tvx-toast on is-over is-join is-more",
        "tvx-toast is-over is-join is-more",
        "",
        "",
        # Plain words said next take the toast whole, and its place at the foot.
        "Plain words",
        "tvx-toast on",
    ]


def test_a_tv_left_open_through_an_update_loads_it_once_nothing_plays_and_once_only() -> None:
    out = _run("renewed")
    assert (out["playing"], out["idle"], out["kept"]) == (0, 1, "bbb")
    assert (out["again"], out["current"]) == (0, 0)


def test_each_person_is_shown_by_their_picture_over_their_letter_which_stays_if_it_fails() -> None:
    out = _run("faces")
    assert out["before"] == [["/api/tv/device/avatar/1/2?v=ab&k=cd", ""]]
    # Each has a letter; tobias, with no picture, has the letter alone.
    assert 'data-l="M"><img' in out["html"] and 'data-l="T"></span>' in out["html"]
    assert out["after"] == "gone"
    # The letters are drawn, not words of the page.
    assert "maren tobias" in out["says"] and " M " not in out["says"]


def test_a_film_gives_way_to_the_person_who_takes_the_tv_over() -> None:
    out = _run("takenOver")
    # what its owner starts shows over the code, which still works
    assert "482 916" in out["shown"] and out["over"]
    assert "Someone else has this TV now" in out["said"]
    assert (out["src"], out["store"]) == (None, {"mm-tv": "fresh"})
    assert "Connected to tobias" in out["then"]


@pytest.mark.parametrize("how", ["refused", "paired"])
def test_a_person_who_started_the_film_and_pairs_the_tv_anew_is_not_told_another_has_it(
    how: str,
) -> None:
    out = _run("reclaimed", how)
    assert "tobias is starting it" in out["started"]
    assert "Connected to tobias" in out["said"] and "Someone else" not in out["said"]


@pytest.mark.parametrize("n", ["7", "9"])
def test_the_people_stand_above_the_heading_alike_on_both_screens_and_seven_at_most(n) -> None:
    out = _run("crowd", n)
    for html in (out["idle"], out["conn"]):
        assert html.index('class="ppl"') < html.index('class="h"')
        assert html.count('class="pp"') == 7
    if n == "9":
        assert 'data-l="+3"' in out["idle"] and "kofi" in out["idle"] and "lena" not in out["idle"]
    else:
        assert 'data-l="+' not in out["idle"] and "lena" in out["idle"]


@pytest.mark.parametrize(
    ("n", "head"),
    [
        ("1", "Connected to maren"),
        ("2", "maren and tobias can play here"),
        ("3", "You can all play here"),
        ("9", "You can all play here"),
    ],
)
def test_a_just_paired_tv_names_two_people_and_past_that_leaves_the_names_to_their_faces(
    n: str, head: str
) -> None:
    conn = _run("crowd", n)["conn"]
    assert f'<div class="h">{head}</div>' in conn


def test_the_people_hang_from_one_line_on_both_screens() -> None:
    css = (STATIC / "css/tv.css").read_text()
    rule = re.search(r"\.idle \.mid, \.hello \.mid \{([^}]*)\}", css)
    assert rule and "padding-top: 150px" in rule[1] and "justify-content: flex-start" in rule[1]


def test_a_film_that_falters_as_it_starts_is_still_starting_not_waiting_for_the_network() -> None:
    out = _run("faltersAtStart")
    assert not [said for said in out["seen"] if "Waiting for the picture" in said]
    assert "is starting it" in out["seen"][-1]
    assert "Waiting for the picture" not in out["now"]


def test_a_film_is_played_from_its_place_and_reported() -> None:
    out = _run("loads")
    assert "maren is starting it" in out["first"]
    assert (out["src"], out["loading"]) == ("/api/cast/t/index.m3u8", "loading")
    report = out["report"]
    assert report["state"] == "playing" and 103 < report["position_s"] < 106
    # the seconds played go on from those the server had
    assert 52 <= report["played_s"] <= 55
    assert (report["volume"], report["can_volume"]) == (1, True)


def test_a_page_opened_again_goes_on_from_where_it_was() -> None:
    out = _run("openedAgain")
    assert 0 <= out["behind"] <= 6
    assert out["other"] == 100
    assert out["store"] == {}


def test_stop_stops_at_once_and_locks_nothing_while_the_server_does_not_answer() -> None:
    out = _run("stopsWhileAway")
    assert out["first"]["paused"] is True and "Starting" not in out["first"]["said"]
    assert out["still"] is True
    assert "Press Stop again" in out["then"] and "Starting" not in out["then"]
    assert out["asks"] == ["stop", "stop"]
    assert out["plays"] is True and "Press Stop again" not in out["last"]


def test_no_page_has_a_style_in_its_markup_which_old_browsers_refuse() -> None:
    out = _run("noInlineStyle")
    over, left = out["over"]
    assert "style=" not in over
    # the marks of the intro's two ends and the chapter
    assert left == ["2.08%", "5.00%", "25.00%"]
    for html, picture in out["out"]:
        assert "style=" not in html
        assert picture == 'url("/api/tv/device/art/a%22b")'
    assert out["other"] == 'url("/api/tv/device/art/other")'


def test_the_art_of_what_plays_is_asked_for_at_the_screens_width() -> None:
    out = _run("artAtTheScreensWidth")
    assert out["plain"] == 'url("/api/tv/device/art/b?w=1280")'
    assert out["queried"] == 'url("/api/tv/device/art/c?k=1&w=1280")'


def test_a_browser_that_lands_off_its_place_is_put_right_twice_and_then_left() -> None:
    # once as it loads, again once its length is known, and twice as it plays
    assert _run("landsOff") == {"sets": 4, "state": "playing", "at": True}


@pytest.mark.parametrize("how", ["plays", "paused", "slow"])
def test_no_place_is_reported_before_the_start_was_reached(how: str) -> None:
    out = _run("inertUntilItPlays", how)
    assert out["at"] and min(out["at"]) >= 1200
    assert 1200 <= out["time"] < 1210
    assert not out["kept"] or int(out["kept"].split()[1]) >= 1200


@pytest.mark.parametrize("off", ["10", "-10", "0.5"])
def test_a_film_that_says_it_plays_only_while_it_seeks_is_shown(off: str) -> None:
    out = _run("playsWhileItSeeks", off)
    assert out["report"]["state"] == "playing" and "is starting it" not in out["said"]
    assert out["sets"] <= 3 and min(out["reported"]) > 1180


def test_a_film_that_ended_with_mediaman_says_its_place_is_kept_for_a_while() -> None:
    out = _run("restarts", "waits")
    assert "mediaman restarted" in out["said"] and "Orchard is kept" in out["said"]
    assert (out["src"], out["raw"]) == (None, False)
    assert "mediaman restarted" in out["still"] and "is ready" in out["then"]


@pytest.mark.parametrize("how", ["key", "press"])
def test_any_key_goes_on_from_the_page_that_says_mediaman_restarted(how: str) -> None:
    out = _run("restarts", how)
    assert "mediaman restarted" in out["said"] and "is ready" in out["pressed"]
    # and unpairs nothing, whatever button came next
    assert "is ready" in out["then"]


def test_after_a_restart_the_tv_picks_the_film_up_where_it_got_to_by_itself() -> None:
    out = _run("resumes", "restart")
    (wish,) = out["asks"]
    assert (wish["what"], wish["ticket"], wish["play_id"], wish["paused"]) == (
        "resume",
        "ticket-p1",
        "p1",
        False,
    )
    assert abs(wish["position_s"] - out["at"]) < 2
    assert "mediaman restarted" in out["said"] and "Picking up Glass Orchard" in out["said"]
    assert "is ready" not in out["then"] and out["src"] and out["playing"]
    assert abs(out["put"] - out["at"]) < 2


def test_a_pick_up_says_what_the_tv_decodes_as_a_new_run_of_mediaman_may_not_know_it() -> None:
    (wish,) = _run("resumes", "restart")["asks"]
    assert isinstance(wish.get("decodes"), dict) and wish["decodes"]


def test_a_film_paused_as_mediaman_restarted_comes_back_paused() -> None:
    out = _run("resumes", "paused")
    assert out["asks"][0]["paused"] is True and not out["playing"]


def test_a_film_dropped_while_the_tv_was_off_the_network_goes_on_too() -> None:
    out = _run("resumes", "network")
    assert [a["what"] for a in out["asks"]] == ["resume"]
    assert "Picking up" in out["said"] and "restarted" not in out["said"]


def test_an_update_while_a_film_plays_picks_it_up_and_loads_the_page_only_once_nothing_plays() -> (
    None
):
    out = _run("resumesUpdated")
    assert (out["asks"], out["during"], out["playing"], out["idle"]) == (1, 0, 0, 1)


@pytest.mark.parametrize("how", ["flaky", "flakyNetwork"])
def test_a_pick_up_mediaman_did_not_answer_is_asked_again_until_it_does(how: str) -> None:
    out = _run("resumes", how)
    assert [(a["what"], a["ticket"]) for a in out["asks"]] == [("resume", "ticket-p1")] * 3
    assert "is ready" not in out["said"] and "is ready" not in out["then"]
    assert out["src"] and out["playing"]


def test_a_page_opened_again_whose_ticket_ran_out_is_simply_ready() -> None:
    out = _run("resumesReopened", "expired")
    assert len(out["asks"]) == 1 and out["kept"] is None
    assert "is ready" in out["said"] and "restarted" not in out["said"]


def test_a_tv_that_wakes_from_standby_does_not_take_back_a_film_that_went_elsewhere() -> None:
    out = _run("standby")
    assert out["before"] and out["kept"] is None
    assert out["asks"] == 0 and "is ready" in out["said"]


def test_a_page_put_away_keeps_no_ticket_though_mediaman_goes_on_answering() -> None:
    out = _run("standby", "answering")
    assert out["before"] and out["kept"] is None


def test_the_ticket_kept_on_the_tv_is_as_fresh_as_its_place() -> None:
    out = _run("ticketKeptFresh")
    # Answers come every second; the kept ticket is at most a few answers old.
    assert out["given"] > 15 and int(out["kept"].split("-")[1]) >= out["given"] - 3


def test_a_film_stopped_while_the_tv_answered_does_not_start_again() -> None:
    out = _run("resumes", "stopped")
    assert out["asks"] == [] and "is ready" in out["said"]


def test_a_refused_pick_up_says_the_place_is_kept_and_asks_once() -> None:
    out = _run("resumes", "refused")
    assert len(out["asks"]) == 1 and "is kept" in out["said"] and not out["src"]


def test_a_page_opened_again_while_mediaman_was_away_picks_up_from_its_own_place() -> None:
    out = _run("resumesReopened")
    (wish,) = out["asks"]
    assert (wish["ticket"], wish["position_s"], wish["paused"]) == ("ticket-p1", 1500, True)
    assert "Picking up Glass Orchard" in out["said"]


def test_no_place_is_promised_in_a_film_that_was_over() -> None:
    out = _run("restarts", "over")
    assert "mediaman restarted" in out["said"] and "place" not in out["said"]


def test_only_a_film_that_ended_with_a_restart_says_so() -> None:
    assert "is ready" in _run("restarts", "same")["said"]
    assert "restarted" not in _run("restarts", "goes on")["said"]
    assert "is ready" in _run("restartsIdle")


def test_a_page_gives_way_to_the_next_and_a_page_that_stays_does_not_move() -> None:
    out = _run("pages")
    assert out["toPlay"] == ["in", False]
    assert out["cleared"] == ""
    # the controls of a film that is paused are the same place
    assert out["paused"] == ["", ""]
    assert out["idle"] == ["in", "in", True, False]
    assert out["renamed"] == [True, "", ""]


def test_the_bar_of_a_film_that_leaves_stays_where_it_was() -> None:
    out = _run("barLeaves")
    played = [float(m[7:-1]) for m in out["moved"] if m.startswith("scaleX(")]
    assert any(0.03 < f < 0.05 for f in played), out["moved"]
    assert out["left"] == ["25.00%", "50.00%"]
    assert out["ids"] == 0


def test_the_one_focus_follows_a_pointer_a_key_and_tab() -> None:
    out = _run("pointer")
    assert out["first"] == ["b f", "b", "b0"]
    assert out["over"] == ["b", "b f", "b1"]
    assert out["still"] == ["b f", "b", "b0"]
    assert "Unpair this TV?" in out["asks"]
    assert out["keyed"] == "b1"
    assert out["tabbed"] == ["b f", "b", "b0"]
    assert "is ready" in out["kept"]


def test_the_motion_is_off_under_reduced_motion_and_colours_forced_keep_the_focus() -> None:
    css = (STATIC / "css/tv.css").read_text()
    reduced = css[css.index("prefers-reduced-motion") :]
    for mover in (".in > div", "#o > div"):
        assert re.search(re.escape(mover) + r"[^}]*\{[^}]*animation:", css), mover
        assert mover in reduced
    forced = css[css.index("forced-colors: active") :]
    assert re.search(
        r"\.b\.f, \.bar \.p \{ forced-color-adjust: none; background: Highlight", forced
    )


@pytest.mark.parametrize("selector", [".up", ".up .b.f", ".stl .b.f", ".ov .b.f", ".end .b.f"])
def test_no_rule_for_a_card_or_a_focused_button_undoes_another(selector: str) -> None:
    """A second rule setting the same thing, later in the sheet, quietly undoes the first."""
    seen: list[str] = []
    for where, sels, decls in rules("tv.css"):
        if not where and selector in sels:
            seen += decls
    assert len(seen) == len(set(seen)), sorted(p for p in set(seen) if seen.count(p) > 1)


def test_the_wait_s_pill_is_solid_enough_to_read_over_any_picture() -> None:
    *_, alpha = rgb(style(".nw", "tv.css")["background"])
    assert alpha >= 0.9


def test_what_plays_is_read_over_a_white_frame_under_the_top_shade() -> None:
    """The episode line of a title long enough for two lines sits lowest in the shade: it holds
    4.5:1 there over the brightest picture a film can show."""
    shade = style(".sc-t", "tv.css")
    gradient = re.search(r"linear-gradient\((.*)\)$", shade["background"])[1]
    tall = px(shade["height"])
    stops = re.findall(r"rgba\([^)]*\)(?: ([\d.]+)(px|%))?", gradient)
    alphas = [rgb(c)[3] for c in re.findall(r"rgba\([^)]*\)", gradient)]
    at = [
        float(n) * (tall / 100 if unit == "%" else 1) if n else (0.0 if i == 0 else tall)
        for i, (n, unit) in enumerate(stops)
    ]
    line = style(".ov .t2", "tv.css")
    bottom = (
        px(style(".top", "tv.css")["top"])
        + px(style(".ov .t1", "tv.css")["max-height"])
        + px(line["margin-top"])
        + px(line["line-height"])
    )
    i = next(i for i in range(1, len(at)) if at[i] >= bottom)
    alpha = alphas[i - 1] + (alphas[i] - alphas[i - 1]) * (bottom - at[i - 1]) / (at[i] - at[i - 1])
    assert alpha >= 0.58
    under = 255 * (1 - alpha)
    *words, opacity = rgb(line["color"])
    over = tuple(w * opacity + under * (1 - opacity) for w in words)
    assert contrast(over, (under,) * 3) >= 4.5


def test_the_controls_neither_lift_swell_nor_turn_under_reduced_motion() -> None:
    """A focus that grows, a rail that swells and a picture that turns move whether or not a
    transition carries them: under reduced motion each holds its shape. Only the seek bubble's
    centring over the knob, which is where it is and not a move, stays."""
    last: dict[str, tuple[bool, str]] = {}
    for where, selectors, decls in rules("tv.css"):
        reduced = "(prefers-reduced-motion: reduce)" in where
        if (where and not reduced) or "transform" not in decls:
            continue
        for selector in selectors:
            if ".ov" in selector:
                last[selector] = (reduced, decls["transform"])
    moving = {sel for sel, (_, held) in last.items() if held not in ("none", "translate(-50%, 0)")}
    assert ".ov .b.f" in last and not moving, sorted(moving)


def test_each_status_of_a_film_fades_into_the_next_and_none_cuts() -> None:
    for name, there, entering, left in _run("everyChangeFades"):
        assert there, name
        assert (entering, left) == ("in", True), name


def test_controls_that_were_away_come_back_in_as_a_film_is_paused() -> None:
    out = _run("pausedWhileHidden")
    assert out["before"] == "ov hide" and out["paused"]
    # Drawn hidden first, so that showing them is a fade and not a cut.
    assert out["classes"][0] == "ov hide" and out["classes"][-1] == "ov paused"
    # Played on, the line that said it was paused stays a moment to fade.
    assert out["line"] == "pz gone" and not out["said"]


def _seconds(value: str) -> float:
    times = re.findall(r"(?<![\w.])(\d*\.?\d+)(ms|s)\b", value)
    return sum(float(n) / (1000 if unit == "ms" else 1) for n, unit in times[:2])


def test_the_page_before_stays_until_its_fade_is_over() -> None:
    """tv.js empties the page before after LEAVE_MS: a fade longer than that would be cut off."""
    leave = int(re.search(r"var LEAVE_MS = (\d+);", (STATIC / "js/tv.js").read_text())[1])
    longest = max(
        _seconds(decls["animation"])
        for where, selectors, decls in rules("tv.css")
        if "animation" in decls
        and not where
        and any(s.startswith("#o") for s in selectors)
        and decls["animation"] != "none"
    )
    assert longest > 0 and leave >= longest * 1000


def test_the_page_before_is_there_for_its_whole_fade_and_then_gone() -> None:
    longest = max(
        _seconds(decls["animation"])
        for where, selectors, decls in rules("tv.css")
        if "animation" in decls and not where and any(s.startswith("#o") for s in selectors)
    )
    held = _run("leaves", str(round(longest * 1000)))
    assert held == {"swapped": True, "there": True}
    assert _run("leaves", "1000") == {"swapped": True, "there": False}


def test_a_picture_fades_in_with_its_shade_as_one_so_it_never_flashes() -> None:
    out = _run("artPages")
    for page in (out["starting"], out["ended"]):
        assert '<div class="pic" id="pic"><div class="shade"></div></div>' in page
        assert page.count('class="shade"') == 1


def test_the_new_page_s_first_words_rise_before_the_old_ones_are_a_quarter_gone() -> None:
    """Else the ground has covered the old words and the screen is empty a moment."""

    def timing(selector: str) -> list[float]:
        (decls,) = [
            d for w, s, d in rules("tv.css") if not w and selector in s and "animation" in d
        ]
        return [float(n) for n, _ in re.findall(r"(?<![\w.])(\d*\.?\d+)(s)\b", decls["animation"])]

    old_words = timing("#o .mid")[0]
    first_delay = timing(".in .mid > *")[1]
    assert first_delay <= old_words / 4


def test_what_moves_on_the_tv_moves_by_opacity_and_transform_alone() -> None:
    """A TV's browser hands these to its GPU; anything else repaints each frame."""
    css = re.sub(r"/\*.*?\*/", "", (STATIC / "css/tv.css").read_text(), flags=re.S)
    frames = re.findall(r"@(?:-webkit-)?keyframes\s+([\w-]+)\s*\{((?:[^{}]*\{[^}]*\})*)\s*\}", css)
    assert len(frames) > 10
    for name, body in frames:
        # The icon drawing itself along its stroke, a small picture of its own.
        if name in ("a1", "a2"):
            continue
        assert set(re.findall(r"([\w-]+)\s*:", body)) <= {
            "opacity",
            "transform",
            "-webkit-transform",
        }, name


def test_a_code_shown_before_counts_for_as_long_as_it_is_good() -> None:
    out = _run("usedCodeSeenLate", "used")
    assert min(out["count"]) > 20
    assert "Connected to maren" in out["said"] and out["store"] == "fresh"
    gone = _run("usedCodeSeenLate", "gone")
    assert "222 222" in gone["said"] and gone["quiet"] is True


def test_a_seek_of_a_second_is_carried_out() -> None:
    moved, acked = _run("shortSeek")
    assert -3 < moved < -0.5 and acked == 8


def test_a_clock_put_back_stops_nothing() -> None:
    out = _run("clockBack")
    assert out["told"] >= 2
    assert out["state"] == "buffering"
    assert out["asks"] == ["auto"]


def test_a_command_the_browser_refuses_is_not_repeated_and_stops_nothing() -> None:
    assert _run("badCommand") == {"more": True, "times": 1, "paused": True, "ack": 9}
    assert _run("brokenPlay") is True


def test_a_code_that_was_entered_counts_though_a_new_one_was_asked_for() -> None:
    out = _run("usedCodeAndNewCode")
    assert out["asked"] == 2
    assert "Connected to tobias" in out["said"] and out["store"] == {"mm-tv": "fresh"}


def test_the_page_waits_under_the_icon_and_a_film_that_starts_under_the_ring() -> None:
    out = _run("bootWaits")
    assert out["boot"].count('class="brand"') == 1
    assert out["boot"].count('<div class="spin spin--mark"><svg class="mark"') == 1
    assert out["later"].count('<div class="spin"><i></i></div>') == 1 and "mark" not in out["later"]


def test_a_page_that_waits_takes_no_press_for_the_page_before() -> None:
    out = _run("unpairedUnderFilm")
    assert out["said"] == "mediaman" and out["asked"] == 1


def test_a_film_ending_over_the_code_for_another_person_ends_that_code() -> None:
    out = _run("codeUnderFilm")
    assert out["during"] == 0 and out["dropped"] == ["fresh"]
    # No code is left to wait on once this TV is unpaired: it says so, and OK asks for a new one.
    assert "This TV was unpaired" in out["said"] and out["asked"] == 2


@pytest.mark.parametrize("events", ["metadata", "nothing"])
def test_a_film_loaded_paused_waits_for_a_key_however_little_was_loaded(events: str) -> None:
    out = _run("pausedWithNothingLoaded", events)
    assert (out["state"], out["late"], out["loads"]) == ("paused", "paused", 0)
    assert out["at"] == 100 and out["plays"] is True


def test_each_command_is_carried_out_once_and_acked() -> None:
    out = _run("commands")
    assert out["once"] == out["again"] == ["play", "pause"]
    assert out["was"] == {"time": 900, "volume": 0.3, "muted": True}
    assert (out["time"], out["ack"], out["state"]) == (950, 11, "paused")


def test_a_film_changed_while_paused_stays_paused_and_one_asked_for_anew_plays() -> None:
    out = _run("pausedStaysPaused")
    assert out["kept"]["src"] == "/api/cast/u/index.m3u8"
    assert "play" not in out["kept"]["calls"] and out["kept"]["state"] == "paused"
    assert out["anew"][-1] == "play"


def test_a_browser_that_wants_a_key_first_says_so_and_plays_at_it() -> None:
    out = _run("needsKey")
    assert "Press OK to play" in out["said"]
    assert (out["state"], out["now"]) == ("paused", "playing")


def test_a_key_first_brings_the_controls_back_and_then_works_them() -> None:
    out = _run("keys")
    assert (out["wakes"], out["pauses"], out["back"]) == ([], ["pause"], 10)
    ask = out["ask"]
    assert (ask["play_id"], ask["what"]) == ("p1", "stop")
    # The stop says where the film was, which the last poll may be seconds behind.
    assert (ask["report"]["state"], ask["report"]["position_s"]) == ("paused", out["stoppedAt"])
    assert out["active"] is True


def test_a_stop_refused_by_an_older_mediaman_is_asked_again_without_where_it_stopped() -> None:
    out = _run("stopRolledBack")
    assert out["asks"] == [["play_id", "report", "what"], ["play_id", "what"]]
    assert "isn’t answering" not in out["says"]


def test_the_next_episode_is_asked_for_when_the_countdown_has_run_out() -> None:
    out = _run("upnext")
    assert out["reported"] == ["ended", 2880]
    assert "E5" in out["said"] and out["said"].endswith("|7")
    assert out["asks"] == [{"play_id": "p1", "what": "auto"}]


def test_the_countdown_to_the_next_episode_has_cancel_first_and_focused() -> None:
    out = _run("upnextKeys", "wait")
    assert out["focused"] == "b0" and out["line"].endswith("Cancel Play now")
    assert out["asks"] == ["auto"]


@pytest.mark.parametrize(
    ("how", "asked"), [("ok", "cancel"), ("back", "cancel"), ("right", "next")]
)
def test_ok_and_back_cancel_the_countdown_and_play_now_is_a_move_away(how: str, asked: str) -> None:
    assert _run("upnextKeys", how)["asks"] == [asked]


def test_the_countdown_says_its_seconds_once_and_ticks_only_its_number() -> None:
    out = _run("upnextKeys", "wait")
    # Seen, then heard: nothing more is asked of anyone, who need only wait.
    assert "Next episode in 9 s Next episode in 9 seconds. S1" in out["line"]
    assert "Press" not in out["line"]
    assert (out["written"], out["count"], out["drain"]) == (0, "7", "9s")


def test_play_now_does_not_fill_under_reduced_motion() -> None:
    css = (STATIC / "css/tv.css").read_text()
    reduced = css[css.index("prefers-reduced-motion") :]
    assert re.search(r"\.b \.cd i[^{]*\{[^}]*animation: none", reduced)


def test_with_no_countdown_only_a_key_starts_the_next_episode_and_only_once() -> None:
    out = _run("noCountdown")
    assert "Next episode" in out["said"] and "cancel" not in out["said"]
    assert out["asks"] == [{"play_id": "p1", "what": "next"}]


@pytest.mark.parametrize("how", ["play", "ok", "playPause"])
def test_pause_holds_the_countdown_until_play_or_ok(how: str) -> None:
    out = _run("pausedCount", how)
    assert "Next episode" in out["held"]["says"] and " s " not in out["held"]["says"]
    assert out["held"]["focused"] == "b1"
    assert out["asks"] == ["hold", "next"]


@pytest.mark.parametrize("state", ["upnext", "still", "ended"])
def test_stop_leaves_the_cards_at_an_episodes_end(state: str) -> None:
    assert _run("stopOn", state) == ["stop"]


def test_a_film_paused_while_it_loads_starts_paused() -> None:
    out = _run("pausedLoading")
    assert out["paused"] and "Paused" in out["says"] and out["report"] == "paused"
    assert not _run("pausedLoading", "play")["paused"]


def test_pause_pressed_before_the_next_episode_comes_has_it_start_paused() -> None:
    out = _run("pausedBeforeItComes")
    assert out["paused"] and "Paused" in out["says"]


def test_a_missing_episode_is_said_and_the_later_one_waits_for_a_press() -> None:
    out = _run("gap", "upnext")
    assert "Episode 4 isn’t here." in out["says"] and "Play now" in out["says"]
    assert "Next episode in" not in out["says"]
    assert (out["focused"], out["asks"]) == ("b1", 0)


def test_with_nothing_here_later_the_missing_episode_is_said_at_the_end() -> None:
    says = _run("gap", "ended")["says"]
    assert "Episode 4 isn’t here." in says and "That’s the end" not in says.replace("&rsquo;", "’")


def test_the_credits_do_not_count_down_across_a_missing_episode() -> None:
    out = _run("gapCredits")
    assert "Episode 4 isn’t here." in out["says"] and "Play now" in out["says"]
    assert (out["jumped"], out["asks"], out["paused"]) == ([], 0, False)


def test_still_watching_is_answered_on_the_tv() -> None:
    out = _run("still")
    assert "It stops in 9 minutes" in out["said"] and out["ask"] == "next"


def test_still_watching_leaves_room_under_its_heading() -> None:
    (margin,) = [d["margin"] for w, s, d in rules("tv.css") if not w and ".stl .h" in s]
    assert int(margin.split()[2].removesuffix("px")) >= 28


def test_a_stream_that_ended_is_asked_for_again_twice_and_then_by_a_key() -> None:
    out = _run("goneTwice")
    assert out["byItself"] == 2 and "Try again" in out["said"]
    assert out["ask"] == {"play_id": "p5", "what": "again", "paused": False}


def test_a_paused_film_whose_stream_ended_stays_paused_until_a_key() -> None:
    out = _run("goneWhilePaused")
    assert out["byItself"] == {"play_id": "p1", "what": "again", "paused": True}
    assert "play" not in out["held"]
    assert out["pressed"][-1] == "play"


def test_a_picture_that_fails_is_tried_again_before_it_is_called_an_error() -> None:
    out = _run("tries")
    assert 100 <= out["at"] <= 102
    assert (out["early"], out["late"]) == ("playing", "error")
    assert "Try again" in out["said"] and out["ask"] == "again"
    assert "three screens" in out["then"]


def test_a_browser_that_stops_short_of_the_end_has_ended() -> None:
    assert _run("stopsShort") == "ended"


def test_a_film_that_waits_says_so_and_goes_on() -> None:
    out = _run("stalls")
    assert (out["state"], out["after"]) == ("buffering", "playing")
    assert "Waiting for the picture" in out["said"]


def test_a_film_that_stops_for_a_moment_shows_nothing_new_over_it() -> None:
    early = _run("waits", "3000")["early"]
    assert early["pill"] != "nw on" and early["dim"] is None
    assert "Waiting" not in early["screen"]


def test_a_short_wait_is_a_pill_over_the_films_own_picture_and_goes_quietly_when_it_ends() -> None:
    out = _run("waits", "3000")
    assert (out["pill"]["pill"], out["pill"]["says"]) == ("nw on", "Waiting for the picture")
    # The picture stays, held as it was, and nothing darkens it.
    assert out["pill"]["dim"] == "wl" and out["pill"]["frame"] == "on"
    assert out["back"]["pill"] == "nw" and "Back online" not in out["back"]["says"]
    # The film plays on as it was: its controls stay away, and the held picture gives way to it.
    assert out["back"]["ov"] == "ov hide" and out["back"]["frame"] == ""
    assert out["after"]["pill"] == "nw" and "Back online" not in out["after"]["says"]


def test_no_back_online_word_shows_once_the_network_is_back() -> None:
    out = _run("waits", "3000")
    for moment in ("back", "after"):
        assert "online" not in out[moment]["says"].lower()
        assert not out[moment]["pill"].startswith("nw on")


def test_only_a_long_wait_darkens_the_film_and_it_clears_as_the_film_comes_back() -> None:
    out = _run("waits", "66000")
    assert out["pill"]["dim"] == "wl"
    # Half a minute in, it is still the pill alone over the film.
    assert (out["mid"]["dim"], out["mid"]["pill"]) == ("wl", "nw on")
    assert out["long"]["dim"] == "wl on" and out["long"]["pill"] == "nw"
    assert out["back"]["dim"] is None and 'id="wl"' in out["back"]["left"]
    assert out["back"]["pill"] == "nw" and out["after"]["pill"] == "nw"


@pytest.mark.parametrize("how", ["network", "restart"])
def test_a_film_picked_up_again_waits_over_its_own_last_picture(how: str) -> None:
    out = _run("resumes", how)
    assert out["held"] == "on" and "Picking up" in out["said"]
    assert "Back online" not in out["said"]
    assert out["freed"] == "" and out["pill"] == "nw" and "Picking up" not in out["now"]


def test_the_wait_over_a_film_moves_only_what_a_weak_tv_draws_smoothly_and_stills_for_reduced_motion() -> (
    None
):
    all_rules = rules("tv.css")
    reduced: dict[str, dict[str, str]] = {}
    for w, sels, d in all_rules:
        if w and "reduce" in w[0]:
            for s in sels:
                reduced.setdefault(s, {}).update(d)
    movers = [
        (s, d)
        for w, sels, d in all_rules
        if not w
        for s in sels
        if re.match(r"\.(nw|ec|wl)\b", s) and ("transition" in d or "animation" in d)
    ]
    assert movers
    for selector, decls in movers:
        assert "filter" not in " ".join(decls), selector
        for kind in ("transition", "animation"):
            if kind not in decls:
                continue
            if kind == "transition":
                moved = re.findall(r"(?:^|,\s*)([a-z-]+)", decls[kind])
                assert set(moved) <= {"opacity", "transform", "visibility"}, selector
            assert reduced.get(selector, {}).get(kind) == "none", (selector, kind)


@pytest.mark.parametrize(
    ("how", "lost"),
    # mediaman's own crash, even in bare words, is an answer: it is reached.
    [("proxy", "Can’t reach mediaman"), ("down", "Can’t reach mediaman"), ("crash", None)],
)
def test_a_wait_says_mediaman_is_out_of_reach_only_once_it_lasts(how: str, lost) -> None:
    waits = "Waiting for the picture"
    by_itself = " Trying again by itself."
    assert _run("waitLine", how) == [waits + by_itself, (lost or waits) + by_itself]


@pytest.mark.parametrize("how", ["ok", "click", "back"])
def test_a_long_wait_offers_a_way_out_to_the_ready_screen_that_keeps_the_place(how: str) -> None:
    out = _run("waitStop", how, "held")
    # Half a minute in there is no way out yet, and Back does nothing.
    assert "<button" not in out["early"]["html"] and "Can’t reach" not in out["early"]["back"]
    assert ">Stop</button>" in out["long"]["html"] and out["long"]["held"] == "b0"
    assert not out["long"]["hidden"]
    assert out["stopped"]["src"] is None and "is ready" in out["stopped"]["says"]
    assert out["stopped"]["place"] == "p1 120"
    # Once mediaman answers, it hears where the film got to, then that it stopped; nothing reloads.
    assert out["reports"][0]["state"] == "paused" and round(out["reports"][0]["position_s"]) == 120
    assert out["asks"] == [{"play_id": "p1", "what": "stop"}]
    assert "is ready" in out["after"] and out["src"] is None


def test_a_film_stopped_through_a_long_wait_is_not_picked_up_after_a_restart() -> None:
    out = _run("waitStop", "ok", "restart")
    assert out["asks"] == [] and "is ready" in out["after"]


def test_a_server_that_does_not_answer_shows_only_where_nothing_plays() -> None:
    out = _run("lost")
    assert "Can’t reach" not in out["whilePlaying"]
    assert "Can’t reach" not in out["stuck"] and "Waiting for the picture" in out["stuck"]
    # A restart leaves the screen as it was; the TV asks nothing beside its poll meanwhile.
    assert "is ready" in out["short"] and "Can’t reach" not in out["short"] and out["asked"] == 0
    # Whose network is at fault is not known, so nothing says it until two minutes have passed.
    assert "Can’t reach mediaman" in out["idle"] and "Trying again by itself." in out["idle"]
    assert "online" not in out["idle"] and "network" not in out["idle"]
    assert "If this lasts, check that this TV is online." in out["long"]
    assert "This TV is offline." in out["offline"]
    assert "Can’t reach mediaman" in out["again"] and "online" not in out["again"]
    assert out["kept"] == {"mm-tv": "old"} and "is ready" in out["back"]


def test_a_new_run_of_mediaman_is_told_what_the_tv_decodes_at_once() -> None:
    assert _run("newRun") == [False, True]


def test_a_server_rolled_back_to_a_poll_that_refuses_what_is_new_is_polled_without_it() -> None:
    out = _run("rolledBack")
    assert out["refused"] == 2 and out["answered"] >= 3
    assert out["playing"] and "answering" not in out["says"]


def test_one_refused_poll_does_not_stop_the_tv_sending_what_it_holds() -> None:
    out = _run("refusedOnce")
    assert out["polls"] >= 3 and out["held"]


def test_the_tv_unpairs_itself_only_after_a_yes() -> None:
    out = _run("unpairs")
    assert "Unpair this TV?" in out["asks"] and "maren won&rsquo;t" in out["asks"]
    assert out["before"] == 0
    assert (out["sent"], out["store"], out["quiet"]) == (["old"], {}, True)


def test_names_and_titles_are_never_markup() -> None:
    pages = _run("escapes")
    assert sum("&#60;img" in html for html in pages) == 5
    assert not any("<img" in html or 'url(&quot;/x"' in html for html in pages)


@pytest.mark.parametrize("page", ["pause", "idle", "code", "out", "ended", "err"])
def test_a_page_left_alone_dims_in_its_time_and_then_moves_its_words(page: str) -> None:
    out = _run("rests", page)
    assert out["before"] == ""
    assert all("dim" in look.split() for look in out["looks"])
    assert len(set(out["looks"])) == 4 and out["looks"][4] == out["looks"][0]


@pytest.mark.parametrize("page", ["play", "starting", "upnext", "still"])
def test_a_film_that_plays_waits_or_asks_is_never_dimmed(page: str) -> None:
    out = _run("neverRests", page)
    assert out["looks"] == []
    said = {"play": "Pause", "starting": "is starting it", "upnext": "Play now", "still": "Are you"}
    assert said[page] in out["says"]


@pytest.mark.parametrize(
    "by", ["key", "pointer", "click", "wheel", "command", "plays", "film", "closed"]
)
def test_a_dimmed_page_wakes_at_once_and_waits_its_whole_time_anew(by: str) -> None:
    out = _run("wakes", by)
    assert out["dimmed"] and out["woken"] == ""
    assert out.get("later", "") == ""


def test_a_pointer_that_lies_still_wakes_nothing() -> None:
    dimmed, still = _run("pointerLiesStill")
    assert dimmed and still == dimmed


def test_another_film_wakes_a_page_that_looks_the_same() -> None:
    dimmed, woken = _run("failsAgain")
    assert dimmed and woken == ""


@pytest.mark.parametrize("page", ["idle", "code", "ended", "err"])
def test_a_press_that_wakes_a_page_starts_nothing(page: str) -> None:
    out = _run("wakesWith", page)
    assert out["first"][0] is False
    assert out["then"] is True and out["awake"] == ""


@pytest.mark.parametrize("how", ["pause", "pausedClick"])
def test_a_press_that_wakes_a_paused_film_plays_it(how: str) -> None:
    assert _run("wakesWith", how)["first"] == [False, ["play"]]


PRESSES = ["space", "heldSpace", "tap", "heldTap"]


@pytest.mark.parametrize(
    ("page", "how"),
    [(p, h) for p in ("idle", "unpair", "ended") for h in PRESSES]
    + [(p, "key") for p in ("out", "press", "old", "conn")],
)
def test_a_press_of_any_kind_that_wakes_a_page_does_only_that(page: str, how: str) -> None:
    out = _run("pressesTwice", page, how)
    assert out["dimmed"] and out["woken"] == ""
    assert out["first"] is False and out["then"] is True


@pytest.mark.parametrize("how", ["key", "space", "tap"])
def test_a_paused_film_plays_by_the_press_that_wakes_it(how: str) -> None:
    out = _run("pressesTwice", "pause", how)
    assert out["dimmed"] and out["woken"] == ""
    assert out["calls"] == ["play"]


def test_a_click_on_the_bare_picture_does_what_the_play_button_does_and_only_there() -> None:
    by_button = _run("taps", "button")
    assert by_button["calls"] == ["pause"]
    for where in ("page", "hidden"):
        out = _run("taps", where)
        assert (out["calls"], out["sent"]) == (by_button["calls"], by_button["sent"]), where
    assert _run("taps", "hidden")["hiddenBefore"] is True
    for where in ("note", "starting", "buffering"):
        assert _run("taps", where)["calls"] == [], where


def test_a_click_on_the_bare_picture_of_a_paused_film_plays_it() -> None:
    assert _run("taps", "paused")["calls"] == ["play"]


def test_a_click_a_while_after_a_pointer_woke_the_page_counts() -> None:
    assert _run("pointsThenClicks") == 1


def test_words_that_move_stay_in_the_safe_area_and_a_dimmed_code_can_be_read() -> None:
    css = (STATIC / "css/tv.css").read_text()
    # The 1920 px stage keeps 96 px clear at each side.
    for place, rest in ((".mid", 160), (".code", 120), (".top > div", 110), (".bot > div", 110)):
        for d in ("d1", "d2", "d3"):
            rule = re.escape(f".{d} {place}") + r"[^{]*\{[^}]* transform: translate\((-?\d+)px"
            assert abs(int(re.findall(rule, css)[-1])) <= rest - 96, (d, place)
    veil = re.search(r"\.dim:after \{[^}]*opacity: (\.\d+)", css)
    assert veil
    light = ((1 - float(veil[1]) + 0.055) / 1.055) ** 2.4
    assert (light + 0.05) / 0.05 >= 3.5


def test_a_dimmed_page_is_darkened_whole_and_each_of_its_places_is_another() -> None:
    css = (STATIC / "css/tv.css").read_text()
    veil = re.search(r"\.dim:after \{[^}]*opacity: (\.\d+)", css)
    assert veil and 0.5 <= float(veil[1]) <= 0.8
    # Unseen, and not there, over a film that plays.
    assert re.search(r"body:after \{[^}]*visibility: hidden[^}]*opacity: 0", css)
    words = (".mid", ".code", ".top > div", ".bot > div")
    moves = {
        re.search(re.escape(", ".join(f".{d} {w}" for w in words)) + r" \{ ([^}]*)\}", css)[1]
        for d in ("d1", "d2", "d3")
    }
    assert len(moves) == 3
    assert ".dim .mid" in css[css.index("prefers-reduced-motion") :]


def test_a_browser_that_cannot_play_is_told_before_it_pairs() -> None:
    out = _run("cannotPlay")
    assert "can&rsquo;t play films" in out["said"] and out["sent"] == 0
    assert "482 916" in out["then"]


@pytest.mark.parametrize(
    ("text", "side", "digest"),
    [
        # Each was read back by a QR reader when it was written down.
        ("http://tv/p#1", 21, "6a46770a2096e3b2"),
        ("https://mediaman.example/pair#482916", 29, "870baf6fe8c57898"),
        ("https://mediaman.example/" + "a" * 90 + "/pair#482916", 49, "10c60fe742fa7c85"),
        ("https://mediaman.example/" + "a" * 180, 57, "e397f0e358f05bba"),
    ],
)
def test_the_qr_code_is_the_one_a_camera_reads(text: str, side: int, digest: str) -> None:
    rows = _run("qr", text)
    assert (len(rows), {len(row) for row in rows}) == (side, {side})
    assert sha256("".join(rows).encode()).hexdigest()[:16] == digest


def test_an_address_too_long_for_a_code_has_none() -> None:
    assert _run("qr", "x" * 214) is None


def test_the_page_says_nothing_of_full_screen_and_asks_for_no_press() -> None:
    page = (STATIC / "../templates/tv.html").read_text()
    script = (STATIC / "js/tv.js").read_text()
    css = (STATIC / "css/tv.css").read_text()
    assert 'id="f"' not in page and "full screen" not in page.lower()
    assert "full screen" not in re.sub(r"//.*|/\*.*?\*/", "", script, flags=re.S).lower()
    assert ".fs" not in css


def test_a_film_starts_by_itself_and_nothing_asks_for_full_screen_before_a_press() -> None:
    out = _run("fullUnasked")
    assert out["calls"] == ["play"] and out["paused"] is False
    assert out["asks"] == 0
    assert "Press OK" not in out["said"]


def test_a_key_press_acts_and_quietly_takes_the_whole_page_full_screen_once() -> None:
    out = _run("fullByKey")
    assert out["before"] == 0 and out["polled"] == 0
    assert out["first"]["asks"] == ["root"]
    # the press did what it always does: the idle page's button asked for a code
    assert "Type this code" in out["first"]["said"]
    assert out["asks"] == 1


@pytest.mark.parametrize("where", ["button", "page"])
def test_a_click_from_a_pointing_remote_asks_for_full_screen_once(where: str) -> None:
    out = _run("fullByClick", where)
    assert out["asks"] == ["root"]
    assert out["after"] == 1
    if where == "button":
        assert "Type this code" in out["then"]
    else:
        assert out["then"] == out["said"]


def test_back_still_goes_back_and_asks_for_no_full_screen() -> None:
    out = _run("fullAndBack")
    assert "Type this code" in out["code"]
    assert "Living room is ready" in out["back"]
    assert out["asks"] == 1


def test_leaving_full_screen_with_no_key_of_its_own_is_a_back() -> None:
    assert _run("fullLeftAlone", False) == {"made": ["Escape"]}


def test_leaving_full_screen_after_a_back_key_is_not_a_second_back() -> None:
    assert _run("fullLeftAlone", True) == {"made": []}


def test_leaving_full_screen_from_a_field_is_not_a_back() -> None:
    assert _run("fullLeftTyping") == {"made": []}


def test_leaving_full_screen_as_the_page_is_hidden_is_not_a_back() -> None:
    assert _run("fullLeftHidden") == {"made": []}


def test_the_press_that_asks_for_full_screen_still_does_its_own_work() -> None:
    out = _run("fullFirstOk")
    assert out["asks"] == 1 and out["calls"] == ["pause"]


def test_a_browser_that_wants_a_key_first_plays_and_goes_full_screen_at_one_press() -> None:
    out = _run("fullFirstOk", "blocked")
    assert out["order"] == ["play", "full"]
    assert "Press OK to play" in out["said"] and "full screen" not in out["said"]
    assert out["asks"] == 1 and out["calls"] == ["play"]


def test_a_refused_request_is_made_again_only_after_a_minute() -> None:
    out = _run("fullRefused")
    assert out["refused"]["asks"] == 1 and "Type this code" in out["refused"]["said"]
    assert out["soon"] == 1
    assert out["asks"] == 2


@pytest.mark.parametrize("kind", ["webkit", "webkitOld"])
def test_a_browser_with_only_a_prefixed_api_goes_full_screen_and_asks_again_after_leaving(
    kind: str,
) -> None:
    out = _run("fullWebkit", kind)
    assert out == {"inFull": 1, "asks": ["root", "root"]}


def test_a_first_press_that_is_not_ok_acts_and_asks_for_full_screen() -> None:
    out = _run("fullFirstArrow")
    assert out["before"] == "ov hide"
    # Right with the controls away steps on, and brings them with the step's bubble.
    assert out["ov"] == "ov seeking" and out["asks"] == 1


@pytest.mark.parametrize("page", ["conn", "restarted"])
def test_a_page_whose_only_button_is_harmless_goes_full_screen_and_acts_at_the_first_ok(
    page: str,
) -> None:
    out = _run("fullThenAct", page)
    assert out["asks"] == 1
    assert out["then"] != out["said"]


def test_a_file_plex_cannot_play_says_why_and_offers_no_try_again() -> None:
    said = _run("failsWith", "unplayable_dolby_vision_5")
    # The TV asks for nothing itself: the person's phone, signed in, does.
    assert "Dolby Vision" in said and "phone or laptop" in said and "Get another copy" in said
    assert "Try again" not in said
    assert "Try again" in _run("failsWith", "unreachable")


@pytest.mark.parametrize("who", ["another_title", "another_title:admin"])
def test_a_file_of_another_title_says_so_and_sends_nobody_to_put_it_right(who: str) -> None:
    said = _run("failsWith", who)
    assert "Wrong file" in said and "The file here is not this title." in said
    assert "Fix Match" not in said and "Try again" not in said
    # No other screen would play it.
    assert "play here" not in said


def _declared(selector: str) -> dict[str, str]:
    """What tv.css declares for *selector* outside any @media, its rules merged in order."""
    out: dict[str, str] = {}
    for where, selectors, decls in rules("tv.css"):
        if not where and selector in selectors:
            out.update(decls)
    return out


def test_a_refusal_is_said_for_what_it_is_and_never_as_plex_out_of_reach() -> None:
    out = _run("refusals")
    assert "There is no next episode" in out["next"]
    assert "isn’t playing on the TV any more" in out["again"]
    for said in out.values():
        assert "reach Plex" not in said
    # mediaman answered the Stop, so it is not said to be silent.
    assert "isn’t answering" not in out["stop"]


def test_a_next_episode_that_cannot_start_says_so_in_place_of_a_count_stuck_at_nought() -> None:
    out = _run("autoFails")
    assert "Next episode couldn’t start" in out["failed"] and "reach Plex" in out["failed"]
    assert "Next episode in 0" not in out["failed"]
    # It goes on trying by itself, and keeps saying why while it does.
    assert out["asks"] >= 2 and "Next episode couldn’t start" in out["retried"]


def test_the_address_to_type_on_the_pairing_screen_breaks_only_after_a_dot_or_slash() -> None:
    out = _run("longAddress")
    assert out.replace("<wbr>", "") == "mediaman.vilmar-family-home.duckdns.org:8443/pair"
    assert "duckdns.<wbr>org:8443/<wbr>pair" in out
    assert "word-break" not in _declared(".addr")


def test_the_title_keeps_clear_of_the_skip_note_only_while_it_shows() -> None:
    out = _run("noteRoom")
    assert out["counting"] == {"note": True, "top": "top noted"}
    assert out["after"] == "top"
    assert "right" in _declared(".top.noted")


def test_the_wait_for_a_code_counts_down_and_says_seconds_under_a_minute() -> None:
    out = _run("slowCounts")
    assert "in 3 minutes" in out["first"]
    assert "in 55 seconds" in out["later"]
    assert "a minute" not in out["later"]
    assert "in 15 seconds" in out["last"]


def test_a_long_name_under_a_face_ends_in_an_ellipsis_within_two_lines() -> None:
    pn = _declared(".pn")
    assert (pn["-webkit-line-clamp"], pn["display"], pn["max-height"]) == (
        "2",
        "-webkit-box",
        "80px",
    )


def test_a_browser_that_starts_films_only_silent_plays_muted_and_the_next_key_brings_the_sound() -> (
    None
):
    out = _run("soundAtKey")
    assert out["before"]["muted"] is True and out["before"]["state"] == "playing"
    assert out["before"]["note"] == "Press any key for sound"
    assert "Press OK to play" not in out["before"]["said"]
    assert (out["muted"], out["note"]) == (False, "sk")


def test_the_sound_note_goes_when_the_phone_unmutes_and_comes_back_for_a_next_film_that_starts_silent() -> (
    None
):
    out = _run("hushedNotes")
    assert out["first"] != "sk"
    assert (out["afterMute"]["muted"], out["afterMute"]["note"]) == (False, "sk")
    assert out["next"]["note"] != "sk" and out["next"]["text"] == "Press any key for sound"


def test_steps_back_and_on_grow_as_they_are_held_and_start_at_10_s_again_after_a_pause() -> None:
    out = _run("strides")
    assert out["run"] == [10, 10, 10, 30, 30, 30, 30, 60, 60]
    assert out["again"] == [10]
    # OK held on Back 10 steps on, as the remote's own keys do.
    assert out["held"] == [-10, -10, -10, -30]


def test_a_next_episode_offered_late_leaves_the_ring_on_stop_and_ok_stops() -> None:
    out = _run("lateNext")
    assert out["before"] == out["after"] == "Stop"
    assert out["asks"] == ["stop"]


def test_back_from_a_code_to_pair_another_person_ends_the_code() -> None:
    out = _run("anotherPersonBack")
    assert out["shown"] and out["polledBefore"] >= 1
    assert not out["code"]
    assert out["dropped"] == ["fresh"]
    assert out["polledAfter"] == 0


def test_the_page_says_while_the_player_controls_show_so_a_toast_sits_above_them() -> None:
    out = _run("controlsUp")
    went = out.pop("went")
    assert out == {"woken": True, "gone": False, "again": True, "wokenAgain": False, "ended": False}
    # As they go, it says so for the time they take: what their line told comes after them.
    assert went == [False, True, True, False]


def test_news_of_the_film_waits_for_the_controls_to_have_gone() -> None:
    css = (STATIC / "css/tv.css").read_text()
    hidden = "{ opacity: 0; visibility: hidden;"
    rule = "html.tv-ctl-out .tvx-toast.is-over, html.tv-ctl-out .tvx-toast.is-over.on " + hidden
    assert rule in css
    # tv.js keeps the mark for as long as the controls take to fade.
    fade = re.search(r"\.ov\.hide \{ opacity: 0;[^}]*transition: opacity \.(\d+)s", css)[1]
    wait = re.search(r"var CTL_OUT_MS = (\d+);", (STATIC / "js/tv.js").read_text())[1]
    assert int(wait) == int(fade) * 100


@pytest.mark.parametrize("then", ["", "unpair"])
def test_back_before_the_code_comes_stays_back_and_ends_the_late_code(then: str) -> None:
    out = _run("anotherPersonBackEarly", then)
    assert out["idle"] and not out["code"]
    assert out["dropped"] == ["fresh"]
    assert out["polled"] == 0
