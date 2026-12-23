"""The TV app's Find (static/js/tv/search.js and keyboard.js), run beside tv.js under node: the list
of what was asked for, what words find, ideas, a phone's words, and the news of what has come."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_find_harness.js"


def _run(scenario: str, *args: str):
    result = run_node(HARNESS, scenario, *args, node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout.replace("\xa0", " "))
    if isinstance(out, dict):
        assert out.pop("errors", []) == []
    return out


# ── the list, before a letter is typed ──


def test_the_list_holds_what_was_asked_for_and_is_one_press_from_either_side_of_the_letters():
    out = _run("opens")
    assert out["seen"] == [
        "# Ready to watch",
        "Lanterns [Play]",
        "# On the way",
        "Kites [12 min left]",
        "Post [Still looking]",
        "# Not out yet",
        "Orbit [In cinemas from 14 March]",
        "# Not found",
        "Moon [Still looking]",
    ]
    assert (out["focused"], out["left"], out["back"], out["right"]) == (
        "A",
        "Lanterns",
        "F",
        "Lanterns",
    )
    # Right on a title, at the screen's edge, does nothing.
    assert out["edge"] == "Lanterns"
    # Up from the top stays; the row left is the one come back to.
    assert out["stays"] == "Lanterns" and out["again"] == ["Kites", "F", "Kites"]
    # The tabs do not show on Find, and are not in the way; Back is on the one it was opened from.
    assert out["tabs"] == [None, None]
    assert (out["home"], out["tab"], out["reach"]) == ("home", "tva-search", ["", ""])


def test_a_show_with_an_episode_to_watch_says_so_while_the_rest_comes():
    assert _run("partly")["seen"][-1] == "Orchard [1 of 8 ready]"


def test_an_asked_title_not_out_with_no_download_says_the_servers_words_or_no_date():
    assert [line for line in _run("unlisted") if line.endswith("]")] == [
        "Home [At home from 14 Mar]",
        "Cinema [In cinemas from 14 Mar]",
        "Unsaid [Not out yet]",
    ]


def test_the_right_edge_says_how_each_title_stands_and_its_poster_is_dark_where_it_has_not_come():
    out = _run("stands")
    assert out["usual"] == [
        # In the library, which its heading says.
        ["Film · 2024", "", 0],
        ["Film · 2024", "Get", 0],
        ["Film · 2024", "Get it back", 0],
        ["Film · 2024 · In cinemas from 14 Mar 2026", "Get it when it’s out", 0],
        ["Film · 2024 · At home from 14 Mar 2026", "Get it when it’s out", 0],
        ["Film · 2024", "On its way", 100],
        # Here already, and there is nothing to get: the reason it cannot play.
        ["Film · 2024", "Disk isn’t connected", 0],
        ["Film · 2024 · 34%", "12 min left", 66],
        ["Film · 2024", "52%", 48],
        ["Show · 2024 · Season 4 · 9%", "20 min left", 91],
        ["Film · 2024", "Almost ready", 0],
        ["Film · 2024", "Waiting its turn", 100],
        ["Film · 2024", "Waiting for space", 100],
        ["Film · 2024", "!Getting it", 100],
        ["Film · 2024", "Still looking", 100],
        ["Film · 2024", "Still looking", 100],
        ["Film · 2024", "At home from 14 March", 100],
        ["Film · 2024", "Not out yet", 100],
        # Its day but not the words for it: no date is made up here.
        ["Film · 2024", "Get it when it’s out", 0],
    ]
    # With downloads off nothing can be got, and all that comes is on hold, as far as it got.
    assert out["off"] == [
        ["Film · 2024", "", 0],
        ["Film · 2024", "", 0],
        ["Film · 2024 · In cinemas from 14 Mar 2026", "", 0],
        ["Film · 2024 · At home from 14 Mar 2026", "", 0],
        ["Film · 2024", "On hold", 100],
        ["Film · 2024", "Disk isn’t connected", 0],
        ["Film · 2024 · 34%", "On hold", 66],
        ["Film · 2024", "On hold", 100],
        ["Film · 2024", "On hold", 100],
        ["Film · 2024", "At home from 14 March", 100],
    ]
    assert out["heads"] == ["# Not here"]


def test_ok_on_what_has_come_plays_it_and_opens_its_page_where_nothing_says_what_to_play() -> None:
    assert _run("plays") == {
        "played": {"rating_key": "Lanterns", "confirm": False},
        "plays": 1,
        "opened": "title movie-Harbour",
    }


def test_the_list_is_read_again_only_while_it_shows_and_what_comes_leaves_the_focus_where_it_was():
    out = _run("follows")
    # One read in ten seconds while something downloads, none under a title's page, one on Back.
    assert (out["moving"], out["covered"], out["back"], out["slower"]) == (1, 0, 1, 1)
    assert out["now"]["seen"][:3] == ["# Ready to watch", "Kites [Play]", "# On the way"]
    assert out["was"] == {key: out["now"][key] for key in ("focused", "at")}


@pytest.mark.parametrize("typed", ["", "typed"])
def test_a_title_that_arrives_under_the_focus_keeps_it_and_ok_plays_it(typed) -> None:
    out = _run("lands", typed)
    assert (out["was"], out["now"], out["says"], out["plays"]) == ("Kites", "Kites", True, 1)


@pytest.mark.parametrize("gap", ["150", "250"])
@pytest.mark.parametrize("how", ["again", "leaves", "turns"])
def test_a_doubled_ok_plays_nothing_that_has_only_just_come_under_the_focus(how, gap) -> None:
    out = _run("doubled", how, gap)
    assert out["on"] == "Kites" and out["soon"] == 0
    # A press of its own, a moment later, plays it.
    assert out["later"] == 1


@pytest.mark.parametrize(("times", "gap"), [(3, 130), (5, 90), (4, 250)])
def test_quick_oks_on_play_ask_for_one_play_and_none_reaches_the_film(times, gap) -> None:
    assert _run("quick", str(times), str(gap)) == {
        "plays": 1,
        "up": True,
        "reached": 0,
        "later": 1,
    }


def test_back_to_a_row_that_has_left_is_on_the_row_that_took_its_place() -> None:
    out = _run("rowGone")
    assert out["under"] == "title" and out["at"] == ["Moon"]
    assert out["seen"] == ["# On the way", "Kites [12 min left]", "Moon [Waiting its turn]"]


def test_nothing_of_the_person_before_shows_or_is_counted_once_another_is_chosen() -> None:
    out = _run("switched")
    assert out["first"] == {"seen": ["# Ready to watch", "Lanterns [Play]"], "count": "1"}
    assert out["lists"] == ["… … …", "# On the way Kites [12 min left]"]
    # Its room is kept while theirs is not known; they have none.
    assert out["count"] == ["room", "none"]


@pytest.mark.parametrize(("height", "top"), [(46, 96), (82, 132)])
def test_a_note_takes_only_the_lines_it_is_laid_out_on(height, top) -> None:
    assert _run("noteRoom", str(height)) == top


def test_what_was_asked_for_still_stands_with_a_word_on_it_while_it_cannot_be_read() -> None:
    assert _run("away", "lost") == [
        "Something went wrong. As it was a moment ago.",
        "# On the way",
        "Kites [12 min left]",
    ]
    off = _run("away", "off")
    assert off[0].startswith("Downloads aren’t available right now.")
    assert off[1:] == ["# Ready to watch", "Lanterns [Play]", "# On the way", "Kites [On hold]"]


def test_a_full_disk_is_said_once_over_the_list_only_where_nothing_moves() -> None:
    assert _run("away", "full") == [
        "There is no room on the disk. These carry on by themselves once there is.",
        "# On the way",
        "Post [Waiting for space]",
    ]
    assert _run("away", "some")[0] == "# On the way"


def test_a_list_that_never_came_is_asked_for_again_on_ok() -> None:
    out = _run("never")
    assert out["seen"] == ["Can’t show what you asked for [Try again]"]
    assert out["after"] == ["# On the way", "Kites [12 min left]"] and out["focused"] == "Kites"


def test_a_long_list_follows_the_focus_and_keeps_still_under_a_pointer() -> None:
    out = _run("scrolls")
    assert out["first"] == 0 and out["six"]["up"] > 0
    assert out["pointed"] == {"focused": "T9", "up": out["six"]["up"]}
    # The last row shows whole, above the screen's margin.
    assert out["last"]["focused"] == "T29" and 0 <= out["last"]["shows"] <= 972 - 148
    assert out["letters"] == 0
    # Only the rows near what shows hold a picture.
    assert out["pictures"] < 20


# ── what words find ──


def test_letters_turn_the_list_into_finds_and_clearing_them_brings_it_back() -> None:
    out = _run("types")
    assert out["one"] == ["# Here", "Alpha", "Two more letters look beyond the library."]
    assert out["two"] == "One more letter looks beyond the library."
    assert out["three"]["value"] == out["three"]["shown"] == "abc"
    assert out["three"]["seen"] == ["# Here", "Abc", "# Not here yet", "…", "…", "…", "…"]
    assert out["three"]["searches"] == [
        "app/search?q=a&only=library",
        "app/search?q=ab&only=library",
        "app/search?q=abc&only=library",
    ]
    # Beyond the library once typing rests.
    assert out["rested"] == {
        "seen": ["# Here", "Abc", "# Not here yet", "Abcde [Get]"],
        "searches": ["app/search?q=abc"],
    }
    # Delete, held, took all three.
    assert out["cleared"] == {"value": "", "seen": ["# On the way", "Kites [12 min left]"]}


def test_late_finds_go_after_those_that_stood_and_never_move_the_row_under_the_focus() -> None:
    out = _run("late")
    assert out["waiting"] == ["# Not here yet", "Star One [Get]", "Starling [Get]", "…", "…"]
    assert out["seen"] == [
        "# Here",
        "Star A",
        "Star B",
        "Star C",
        "# Not here yet",
        "Star One [Get]",
        "Starling [Get]",
        "Star Zero [Get]",
    ]
    assert (out["focused"], out["moved"]) == ("Starling", 0)


def test_the_library_alone_searched_says_so_and_trying_again_keeps_the_focus() -> None:
    out = _run("failed", "far")
    assert out["said"] == [
        "# Here",
        "Abc",
        "# Beyond the library",
        "Only the library was searched [Try again]",
    ]
    assert out["on"].endswith("Try again") and out["trying"].endswith("Trying…")
    assert out["seen"] == ["# Here", "Abc", "# Not here yet", "Abcde [Get]"]
    assert out["focused"] == "Abcde"


@pytest.mark.parametrize(
    ("status", "said"),
    [
        (500, "Something went wrong. Try again in a moment."),
        (502, "Something went wrong. Try again in a moment."),
    ],
)
def test_an_answer_that_mediaman_broke_is_said_to_be_one(status, said) -> None:
    out = _run("sorry", str(status))
    assert said in out["list"] and said in out["search"]


def test_a_silence_is_waited_out_with_no_word_and_what_was_asked_then_comes() -> None:
    out = _run("silent")
    assert set(out["list"]) == {"…"}
    # What the library has is not known, so nothing is said not to be here.
    assert out["search"] == ["Looking in the library…", "…", "…", "…", "…"]
    assert "Abc" in out["back"] and out["then"] == ["# On the way", "Kites [12 min left]"]


def test_letters_typed_in_a_silence_are_asked_for_once_as_it_ends_and_under_no_film() -> None:
    out = _run("silentTyping")
    assert out["searches"] == ["app/search?q=abcdef"] and "Abc" in out["seen"]
    film = _run("silentTyping", "film")
    assert film["asked"] == 0 and "Abc" in film["after"]


def test_a_failed_search_is_not_nothing_found_and_can_be_tried_again() -> None:
    out = _run("failed", "lost")
    assert out["said"] == ["Can’t search right now [Try again]"]
    assert out["seen"][:2] == ["# Here", "Abc"] and out["focused"] == "Abc"


def test_nothing_found_offers_ideas_only_where_this_tv_may_ask_for_them() -> None:
    assert _run("nothing", "ai") == {
        "seen": ["Nothing called “zzz”"],
        "more": "Check the letters, or ask for something like it.",
        "ask": False,
    }
    alone = _run("nothing", "no")
    assert (alone["more"], alone["ask"]) == ("Check the letters.", True)


def test_a_slow_library_keeps_only_what_still_fits_and_says_that_it_looks() -> None:
    out = _run("slowly")
    more = "One more letter looks beyond the library."
    assert out["at"] == ["# Here", "Alpha", "Abba", more]
    assert out["fits"] == ["# Here", "Abba", more]
    assert out["none"] == ["Looking in the library…", more]


def test_back_from_a_title_asked_for_is_on_it_in_the_same_search_as_it_stands_now() -> None:
    out = _run("askedFor")
    assert out["opened"] == "title tmdb-movie-Kites"
    assert (out["top"], out["value"], out["focused"]) == ("search", "kit", "Kites")
    assert out["seen"] == ["# Not here yet", "Kitchen [Get]", "Kites [Still looking]"]


def test_a_reload_puts_back_the_words_their_finds_and_the_focus() -> None:
    assert _run("reloaded") == {"top": "search", "value": "abc", "focused": "Abcb"}


def test_a_find_with_no_poster_or_a_broken_one_stands_in_with_the_glyph_of_its_kind() -> None:
    assert _run("noPicture") == [[True, True, False], [True, True, True], [False, True, False]]


# ── the news of what has come ──


def test_what_has_come_is_counted_on_the_tab_and_said_once_without_taking_the_focus() -> None:
    out = _run("news")
    assert out["none"] == ["", []]
    assert out["one"] == ["", ["Lanterns is ready"], "1", "h1", "Lanterns is ready"]
    assert out["once"] == []
    assert out["more"] == [["Foxes and 1 more are ready"], "3"]


def test_opened_another_day_the_app_says_only_what_that_person_was_not_told_of() -> None:
    assert (_run("newsLater", "1"), _run("newsLater", "2")) == ("", "Lanterns is ready")


def test_nothing_is_asked_or_said_over_a_film_and_what_came_is_said_once_it_is_left() -> None:
    out = _run("newsFilm")
    assert out["during"] == {"toast": "", "asks": 0} and out["after"] == "Lanterns is ready"


@pytest.mark.parametrize("which", ["news", "phone"])
def test_a_line_that_is_up_goes_the_moment_a_film_takes_the_screen(which) -> None:
    assert _run("lineOverFilm", which) == {"before": True, "played": True, "over": False}


def test_the_season_that_came_is_named_and_one_arrival_is_told_once() -> None:
    out = _run("newsSeason")
    assert out["first"] == ["Harbour: Season 4 is ready"]
    assert out["same"] == [] and out["next"] == ["Harbour: Specials are ready"]
    assert out["under"] == ["Show", "2024", "Specials are new"]


def test_the_list_showing_what_came_says_no_more_of_it_and_a_search_over_it_does() -> None:
    assert _run("newsOnFind") == {"said": [], "seen": "# Ready to watch", "same": True}
    typed = _run("newsOnFind", "typed")
    assert typed["said"] == ["Lanterns is ready"] and typed["same"] is True


def test_a_season_is_said_once_each_and_what_an_older_page_told_of_is_not_said_again() -> None:
    out = _run("newsSeasons")
    assert out["older"] == []
    assert out["second"] == ["tv-9: Season 2 is ready"]
    assert out["first"] == ["tv-9: Season 1 is ready"]
    assert out["gone"] == out["back"] == []
    assert out["later"] == ["tv-7: Season 3 is ready"]


def test_ready_shows_stay_on_the_screen_while_not_all_of_them_can_be_told() -> None:
    out = _run("keptReady")
    cut = out["cut"]
    ready = cut[cut.index("# Ready to watch") + 1 : cut.index("# On the way")]
    assert ready == ["Foxes [Play]", "Harbour [Play]", "Lanterns [Play]"]
    # One on its way now stands there alone, and one played goes where all that is ready is told.
    assert [line.startswith("Harbour [") for line in out["moved"]].count(True) == 1
    assert "Harbour [Play]" not in out["moved"]
    assert not any(line.startswith("Harbour") for line in out["played"])


def test_the_count_on_the_tab_is_not_lowered_by_an_answer_that_lacks_some_of_what_is_ready():
    out = _run("countUnwhole")
    assert (out["whole"], out["checked"], out["find"]) == ("2", "2", "2")
    assert out["played"] == "1"


def test_find_opened_as_someone_else_is_chosen_lists_nothing_of_whoever_watched_before() -> None:
    out = _run("switching")
    assert out["asks"] == 0 and "Lanterns [Play]" not in out["during"]
    assert out["after"] == ["# Ready to watch", "Foxes [Play]"]


def test_a_film_that_has_not_come_keeps_no_other_title_from_being_played() -> None:
    out = _run("another")
    assert (out["unanswered"], out["plays"]) == (1, ["Foxes", "Kites"])


# ── ideas ──


def test_ideas_come_under_what_was_found_one_press_from_the_button_that_asked() -> None:
    out = _run("ideas")
    assert out["dim"] == [True, False] and out["early"] == "Type three letters or more first"
    assert out["busy"]["label"] == "Thinking…"
    assert out["busy"]["seen"][2:4] == ["# Ideas", "Thinking of something like it…"]
    assert out["asked"] == {"q": "space films"}
    # What was found already is not an idea; titles are text, never markup.
    assert out["seen"] == [
        "# Not here yet",
        "Space [Get]",
        "# Ideas",
        "Moon [Here]",
        "<b>Solaris</b> [Get]",
    ]
    assert out["focused"] == out["label"] == "Something like it" and out["first"] == "Moon"


@pytest.mark.parametrize("error", ["unplayable", "another_title"])
def test_a_film_that_cannot_play_is_left_to_the_dialog_that_says_so(error) -> None:
    out = _run("refusedPlay", error)
    assert out["plays"] == 1 and not out["toast"]


@pytest.mark.parametrize(
    ("status", "error", "said", "again"),
    [
        (409, "unavailable", "Ask isn’t available right now.", False),
        (429, "limit", "You’ve used all of today’s questions.", False),
        (429, "limit_everyone", "Everyone’s questions for today are used up.", False),
        (429, "busy", "Ask is busy right now. Try again in a moment.", True),
        (429, "too_many_requests", "Too many questions. Wait a moment.", True),
        (409, "running", "Still answering your last question. Try again in a moment.", True),
        (400, "too_short", "Add a few more words to ask.", False),
        (409, "paused", "AI answers are paused until 1 January. Search still works.", False),
        (0, "", "mediaman didn’t answer. Try again.", True),
        (500, "boom", "Ask isn’t working right now. Try again.", True),
    ],
)
def test_each_way_asking_fails_says_so_and_offers_again_only_what_may_work(
    status, error, said, again
) -> None:
    out = _run("askFails", str(status), error, "1 January")
    assert out == {"said": said, "label": "Try again" if again else "Something like it"}


@pytest.mark.parametrize(
    ("how", "said"),
    [
        ("failed", "Ask couldn’t answer that. Try again."),
        ("endless", "Ask is taking too long. Try again."),
        ("paused", "AI answers are paused until 1 January. Search still works."),
        ("empty", "No ideas came back. Try other words."),
    ],
)
def test_a_run_that_fails_never_ends_or_brings_nothing_says_so(how, said) -> None:
    assert _run("runFails", how)["said"] == said


def test_letters_typed_while_ideas_are_thought_of_drop_them() -> None:
    assert _run("ideasDropped") == ["Nothing called “spaces”"]


# ── typing: a phone, the field, a keyboard ──


def test_a_phone_types_the_words_and_back_stops_asking_it_before_it_leaves() -> None:
    out = _run("phone")
    assert out["asked"] == {
        "body": {"on": True, "text": ""},
        "label": "Look at your phone…",
        "toast": "Look at your phone, and type it there",
    }
    assert out["typed"] == {
        "value": "ali",
        "searches": "app/search?q=ali&only=library",
        "label": "Stop typing on a phone",
        "toast": "",
    }
    assert out["back"] == {"top": "search", "body": {"on": False}, "label": "Type on a phone"}
    assert out["top"] == "home"


def test_no_phone_answering_is_said_once_the_ask_runs_out_and_not_by_a_poll_from_before_it() -> (
    None
):
    assert _run("phoneNone") == {
        "stale": "Look at your phone…",
        "label": "Type on a phone",
        "toast": "No phone answered. Open mediaman on one paired with this TV.",
    }


def test_words_typed_on_the_tv_go_to_its_phones_once_typing_rests_and_theirs_are_not_sent_back():
    assert _run("phoneTyped") == {"mine": ["du"], "field": "dune", "after": ["du"]}


def test_a_poll_sent_before_the_tvs_words_were_answered_does_not_bring_back_the_old_words() -> None:
    assert _run("phoneOvertaken") == ["dune"]


def test_an_emoji_is_deleted_whole_and_one_cut_in_half_is_never_sent() -> None:
    out = _run("emoji")
    assert out["deleted"] == {"value": "a", "seen": "Alpha"}
    assert out["half"] == "app/search?q=a&only=library" and out["cut"] == [199, False]


def test_the_field_takes_the_browsers_focus_only_on_ok_and_enter_in_it_asks_for_everything():
    out = _run("field")
    # No keyboard of the TV's own opens as the focus only passes.
    assert (out["on"], out["mode"], out["before"]) == ("field", ["search", "none"], False)
    assert (out["held"], out["let"]) == (True, False)
    assert out["searches"] == ["app/search?q=dune&only=library", "app/search?q=dune"]
    assert out["seen"] == ["# Not here yet", "Dune [Get]"]
    assert (out["after"], out["down"]) == (False, "A")


def test_a_keyboards_backspace_takes_a_letter_while_there_is_one_and_then_is_back() -> None:
    out = _run("physicalKeys")
    assert out["typed"] == "du &" and all(out["prevented"])
    assert out["taken"] == ["search", "du "] and out["ctrl"] == "du "
    assert out["left"] == "home"


def test_a_film_playing_over_find_keeps_the_keyboards_space_and_backspace() -> None:
    assert _run("playerUp") == {"top": "search", "up": True, "field": "dune"}
