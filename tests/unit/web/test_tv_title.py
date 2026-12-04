"""The TV app's title and person screens (static/js/tv/title.js, person.js), run beside the real
tv.js under node against a fake server."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node
from tests.unit.web._css import px, rgb, rules, style

HARNESS = Path(__file__).parent / "js" / "tv_harness.js"


def _run(scenario: str, arg: str | None = None):
    args = ("app", scenario) + ((arg,) if arg is not None else ())
    result = run_node(HARNESS, *args, node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_film_resumes_by_ok_and_starts_over_from_nought_with_its_title_as_text() -> None:
    out = _run("titleFilm")
    assert out["name"] == "Glass <b>Orchard</b>" and out["markup"] == 0
    assert out["buttons"][0].startswith("Resume") and "42 min left" in out["buttons"][0]
    assert out["focused"].startswith("Resume")
    assert out["plays"] == [
        {"rating_key": "101", "position_s": None, "confirm": False},
        {"rating_key": "101", "position_s": 0, "confirm": False},
    ]


def test_a_busy_tv_asks_before_stopping_what_plays_and_plays_only_when_told() -> None:
    told = _run("titleBusy", "Play this")
    assert "Dune" in told["asked"] and "bob" in told["asked"]
    assert [p["confirm"] for p in told["plays"]] == [False, True]
    kept = _run("titleBusy", "Cancel")
    assert [p["confirm"] for p in kept["plays"]] == [False]
    assert kept["dialog"] is None


def test_a_film_several_watch_together_is_said_to_play_for_them_all() -> None:
    assert "is playing for bob and amy." in _run("titleBusy", "Cancel|amy")["asked"]
    assert "is playing for bob and 2\xa0others." in _run("titleBusy", "Cancel|amy,cat")["asked"]


def test_home_and_a_title_ask_the_same_before_stopping_a_film_with_cancel_first() -> None:
    out = _run("busyDialogs")
    assert out["home"] == out["title"]
    assert out["home"]["title"] == "Stop what is playing?"
    assert "Dune" in out["home"]["text"] and "bob" in out["home"]["text"]
    assert out["home"]["buttons"] == ["Cancel", "Play this"] and out["home"]["focused"] == "Cancel"
    assert out["errors"] == []


@pytest.mark.parametrize(("on", "kept"), [("episode", "Episode 3"), ("button", "Download seasons")])
def test_after_a_film_the_title_read_again_keeps_the_focus_on_what_it_was_on(
    on: str, kept: str
) -> None:
    # Start over comes before everything else as the title is read again.
    out = _run("titleAfterPlay", on)
    assert out["reads"] == 2 and out["buttons"][1] == "Start over"
    assert kept in out["focused"]
    assert out["errors"] == []


@pytest.mark.parametrize(
    ("how", "words"),
    [
        ("429:too_many_streams", "as many screens"),
        ("409:superseded", "same moment"),
        # The TV has its own Audio & subtitles menu: the phone is not where to go.
        ("409:track_unavailable", "in Audio & subtitles"),
        ("502:unreachable", "Plex is not answering"),
    ],
)
def test_a_play_that_fails_says_why_and_is_never_tried_again_alone(how: str, words: str) -> None:
    out = _run("titlePlayFails", how)
    assert words in out["said"]
    assert out["plays"] == 1


def test_a_show_marks_next_up_switches_season_on_focus_rest_and_plays_episodes() -> None:
    out = _run("titleShow")
    assert out["buttons"][0] == "Play S1 E2"
    assert (out["tabs"], out["on"], out["next"]) == (
        ["Season 1", "Season 2"],
        "Season 1",
        "Episode 2",
    )
    # Passing over a season asks for nothing; resting on it does.
    assert out["early"] == 0
    assert out["later"] == {"asked": 1, "eps": ["Episode 1", "Episode 2"], "on": "Season 2"}
    # One in progress resumes; one not begun starts at its start.
    assert out["plays"] == [
        {"rating_key": "f1", "position_s": None, "confirm": False},
        {"rating_key": "f2", "position_s": 0, "confirm": False},
    ]


@pytest.mark.parametrize(
    ("status", "said", "after"),
    [
        ("200", "Radarr took it.", ["Asked for"]),
        ("none", "already on its way", ["Already asked for"]),
        ("leaving", "Keep it first", ["Request"]),
        ("off", "Downloads are off for this show", ["Request"]),
        ("409", "asked for already", ["Already asked for"]),
        ("repeat", "asked for already", ["Already asked for"]),
        ("downloading", "downloading already", ["Already downloading"]),
        ("429", "Too many download requests", ["Request"]),
        ("502", "Not asked for: Radarr said no", ["Request"]),
        ("0", "not answering", ["Request"]),
    ],
)
def test_a_film_request_is_confirmed_sent_and_its_outcome_told(
    status: str, said: str, after: list[str]
) -> None:
    out = _run("titleRequest", status)
    assert out["before"] == ["Request"] and "Request Glass" in out["asked"]
    # A recommendation's own address is not the TV's: the TV asks by the TMDB id.
    assert out["bodies"] == [
        {"media_type": "movie", "tmdb_id": 77, "title": "Glass <b>Orchard</b>"}
    ]
    assert said in out["said"]
    assert out["after"] == after
    # What stands where the Request button was keeps the focus.
    assert out["focused"] == after[0]


def test_a_title_already_downloading_offers_no_request() -> None:
    assert _run("titleDownloading") == ["Downloading · 40%"]


def test_a_download_done_and_still_in_the_queue_says_it_is_importing() -> None:
    assert _run("titleDownloading", "100") == ["Importing"]
    assert _run("titleDownloading", "99.5") == ["Downloading · 99%"]


def test_a_show_asks_only_for_the_seasons_left_ticked() -> None:
    out = _run("titleSeasons")
    assert out["chips"] == ["Season 3", "Season 4"]
    assert (out["ask"], out["one"]) == ("Ask for 2 seasons", "Ask for 1 season")
    assert out["bodies"] == [
        {"media_type": "tv", "tmdb_id": 55, "title": "Severed", "search_seasons": [4]}
    ]
    assert out["after"] == ["Play S1 E2", "Asked for"]


def test_a_focused_season_tab_is_always_whole_on_the_screen() -> None:
    edge = 1728  # a row's width inside the screen's margins
    for left, right in _run("titleTabs").values():
        assert left >= 0 and right <= edge


def test_choose_a_season_is_dimmed_and_asks_for_nothing_while_none_is_ticked() -> None:
    out = _run("titleSeasonsNone")
    assert (out["label"], out["off"], out["disabled"]) == ("Choose a season", True, "true")
    assert (out["sent"], out["open"]) == (0, True)
    assert out["after"] == {"label": "Ask for 1 season", "off": False}
    assert float(style(".tvx .tvx-btn.is-off", "tv-title.css")["opacity"]) < 1


def test_a_season_chip_keeps_its_width_when_unticked() -> None:
    unticked = style(".tvx .tvt-chip:before", "tv-title.css")
    ticked = style(".tvx .tvt-chip.is-on:before", "tv-title.css")
    assert unticked["content"] == ticked.get("content", unticked["content"])
    assert "display" not in ticked and unticked.get("visibility") == "hidden"


def test_keeps_four_buttons_fit_on_one_line_of_a_dialog() -> None:
    box, button = style(".tvx-dlg", "tv-app.css"), style(".tvx-btn", "tv-app.css")
    assert button["white-space"] == "nowrap"
    inner = px(box["width"]) - 2 * px(box["padding"].split()[1])
    pad, margin = (
        px(button["padding"].split()[1]),
        px(style(".tvx .tvx-btn", "tv-app.css")["margin"].split()[1]),
    )
    # Bold Helvetica runs to about .6 of its size a letter.
    letter = 0.6 * px(button["font-size"])
    labels = ["7 days", "30 days", "90 days", "Cancel"]
    assert sum(len(w) * letter + 2 * (pad + margin) for w in labels) <= inner


def test_a_toast_never_covers_the_top_bar() -> None:
    toast, bar = style(".tvx-toast", "tv-app.css"), style(".tva-bar", "tv-app.css")
    assert "top" not in toast or px(toast["top"]) >= px(bar["top"]) + px(bar["height"])


def test_a_toast_is_opaque_and_edged_so_nothing_behind_reads_through() -> None:
    backgrounds = [
        decls["background"]
        for _, selectors, decls in rules("tv-app.css")
        if ".tvx-toast" in selectors and "background" in decls
    ]
    # Under every browser, a token's colour included: none lets the page through.
    assert backgrounds and all(len(rgb(b)) == 3 for b in backgrounds)
    toast = style(".tvx-toast", "tv-app.css")
    assert toast["box-shadow"].startswith("0 0 0 2px #000")


def test_a_leaving_film_is_kept_for_the_days_chosen_and_the_keep_can_be_undone() -> None:
    out = _run("titleKeep")
    assert out["note"] == "Leaving in 3 days"
    assert out["keep"] == [{"media_item_id": "m101", "days": 30}]
    assert "Undo keep" in out["kept"]["buttons"] and "Keep" not in out["kept"]["buttons"]
    assert out["kept"]["note"] == "Kept for 30 days"
    # The note says it where the title is on screen: no toast over the cast says it again.
    assert out["kept"]["said"] == ""
    assert out["unkeep"] == [{"media_item_id": "m101"}]
    assert out["after"][-1] == "Keep"


def test_a_face_opens_the_person_whose_library_titles_come_first_and_open_as_held() -> None:
    out = _run("titleCast")
    # A credit with no person behind it is no face.
    assert out["faces"] == ["Ana Lund"]
    assert out["person"]["top"] == "person"
    assert out["person"]["heads"] == ["In your library", "Not in your library"]
    assert out["person"]["cards"] == ["Near", "Far"] and out["person"]["focused"].startswith("Near")
    assert out["top"] == "title"
    assert out["asked"] == ["app/title/movie-101", "app/person/7", "app/title/movie-8"]


def test_a_title_that_cannot_be_read_says_so_and_tries_again_on_ok() -> None:
    out = _run("titleFails")
    assert "not here any more" in out["said"] and out["focused"] == "Try again"
    assert out["after"]["asked"] == 2 and out["after"]["buttons"][1] == "Start over"


def test_a_show_still_downloading_with_nothing_to_play_opens_on_its_state_not_on_the_cast() -> None:
    assert _run("titleComing") == {"focused": "tvt-state", "text": "Downloading"}


def test_a_show_whose_seasons_are_only_asked_for_opens_on_its_state_not_on_the_cast() -> None:
    assert _run("titleComing", "asked") == {"focused": "tvt-state", "text": "Asked for"}


def test_a_library_show_with_a_season_on_its_way_says_so_on_its_tab_or_under_the_title() -> None:
    out = _run("titleSeasonComing")
    assert out["tabs"] == ["Season 1", "Season 2 · Downloading"] and out["quiet"] == ""
    assert out["note"] == "Season 3 · Importing"
    assert out["buttons"][0] == "Play S1 E2"


def test_a_row_heading_leaves_room_for_the_ring_of_the_card_under_it_as_home_does() -> None:
    (margin,) = [d["margin"] for w, s, d in rules("tv-title.css") if not w and ".tvt-h" in s]
    assert px(margin.split()[2]) >= 28


def test_a_show_of_one_season_has_no_tab_to_choose_it_and_down_goes_to_its_episodes() -> None:
    out = _run("titleOneSeason")
    assert out["tabs"] == [] and out["heading"] == ["Season 1 · 3 episodes"]
    assert "Episode 2" in out["focused"]


def test_a_season_that_loads_shows_its_words_at_the_rows_start_and_the_tabs_page_by_pointer() -> (
    None
):
    out = _run("titleSeasonLoads")
    assert out["slid"] and out["loading"] == "Loading the episodes…"
    assert (out["x"], out["look"], out["arrows"]) == (0, "translateX(0px)", False)
    assert out["tabArrows"] == 2


def test_paging_the_season_tabs_by_pointer_does_not_change_the_season_but_a_click_does() -> None:
    out = _run("titleTabsPaged")
    assert out["errors"] == []
    assert out["paged"]["x"] > 0 and out["paged"]["on"] == out["before"] == out["hovered"]
    assert out["clicked"] != out["before"]


def test_an_episode_with_no_picture_does_not_say_its_number_twice() -> None:
    bare, untitled, pictured = _run("titleNoPicture")
    assert bare == {"none": True, "lines": [["Episode 1", False], ["E1 · 50 min", True]]}
    assert untitled == {"none": True, "lines": [["E2 · 50 min", True]]}
    assert pictured["none"] is False
    assert style(".tvt-pic.is-none ~ .is-same", "tv-title.css")["visibility"] == "hidden"


def test_a_persons_age_follows_the_year_they_were_born_in_brackets() -> None:
    assert _run("personBorn") == ["Born 1958 (68)"]


def test_a_page_moved_up_under_the_top_bar_is_veiled_there_and_its_head_dimmed() -> None:
    out = _run("titleVeiled")
    assert out == {"veils": 1, "deep": True}
    veil = style(".tvt-veil", "tv-title.css")
    assert (
        veil["opacity"] == "0"
        and style(".tvt-page.is-deep ~ .tvt-veil", "tv-title.css")["opacity"] == "1"
    )
    # Opaque over all the top bar's height.
    assert "#000 134px" in veil["background"] and px(veil["height"]) >= 130
    reduced = "(prefers-reduced-motion: reduce)"
    for head in (".tvt-head", ".tvt-who"):
        assert float(style(f".tvt-page.is-deep {head}", "tv-title.css")["opacity"]) <= 0.3
        # An animation that holds its end would hold the head's opacity at 1 over that rule.
        for media in (None, reduced):
            rise = style(head, "tv-title.css", media)["animation"]
            assert not re.search(r"\b(both|forwards)\b", rise), (head, media, rise)


def test_the_kicker_is_gone_as_the_page_moves_up_before_it_reaches_the_top_bar() -> None:
    kick = style(".tvt-page.is-deep .tvt-kick", "tv-title.css")
    assert kick["opacity"] == "0" and kick["transition-duration"] == "0s"


@pytest.mark.parametrize(("how", "bare"), [("bare", True), ("cast", False)])
def test_a_title_with_nothing_under_its_buttons_sits_at_the_foot_of_the_screen(how, bare) -> None:
    out = _title("bare", how)
    assert ("is-bare" in out["page"].split()) is bare
    assert out["focus"]["text"].startswith("Resume") and out["errors"] == []
    if bare:
        page = style(".tvt-page.is-bare", "tv-title.css")
        assert page["top"] == "auto" and page["bottom"] == "0"


TITLE_HARNESS = Path(__file__).parent / "js" / "tv_title_harness.js"


def _title(scenario: str, arg: str | None = None):
    args = (scenario,) + ((arg,) if arg is not None else ())
    result = run_node(TITLE_HARNESS, *args, node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_film_opened_by_its_tmdb_ref_that_has_arrived_opens_as_the_library_film() -> None:
    out = _title("arrived", "movie:")
    assert out["asked"] == ["app/title/tmdb-movie-77", "app/title/movie-101"]
    assert out["buttons"][0].startswith("Resume") and out["focus"]["text"].startswith("Resume")
    # A restart opens the library film, not the TMDB one.
    assert out["kept"] == "movie-101" and out["errors"] == []


def test_a_film_whose_library_title_then_fails_opens_as_its_tmdb_title() -> None:
    out = _title("jumpFails")
    assert out["asked"] == ["app/title/tmdb-movie-77", "app/title/movie-101"]
    assert (out["name"], out["fail"]) == ("Glass Orchard", 0)
    assert out["focus"]["shown"] and "Ana Lund" in out["focus"]["text"]
    # Opened again, it looks for the library's title again.
    assert out["kept"] == "tmdb-movie-77" and out["errors"] == []


def test_a_show_that_has_arrived_has_its_seasons_and_asks_for_them_by_its_library_ref() -> None:
    out = _title("arrived", "show:")
    assert out["buttons"][0] == "Play S1 E2" and out["tabs"] == ["Season 1", "Season 2"]
    assert out["asked"][-1] == "app/title/show-5/season/2"


@pytest.mark.parametrize(("kind", "held"), [("movie", "movie-101"), ("show", "show-5")])
def test_a_tmdb_ref_answered_with_the_library_title_is_not_asked_for_again(
    kind: str, held: str
) -> None:
    out = _title("arrived", f"{kind}:held")
    assert [p for p in out["asked"] if "/season/" not in p] == [
        f"app/title/tmdb-{'tv-55' if kind == 'show' else 'movie-77'}"
    ]
    assert out["kept"] == held and out["errors"] == []
    if kind == "show":
        assert out["asked"][-1] == "app/title/show-5/season/2"


def test_keep_and_its_note_are_of_the_season_on_screen_and_a_second_press_sends_nothing() -> None:
    out = _title("keepSeason")
    assert out["before"] == {
        "note": "Season 2 leaves in 2 days",
        "buttons": ["Play S1 E2", "Keep season 2"],
    }
    assert out["keeps"] == [{"media_item_id": "k2", "days": 30}]
    # Kept, the note still warns of the other season leaving, which Keep now names.
    kept = {
        "note": "Season 2 kept for 30 days · Season 1 leaves in 5 days",
        "buttons": ["Play S1 E2", "Keep season 1", "Undo keep season 2"],
    }
    assert {k: out["kept"][k] for k in kept} == kept and out["kept"]["said"] == ""
    # Not Keep season 1, which took the pressed button's place: a second OK would keep it.
    assert out["kept"]["focus"] == {"text": "Undo keep season 2", "shown": True}
    assert out["third"] == kept and out["other"] == kept
    assert out["unkeeps"] == 1 and out["undone"]["said"] == "No longer kept."
    assert out["undone"]["focus"] == {"text": "Keep season 1", "shown": True}
    assert out["errors"] == []


def test_a_keep_answered_after_the_focus_moved_off_it_leaves_the_focus_where_it_is() -> None:
    moved = _title("keepMoved", "moved")
    assert moved["before"] == {"text": "Play S1 E2", "shown": True}
    assert moved["after"] == moved["before"] and moved["errors"] == []
    assert moved["buttons"] == ["Play S1 E2", "Undo keep season 1"]
    # Still on the pressed Keep, the focus follows it to Undo.
    stayed = _title("keepMoved", "stayed")
    assert stayed["after"] == {"text": "Undo keep season 1", "shown": True}


def test_the_seasons_beside_the_one_rested_on_are_asked_ahead_and_drawn_at_once() -> None:
    out = _title("seasonAhead")
    # [season 2, season 3] asked so far.
    assert (out["opened"], out["rested"], out["passing"]) == ([0, 0], [1, 0], [1, 0])
    assert out["moved"] == {
        "asked": [1, 1],
        "eps": ["Episode 1", "Episode 2"],
        "on": "Season 2",
    }
    assert out["errors"] == []


def test_a_season_chosen_while_it_is_asked_ahead_is_not_asked_twice() -> None:
    out = _title("aheadChosen", "ok")
    assert out["waiting"] == "Loading the episodes…" and out["asked"] == 1
    assert out["eps"] == ["Episode 1", "Episode 2"] and out["on"] == "Season 2"
    assert out["asked"] == 1 and out["errors"] == []


def test_a_season_asked_ahead_that_fails_once_chosen_is_asked_again() -> None:
    out = _title("aheadChosen", "fail")
    assert out["eps"] == ["Episode 1", "Episode 2"] and out["asked"] == 2
    assert out["errors"] == []


def test_a_season_asked_ahead_comes_in_without_drawing_over_the_season_chosen_since() -> None:
    out = _title("aheadChosen", "away")
    assert out["on"] == "Season 1" and out["eps"] == ["Episode 1", "Episode 2"]
    assert out["focus"]["shown"] and "Episode 2" in out["focus"]["text"]
    assert out["errors"] == []


def test_a_season_that_fails_to_load_offers_try_again_and_the_focus_stays_on_screen() -> None:
    out = _title("seasonFails")
    assert out["failed"]["said"].startswith("Couldn’t load this season.")
    assert out["failed"]["focus"] == {"text": "Season 2", "shown": True}
    assert out["down"] == {"text": "Try again", "shown": True}
    # Pressed, the row says it is loading and the focus goes back to the season's tab.
    assert out["asking"] == {
        "said": "Loading the episodes…",
        "focus": {"text": "Season 2", "shown": True},
    }
    assert out["loaded"] == ["Episode 1", "Episode 2"] and out["asked"] == 2
    assert out["errors"] == []


@pytest.mark.parametrize("how", ["fail", "ok"])
def test_a_season_answered_twice_keeps_its_episodes_and_the_focus_on_them(how: str) -> None:
    out = _title("lateSeason", how)
    assert out["asked"] == 2
    assert out["eps"] == ["Episode 1", "Episode 2"]
    assert out["focus"]["shown"] and "Episode 2" in out["focus"]["text"]
    assert out["errors"] == []


# Loaded, the focus lands where the row does: on the episode next up (the show plays its E2).
@pytest.mark.parametrize(("how", "lands"), [("ok", "Next upEpisode 2"), ("fail", "Try again")])
def test_a_season_answered_late_after_failing_keeps_the_focus_in_its_row(
    how: str, lands: str
) -> None:
    out = _title("seasonRace", how)
    assert out["retry"] == {"text": "Try again", "shown": True} and out["asked"] == 2
    assert out["after"]["shown"] and lands in out["after"]["text"]
    # Down goes on from the row, not back to the top of the screen.
    assert out["down"]["shown"] and "Ana Lund" in out["down"]["text"]
    assert out["errors"] == []


def test_another_season_is_put_in_place_at_once_not_slid_in_from_where_the_last_one_was() -> None:
    out = _title("seasonStill")
    assert out["slid"] > 0 and out["switched"]
    assert all(m["transition"] == "none" for m in out["switched"]), out["switched"]
    # Its slide is back for the person's next move along the row.
    assert out["transition"] == "" and out["errors"] == []


@pytest.mark.parametrize(("how", "then"), [("back", "Play S1 E2"), ("still", "Try again")])
def test_a_show_plex_does_not_answer_for_offers_try_again_focused_which_reads_it_again(
    how: str, then: str
) -> None:
    out = _title("plexDown", how)
    assert out["buttons"] == ["Try again"] and out["focus"] == {"text": "Try again", "shown": True}
    assert "Plex is not answering" in out["note"]
    assert out["asking"] == "Asking Plex again…" and out["asked"] == 2
    assert out["held"] == {
        "buttons": ["Trying…"],
        "note": "Asking Plex again…",
        "focus": {"text": "Trying…", "shown": True},
    }
    # Back with its seasons, the head moves from the screen's foot to the top, rising into place.
    assert ("is-rise" in out["page"].split()) is (how == "back")
    assert out["after"]["buttons"] == [then] and out["after"]["focus"] == {
        "text": then,
        "shown": True,
    }
    assert out["errors"] == []


@pytest.mark.parametrize(
    ("error", "words"),
    [("gone", "not in the library any more"), ("not_set_up", "Plex isn’t set up yet")],
)
def test_a_show_plex_no_longer_has_or_is_not_set_up_for_says_so_with_no_try_again(
    error: str, words: str
) -> None:
    out = _title("plexRefused", error)
    assert words in out["note"] and "Try again" not in out["buttons"]
    assert out["errors"] == []


@pytest.mark.parametrize(
    ("how", "said"), [("none", "did not answer"), ("started", ""), ("raced", "")]
)
def test_a_play_the_tv_never_starts_says_so_once_its_buttons_are_free_again(how, said) -> None:
    out = _title("playUnstarted", how)
    assert (said in out["said"]) if said else out["said"] == ""
    assert out["plays"] == 2 and out["errors"] == []


@pytest.mark.parametrize(
    ("how", "words"),
    [
        ("502:tmdb_request_failed:tmdb-movie-77", "film database is not answering"),
        ("500::movie-101", "mediaman or Plex is not answering"),
        ("500::tmdb-movie-77", "mediaman or Plex is not answering"),
        ("503:tmdb_not_configured:tmdb-movie-77", "film database is not set up"),
    ],
)
def test_a_title_the_server_cannot_read_says_what_is_not_answering(how: str, words: str) -> None:
    out = _title("troubled", how)
    assert words in out["said"] and out["focus"] == {"text": "Try again", "shown": True}


def test_a_title_with_no_art_stands_in_tinted_by_its_title_as_the_site_does() -> None:
    out = _run("titleNoArt")
    # Harimogu Harry and Har Har Gange take tints 3 and 1 on the site's own cards too.
    assert out["art"] == [True, "3", True]
    # A poster stands in where the art would be, as on Home's hero.
    assert out["poster"] == [True, "3", True]
    assert out["episodes"] == [[True, "3", True]]
    assert out["films"] == [[True, "1", False]]


def test_a_title_with_no_art_shows_its_tint_and_its_stand_in_poster() -> None:
    # The stand-in poster shows only once the art is known to be missing or broken.
    assert style(".tvt-blank", "tv-title.css")["display"] == "none"
    assert style(".tvt-art.is-none ~ .tvt-page .tvt-blank", "tv-title.css")["display"] == "block"
    shade = style(".tvt-art.is-none:after", "tv-title.css")["background"]
    hero = style(".tvh-hero:after", "tv-rows.css")["background"]
    # No darker than Home's hero, whose tint shows through.
    assert shade == hero
