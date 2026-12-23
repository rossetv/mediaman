"""The TV app's title and person screens (static/js/tv/title.js, person.js), run beside the real
tv.js under node against a fake server."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node
from tests.unit.web._css import px, rgb, rules, style, text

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
        ("200", "mediaman took it.", ["Asked for"]),
        ("none", "already on its way", ["Already asked for"]),
        ("409", "asked for already", ["Already asked for"]),
        ("repeat", "asked for already", ["Already asked for"]),
        ("downloading", "downloading already", ["Already downloading"]),
        ("429", "Too many download requests", ["Request"]),
        ("502", "Not asked for: mediaman said no", ["Request"]),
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


def test_a_refusal_the_tvs_own_page_says_is_not_said_again_over_it() -> None:
    for error in ("another_title", "unplayable", "unplayable_dolby_vision_5"):
        assert _title("playRefused", error) == {"plays": 1, "said": "", "errors": []}
    assert "Plex is not answering" in _title("playRefused", "unreachable")["said"]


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
    for dimmed in (".tvt-head > *", ".tvt-who"):
        assert float(style(f".tvt-page.is-deep {dimmed}", "tv-title.css")["opacity"]) <= 0.3
    for head in (".tvt-head", ".tvt-who"):
        # An animation that holds its end would hold the head's opacity at 1 over that rule.
        for media in (None, reduced):
            rise = style(head, "tv-title.css", media)["animation"]
            assert not re.search(r"\b(both|forwards)\b", rise), (head, media, rise)


def test_with_motion_reduced_the_veil_the_dimmed_head_and_the_pictures_change_at_once() -> None:
    reduced = "(prefers-reduced-motion: reduce)"
    pictures = (".tvt-art img", ".tvt-pic img", ".tvt-face img", ".tvt-card:before")
    for jumps in (".tvt-page", ".tvt-veil", ".tvt-head > *", ".tvt-who", *pictures):
        assert style(jumps, "tv-title.css", reduced).get("transition") == "none", jumps


def test_words_that_change_in_place_never_fade_so_a_line_shows_on_every_frame() -> None:
    assert "tvt-say" in style(".tvt-note.is-new", "tv-title.css")["animation"]
    frames = re.findall(r"@(?:-webkit-)?keyframes tvt-say \{(.*)\}", text("tv-title.css"))
    assert frames
    for body in frames:
        assert "opacity" not in body, body


def test_with_motion_reduced_a_dialog_is_whole_from_its_first_frame() -> None:
    reduced = "(prefers-reduced-motion: reduce)"
    assert style(".tvx-dim.is-in", "tv-app.css", reduced)["opacity"] == "1"
    # Leaving, it still fades.
    assert style(".tvx-dim.is-out", "tv-app.css")["opacity"] == "0"
    assert "opacity" not in style(".tvx-dim.is-out", "tv-app.css", reduced)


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


# ── evicted: Download again, followed back to Play ──

# Opens a title over Home beside the real tv.js, as the harness's own title scenarios do, and plays
# one way back through it. Usage: node evicted.js <scenario> [argument]
EVICTED_JS = r"""
'use strict';
const { tv, ready, SCREENS, OK } = require(process.env.TV_HARNESS);
const AGAIN_MS = 5000;
const DOWN = 40;

const film = (step, pct, more) => ({
  ok: true, ref: 'tmdb-movie-77', kind: 'movie', in_library: false, library_ref: null,
  title: 'Lantern', runtime_min: 104, overview: 'Two strangers.', play: null, cast: [],
  backdrop_url: '/api/tv/device/img/1/tmdb-w1280/b.jpg?k=a', seasons: [], more_seasons: [],
  evicted: { season: null, step, pct, request: { url: '/api/media/redownload', body: { title: 'Lantern', tmdb_id: 77 } } },
  evicted_note: step === 'evicted' ? 'Evicted yesterday to make room for Quiet Engines.' : null,
  download: { state: null, tmdb_id: 77, request: { url: '/api/media/redownload', body: { title: 'Lantern', tmdb_id: 77 } } },
  keep_allowed: false, ...more,
});
const back = {
  ok: true, ref: 'movie-201', kind: 'movie', in_library: true, library_ref: 'movie-201', title: 'Lantern',
  runtime_min: 104, play: { label: 'Resume', href: '/watch/play/201?resume=1', minutes_left: 63 },
  backdrop_url: '/api/tv/device/img/1/tmdb-w1280/b.jpg?k=a', cast: [], seasons: [], more_seasons: [], evicted: null,
};
const show = (steps) => ({
  ok: true, ref: 'show-5', kind: 'show', in_library: true, library_ref: 'show-5', title: 'Long Coast', season_count: 3,
  play: { label: 'Play S1 E1', href: '/watch/play/e1?from=x' }, cast: [],
  seasons: [{ number: 1, name: 'Season 1', episode_count: 1, key: 's1', selected: true, in_library: true, status: 'held', askable: false }],
  more_seasons: [2, 3].map((n) => ({ number: n, name: 'Season ' + n, episode_count: 8, key: null, in_library: false, status: 'not_asked', askable: true })),
  episodes: [{ number: 1, title: 'Episode 1', minutes: 45, thumb_url: null, key: 'e1', state: 'none', watched: false }],
  evicted_seasons: [2, 3].map((n) => ({ season: n, step: steps[n - 2], pct: steps[n - 2] === 'downloading' ? 26 : null })),
  evicted_note: ((out) => !out.length ? null : (out.length === 1 ? 'Season ' + out[0] + ' was' : 'Seasons 2–3 were')
    + ' evicted on 21 November to make room.')([2, 3].filter((n) => steps[n - 2] === 'evicted')),
  seasons_request: { url: '/api/search/download', body: { media_type: 'tv', tmdb_id: 55, title: 'Long Coast' } },
  download_again: false,
});

async function titled(ref, data, more) {
  const t = tv({ kept: 'tok', app: { script: SCREENS } });
  t.answers.poll = () => ready({ play: null });
  t.answers['app/home'] = { rows: [] };
  t.run();
  await t.step(50);
  Object.assign(t.answers, more);
  t.answers['app/title/' + ref] = data;
  t.win.TV.screen.push('title', { ref });
  await t.step(400);
  const doc = t.appDoc;
  const top = () => { const s = doc.querySelectorAll('.tv-scr').filter((n) => !/is-out/.test(n.className)); return s[s.length - 1]; };
  t.look = () => ({
    kick: top().querySelector('.tvt-kick').textContent,
    note: top().querySelector('.tvt-note').textContent,
    buttons: top().querySelectorAll('.tvt-btns [data-f]').map((b) => b.textContent),
    focused: (t.win.TV.focus.current() || {}).textContent,
    drained: /\bis-gone\b/.test(top().querySelector('.tvt-art').className) || !!top().querySelector('.tvt-rise'),
    tone: top().querySelector('.tvt-note').className,
    toast: doc.getElementById('tvx-toast').textContent,
  });
  t.fill = () => (top().querySelector('.tvt-fill') || { style: {} }).style.transform;
  t.tabs = () => top().querySelectorAll('.tvt-tab').map((b) => b.textContent);
  t.hit = (text, sel = '[data-f]') => doc.querySelectorAll(sel).filter((n) => n.textContent.indexOf(text) >= 0)[0].click();
  t.bodies = (p) => t.paths(p).map((c) => c.body);
  t.dialog = () => {
    const dim = t.appDoc.querySelector('.tvx-dim:not(.is-out)');
    const dlg = dim && dim.querySelector('.tvx-dlg');
    return dlg && { title: dlg.children[0].textContent, text: dlg.children[1].textContent, focused: t.look().focused };
  };
  // Request pressed, then Request again in the dialog that asks first.
  t.request = async () => {
    t.key(OK);
    await t.step(400);
    t.asked = t.dialog();
    t.key(OK);
    await t.step(50);
  };
  return t;
}

const scenarios = {
  // Opened by its old library address, which answers only where the film is now.
  async film() {
    const t = await titled('movie-101', { ok: true, library_ref: 'tmdb-movie-77' }, { 'app/title/tmdb-movie-77': film('evicted', null) });
    const out = { evicted: t.look() };
    t.answers['app/redownload'] = { ok: true };
    t.key(OK);
    await t.step(400);
    out.dialog = t.dialog();
    out.early = t.paths('app/redownload').length;
    t.key(OK);
    await t.step(50);
    out.pressed = t.look();
    await t.step(50);
    out.sent = { again: t.bodies('app/redownload'), request: t.paths('app/request').length, toast: t.look().toast };
    t.answers['app/title/tmdb-movie-77'] = film('downloading', 40);
    await t.step(AGAIN_MS + 50);
    out.downloading = { ...t.look(), fill: t.fill() };
    t.answers['app/title/tmdb-movie-77'] = film('arriving', null);
    await t.step(AGAIN_MS + 50);
    out.arriving = t.look();
    t.answers['app/title/tmdb-movie-77'] = { ...film('ready', null), library_ref: 'movie-201' };
    t.answers['app/title/movie-201'] = back;
    await t.step(AGAIN_MS + 50);
    out.back = t.look();
    const reads = t.paths('app/title/movie-201').length;
    await t.step(3 * AGAIN_MS);
    out.readsAfter = t.paths('app/title/movie-201').length - reads;
    out.errors = t.errors;
    return out;
  },
  async refused(how) {
    const t = await titled('tmdb-movie-77', film('evicted', null));
    t.answers['app/redownload'] = how === 'offline' ? [502, null] : [403, { ok: false, error: 'admins_only', message: 'Only an admin can bring this back.' }];
    await t.request();
    await t.step(50);
    const out = t.look();
    await t.step(AGAIN_MS * 2);
    return { ...out, reads: t.paths('app/title/tmdb-movie-77').length, errors: t.errors };
  },
  // Opened while it is on its way: followed from the start, the first read of it in place.
  async opened() {
    const t = await titled('tmdb-movie-77', film('queued', null));
    const out = { queued: t.look() };
    t.answers['app/title/tmdb-movie-77'] = film('downloading', 7);
    await t.step(AGAIN_MS + 50);
    return { ...out, later: t.look(), errors: t.errors };
  },
  // With a cast, and a place kept for the person: the focus waits on the first face while it comes
  // back, and goes to Resume once it is here.
  async cast() {
    const faces = [{ person_id: 7, name: 'Petra Lund', character: 'Juniper' }, { person_id: 8, name: 'Ansel Reed', character: 'The Stranger' }];
    const kept = (step, pct) => film(step, pct, { cast: faces, evicted: { ...film(step, pct).evicted, kept_place: 2460 } });
    const t = await titled('tmdb-movie-77', kept('evicted', null));
    const out = { evicted: t.look() };
    t.answers['app/redownload'] = { ok: true };
    await t.request();
    out.pressed = t.look();
    await t.step(50);
    t.answers['app/title/tmdb-movie-77'] = kept('downloading', 29);
    await t.step(AGAIN_MS + 50);
    out.downloading = t.look();
    t.answers['app/title/tmdb-movie-77'] = { ...kept('ready', null), library_ref: 'movie-201' };
    t.answers['app/title/movie-201'] = { ...back, cast: faces };
    await t.step(AGAIN_MS + 50);
    out.back = t.look();
    out.errors = t.errors;
    return out;
  },
  // Plex lists the film again before the scan gives the person's place back: its Play has no resume.
  async placeKept() {
    const kept = (step, pct) => film(step, pct, { evicted: { ...film(step, pct).evicted, kept_place: 2460 } });
    const t = await titled('tmdb-movie-77', kept('evicted', null));
    t.answers['app/redownload'] = { ok: true };
    await t.request();
    await t.step(50);
    t.answers['app/title/tmdb-movie-77'] = kept('downloading', 29);
    await t.step(AGAIN_MS + 50);
    t.answers['app/title/tmdb-movie-77'] = { ...kept('ready', null), library_ref: 'movie-201' };
    t.answers['app/title/movie-201'] = { ...back, play: { label: 'Play', href: '/watch/play/201' } };
    await t.step(AGAIN_MS + 50);
    const out = { back: t.look() };
    for (const at of [0, 100, 400, 2500]) { await t.step(at ? 100 : 0); out['toast' + at] = t.look().toast; }
    t.answers.play = { ok: true, id: 1 };
    t.hit('Resume');
    await t.step(20);
    await t.step(9000);
    t.hit('Start over');
    await t.step(20);
    out.plays = t.bodies('play');
    out.errors = t.errors;
    return out;
  },
  // Back in the library before it is indexed, so it is read again: the answer that follows says plain Play.
  async placeDropped() {
    const kept = (step, pct) => film(step, pct, { evicted: { ...film(step, pct).evicted, kept_place: 2460 } });
    const plain = { play: { label: 'Play', href: '/watch/play/201' } };
    const t = await titled('tmdb-movie-77', kept('evicted', null));
    t.answers['app/redownload'] = { ok: true };
    await t.request();
    await t.step(50);
    t.answers['app/title/tmdb-movie-77'] = { ...kept('ready', null), library_ref: 'movie-201' };
    t.answers['app/title/movie-201'] = { ...back, ...plain, library_ref: '', download: { state: 'in_library' } };
    await t.step(AGAIN_MS + 50);
    const out = { back: t.look().buttons };
    t.answers['app/title/movie-201'] = { ...back, ...plain };
    await t.step(AGAIN_MS + 50);
    out.later = t.look().buttons;
    out.errors = t.errors;
    return out;
  },
  // Opened after it is back, before the scan gives the place back: the server says where it was left.
  async freshKept() {
    const t = await titled('movie-201', { ...back, play: { label: 'Play', href: '/watch/play/201' }, kept_place: 2460 });
    const out = { look: t.look() };
    t.answers.play = { ok: true, id: 1 };
    t.hit('Resume');
    await t.step(20);
    out.plays = t.bodies('play');
    out.errors = t.errors;
    return out;
  },
  // A season back before the scan gives the place back: the server says where each was left.
  async showKept() {
    const data = show(['ready', 'ready']);
    data.play = { label: 'Resume S1 · E1', href: '/watch/play/e1?resume=1', kept_place: 900 };
    data.episodes = [{ number: 1, title: 'Episode 1', minutes: 45, thumb_url: null, key: 'e1', state: 'in_progress', minutes_left: 30, kept_place: 900, watched: false }];
    const t = await titled('show-5', data);
    t.answers.play = { ok: true, id: 1 };
    t.hit('Resume');
    await t.step(9000);
    t.hit('E1 · 30 min left');
    await t.step(20);
    return { plays: t.bodies('play'), errors: t.errors };
  },
  async castUnderAButton() {
    const faces = [{ person_id: 7, name: 'Petra Lund', character: 'Juniper' }, { person_id: 8, name: 'Ansel Reed', character: 'The Stranger' }];
    const t = await titled('tmdb-movie-77', film('evicted', null, { cast: faces }));
    const top = t.appDoc.querySelectorAll('.tv-scr').filter((n) => !/is-out/.test(n.className)).pop();
    top.querySelector('.tvt-btns [data-f]').box = { left: 96, top: 580, width: 392, height: 84 };
    top.querySelectorAll('.is-cast [data-f]').forEach((n, i) => { n.box = { left: 100 + i * 206, top: 760, width: 140, height: 200 }; });
    t.key(DOWN);
    await t.step(50);
    return { focused: t.look().focused, errors: t.errors };
  },
  // The returned row is saved but the library index is not rebuilt yet: no way back left to
  // show, and no Play either, so the screen keeps reading until the film is in the library.
  async indexing() {
    const t = await titled('tmdb-movie-77', film('arriving', null));
    const late = { ...film('ready', null), evicted: null, download: { state: 'in_library', tmdb_id: 77 } };
    t.answers['app/title/tmdb-movie-77'] = late;
    await t.step(AGAIN_MS + 50);
    const out = { waiting: t.look() };
    await t.step(AGAIN_MS + 50);
    out.reads = t.paths('app/title/tmdb-movie-77').length;
    t.answers['app/title/tmdb-movie-77'] = { ...late, in_library: true, library_ref: 'movie-201' };
    t.answers['app/title/movie-201'] = back;
    await t.step(AGAIN_MS + 50);
    out.back = t.look();
    const reads = t.paths('app/title/movie-201').length + t.paths('app/title/tmdb-movie-77').length;
    await t.step(3 * AGAIN_MS);
    out.readsAfter = t.paths('app/title/movie-201').length + t.paths('app/title/tmdb-movie-77').length - reads;
    out.errors = t.errors;
    return out;
  },
  async show() {
    const t = await titled('show-5', show(['evicted', 'evicted']));
    const out = { before: { ...t.look(), tabs: t.tabs() } };
    t.hit('Download seasons');
    await t.step(50);
    const dlg = t.appDoc.querySelector('.tvx-dim:not(.is-out)');
    out.picker = { title: dlg.querySelector('.tvt-pick').firstChild.textContent, text: dlg.querySelector('.tvt-pick').children[1].textContent, chips: dlg.querySelectorAll('.tvt-chip').map((c) => c.textContent), focused: t.look().focused };
    t.hit('Season 3', '.tvt-chip');
    out.one = t.look().focused;
    t.answers['app/request'] = { ok: true, outcome: 'queued' };
    t.key(OK);
    await t.step(400);
    out.asked = { ...t.look(), tabs: t.tabs(), bodies: t.bodies('app/request') };
    t.answers['app/title/show-5'] = show(['downloading', 'evicted']);
    await t.step(AGAIN_MS + 50);
    out.downloading = { ...t.look(), tabs: t.tabs() };
    t.answers['app/title/show-5'] = show(['ready', 'evicted']);
    await t.step(AGAIN_MS + 50);
    out.ready = { ...t.look(), tabs: t.tabs() };
    out.errors = t.errors;
    return out;
  },
  // Season 2 evicted, season 3 never had: one button, one picker, one request for both.
  async mixed() {
    const data = show(['evicted', 'evicted']);
    data.evicted_seasons = data.evicted_seasons.slice(0, 1);
    data.evicted_note = 'Season 2 was evicted on 21 November to make room.';
    const t = await titled('show-5', data);
    const out = { buttons: t.look().buttons };
    t.hit('Download seasons');
    await t.step(50);
    const dlg = t.appDoc.querySelector('.tvx-dim:not(.is-out)');
    out.chips = dlg.querySelectorAll('.tvt-chip').map((c) => c.textContent);
    out.focused = t.look().focused;
    t.answers['app/request'] = { ok: true, outcome: 'queued' };
    t.key(OK);
    await t.step(400);
    out.bodies = t.bodies('app/request');
    out.errors = t.errors;
    return out;
  },
  // Seasons on their way back that the library holds again: the server lists them no more as
  // evicted, only as the show's seasons. `how`: one season, two, or one of two from a show that
  // had nothing in the library, opened by its TMDB address.
  async showBack(how) {
    const ep = (n, more) => ({ number: n, title: 'Episode ' + n, minutes: 45, thumb_url: null, key: 'e2' + n, state: 'none', watched: false, ...more });
    const held = (on, gone, ref = 'show-5') => ({
      ok: true, ref, kind: 'show', in_library: true, library_ref: ref, title: 'Long Coast', season_count: 3, cast: [],
      play: { label: 'Play S1 E1', href: '/watch/play/e1?from=x' },
      seasons: on.map((n) => ({ number: n, name: 'Season ' + n, episode_count: 8, key: 's' + n, selected: n === on[0], in_library: true, status: 'held', askable: false })),
      more_seasons: [1, 2, 3].filter((n) => !on.includes(n)).map((n) => ({ number: n, name: 'Season ' + n, episode_count: 8, key: null, in_library: false, status: 'not_asked', askable: true })),
      episodes: [{ number: 1, title: 'Episode 1', minutes: 45, thumb_url: null, key: 'e1', state: 'none', watched: false }],
      evicted_seasons: Object.keys(gone).map((n) => ({ season: Number(n), step: gone[n], pct: gone[n] === 'downloading' ? 40 : null })),
      seasons_request: { url: '/api/search/download', body: { media_type: 'tv', tmdb_id: 55, title: 'Long Coast' } },
      download_again: false,
    });
    const listed = (gone, more) => ({
      ...held([], gone, 'tmdb-tv-55'), in_library: false, library_ref: null, play: null, seasons: [], episodes: [],
      more_seasons: [1, 2].map((n) => ({ number: n, name: 'Season ' + n, episode_count: 8, key: null, in_library: false, status: null })),
      download: { state: null, tmdb_id: 55 }, download_again: true, ...more,
    });
    const season = { ok: true, episodes: [ep(1), ep(2), ep(3, { state: 'in_progress', minutes_left: 13, progress_pct: 70, kept_place: 1920 }), ep(4)] };
    let t;
    if (how === 'oneOfTwo') {
      t = await titled('tmdb-tv-55', listed({ 1: 'queued', 2: 'evicted' }));
      t.answers['app/title/tmdb-tv-55'] = listed({ 2: 'evicted' }, { library_ref: 'show-9' });
      // Its one season is the one the answer gives the episodes of.
      t.answers['app/title/show-9'] = { ...held([1], { 2: 'evicted' }, 'show-9'), episodes: season.episodes };
    } else {
      const two = how === 'two';
      t = await titled('show-5', held(two ? [1] : [1, 3], two ? { 2: 'queued', 3: 'queued' } : { 2: 'queued' }));
      t.answers['app/title/show-5'] = held(two ? [1] : [1, 3], two ? { 2: 'downloading', 3: 'queued' } : { 2: 'downloading' });
      await t.step(AGAIN_MS + 50);
      t.answers['app/title/show-5'] = held([1, 2, 3], {});
      t.answers['app/title/show-5/season/2'] = season;
    }
    await t.step(AGAIN_MS + 50);
    await t.step(400);
    const top = t.appDoc.querySelectorAll('.tv-scr').filter((n) => !/is-out/.test(n.className)).pop();
    const out = {
      ...t.look(), tabs: t.tabs(),
      on: top.querySelectorAll('.tvt-tab.is-on').map((b) => b.textContent),
      heading: top.querySelector('.is-eps .tvt-h').textContent,
      episodes: top.querySelectorAll('.is-eps .tvt-card').map((c) => c.textContent),
    };
    const titleReads = () => ['show-5', 'show-9', 'tmdb-tv-55'].reduce((n, ref) => n + t.paths('app/title/' + ref).length, 0);
    const reads = titleReads();
    await t.step(3 * AGAIN_MS);
    out.readsAfter = titleReads() - reads;
    t.answers.play = { ok: true, id: 1 };
    const kept = top.querySelectorAll('.is-eps .tvt-card').filter((c) => c.textContent.indexOf('E3 · 13 min left') >= 0)[0];
    if (kept) kept.click();
    await t.step(20);
    out.plays = t.bodies('play');
    out.errors = t.errors;
    return out;
  },
  // Without the TMDB id a request needs there is nothing Download again could ask for.
  async showNoId() {
    const data = show(['evicted', 'evicted']);
    data.seasons_request = { url: '/api/search/download', body: { media_type: 'tv', title: 'Long Coast' } };
    const t = await titled('show-5', data);
    return { ...t.look(), errors: t.errors };
  },
};

scenarios[process.argv[2]](...process.argv.slice(3)).then((out) => process.stdout.write(JSON.stringify(out)),
  (e) => { console.error(e); process.exit(1); });
"""


@pytest.fixture(scope="module")
def evicted(tmp_path_factory):
    script = tmp_path_factory.mktemp("tv") / "evicted.js"
    script.write_text(EVICTED_JS)

    def run(scenario: str, arg: str | None = None):
        args = (scenario,) + ((arg,) if arg is not None else ())
        result = run_node(
            script,
            *args,
            env={"TV_HARNESS": str(HARNESS.resolve())},
            node_args=("--expose-internals",),
            timeout=60,
        )
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    return run


def test_an_evicted_film_comes_back_by_one_press_queued_at_once_then_followed_to_resume(
    evicted,
) -> None:
    out = evicted("film")
    # It reads as any film not on disk, in full colour, with one quiet line of when and why.
    assert out["evicted"]["kick"] == "Film · Not in your library"
    assert not out["evicted"]["drained"]
    assert out["evicted"]["note"] == "Evicted yesterday to make room for Quiet Engines."
    assert out["evicted"]["tone"] == "tvt-note is-quiet"
    assert out["evicted"]["buttons"] == ["Request"]
    assert out["evicted"]["focused"] == "Request"
    # Asked first, as any film is, and nothing sent till the dialog says so.
    assert out["dialog"] == {
        "title": "Request Lantern?",
        "text": "mediaman looks for a copy. It shows in Downloads on Home.",
        "focused": "Request",
    }
    assert out["early"] == 0
    # Queued at once, where the button was, with the focus on it.
    assert out["pressed"]["buttons"] == ["Queued"] and out["pressed"]["focused"] == "Queued"
    # A film comes back by Re-download, which anyone may ask for, never by a new request.
    assert out["sent"]["again"] == [{"title": "Lantern", "tmdb_id": 77}]
    assert out["sent"]["request"] == 0
    assert out["sent"]["toast"] == ""
    down = out["downloading"]
    assert down["buttons"] == ["Downloading 40%"] and down["focused"] == "Downloading 40%"
    assert "scaleX(0.4)" in down["fill"] and down["kick"] == "Film · Not in your library"
    # The file is downloaded but Plex does not list it yet: still on its way, never Ready or Play.
    assert (
        out["arriving"]["buttons"] == ["Almost ready"]
        and out["arriving"]["kick"] == "Film · Not in your library"
    )
    assert "is ready to watch" not in out["arriving"]["toast"]
    # Plex has it: Resume and Start over, the place it was left said, the colour whole.
    came = out["back"]
    assert came["buttons"][0].startswith("Resume") and came["buttons"][1] == "Start over"
    assert came["focused"].startswith("Resume") and not came["drained"]
    assert came["note"] == "Ready. You were 41 minutes in."
    assert out["readsAfter"] == 0 and out["errors"] == []


def test_a_film_in_the_library_without_its_index_yet_is_read_again_until_play_shows(
    evicted,
) -> None:
    out = evicted("indexing")
    assert out["reads"] >= 3
    assert out["back"]["buttons"][0].startswith("Resume") and out["errors"] == []
    assert out["readsAfter"] == 0


@pytest.mark.parametrize(
    ("how", "said"),
    [("refused", "Only an admin can bring this back."), ("offline", "not answering")],
)
def test_a_download_again_refused_turns_back_into_its_button_and_says_why(
    evicted, how: str, said: str
) -> None:
    out = evicted("refused", how)
    assert out["buttons"] == ["Request"] and out["focused"] == "Request"
    assert said in out["toast"] and out["kick"] == "Film · Not in your library"
    # Nothing is on its way, so nothing is read again.
    assert out["reads"] == 1 and out["errors"] == []


def test_a_shows_evicted_seasons_come_back_by_the_picker_one_season_alone(evicted) -> None:
    out = evicted("show")
    before = out["before"]
    assert before["kick"] == "Show"
    assert before["tabs"] == ["Season 1", "Season 2", "Season 3"]
    assert before["buttons"] == ["Play S1 E1", "Download seasons"]
    assert before["note"] == "Seasons 2–3 were evicted on 21 November to make room."
    picker = out["picker"]
    # Worded as the picker of any seasons to ask for.
    assert picker["title"] == "Download seasons"
    assert picker["text"] == "Choose the seasons to ask for."
    assert picker["chips"] == ["Season 2", "Season 3"]
    assert picker["focused"] == "Ask for 2 seasons"
    assert out["one"] == "Ask for 1 season"
    asked = out["asked"]
    # Watched for again as well as searched for, as it was before it was evicted.
    assert asked["bodies"] == [
        {
            "media_type": "tv",
            "tmdb_id": 55,
            "title": "Long Coast",
            "search_seasons": [2],
            "monitored_seasons": [2],
        }
    ]
    assert asked["buttons"] == ["Play S1 E1", "Queued"]
    assert asked["tabs"][1:] == ["Season 2 · Queued", "Season 3"]
    assert out["downloading"]["buttons"] == ["Play S1 E1", "Downloading 26%"]
    assert out["downloading"]["tabs"][1] == "Season 2 · Downloading"
    ready = out["ready"]
    assert ready["tabs"][1:] == ["Season 2", "Season 3"]
    assert ready["buttons"] == ["Play S1 E1", "Download seasons"]
    assert ready["kick"] == "Show" and ready["toast"] == ""
    assert ready["note"] == "Season 2 is ready."
    assert out["errors"] == []


def test_a_show_with_a_season_evicted_and_one_never_had_asks_for_both_through_one_picker(
    evicted,
) -> None:
    out = evicted("mixed")
    assert out["buttons"] == ["Play S1 E1", "Download seasons"]
    assert out["chips"] == ["Season 2", "Season 3"]
    assert out["focused"] == "Ask for 2 seasons"
    assert out["bodies"] == [
        {
            "media_type": "tv",
            "tmdb_id": 55,
            "title": "Long Coast",
            "search_seasons": [2, 3],
            "monitored_seasons": [2, 3],
        }
    ]
    assert out["errors"] == []


@pytest.mark.parametrize(
    ("how", "note", "season", "tabs"),
    [
        ("one", "Season 2 is ready.", "Season 2", ["Season 1", "Season 2", "Season 3"]),
        ("two", "Seasons 2 and 3 are ready.", "Season 2", ["Season 1", "Season 2", "Season 3"]),
        ("oneOfTwo", "Season 1 is ready.", "Season 1", ["Season 1", "Season 2"]),
    ],
)
def test_seasons_back_in_the_library_are_said_ready_and_open_on_the_first_with_its_place(
    evicted, how: str, note: str, season: str, tabs: list[str]
) -> None:
    out = evicted("showBack", how)
    assert out["note"] == note and out["tabs"] == tabs
    # The season back is chosen and focused, its episodes under it.
    assert out["focused"] == season and out["on"] == [season]
    assert out["heading"].startswith(season)
    # Where the person left an episode of it is offered, and played from there.
    assert any("E3 · 13 min left" in e for e in out["episodes"])
    assert [p["position_s"] for p in out["plays"]] == [1920]
    # Back, it is read again no more, unless a season is still on its way.
    assert out["readsAfter"] == 0 and out["errors"] == []


def test_evicted_seasons_with_nothing_to_ask_for_draw_no_download_again(evicted) -> None:
    out = evicted("showNoId")
    assert out["buttons"] == ["Play S1 E1"]
    assert out["errors"] == []


def test_a_film_opened_on_its_way_back_is_followed_from_the_start(evicted) -> None:
    out = evicted("opened")
    assert out["queued"]["buttons"] == ["Queued"] and out["queued"]["focused"] == "Queued"
    assert (
        out["later"]["buttons"] == ["Downloading 7%"]
        and out["later"]["focused"] == "Downloading 7%"
    )
    assert out["errors"] == []


def test_a_film_on_its_way_back_waits_on_its_cast_and_says_the_place_is_kept(evicted) -> None:
    out = evicted("cast")
    assert out["evicted"]["focused"] == "Request"
    assert "place is kept" not in out["evicted"]["note"]
    # Nothing to press while it comes back: the first face of the cast holds the focus.
    assert out["pressed"]["buttons"] == ["Queued"]
    assert "Petra Lund" in out["pressed"]["focused"]
    assert out["pressed"]["note"].startswith("Your place is kept.")
    assert out["downloading"]["buttons"] == ["Downloading 29%"]
    assert "Petra Lund" in out["downloading"]["focused"]
    assert out["downloading"]["note"].startswith("Your place is kept.")
    assert out["back"]["focused"].startswith("Resume")
    assert out["errors"] == []


def test_a_film_back_before_its_place_is_restored_still_resumes_where_it_was_left(
    evicted,
) -> None:
    out = evicted("placeKept")
    came = out["back"]
    assert came["note"] == "Ready. You were 41 minutes in."
    assert came["buttons"][0].startswith("Resume") and "1 h 3 min left" in came["buttons"][0]
    assert came["buttons"][1] == "Start over"
    # The screen says it is ready: no toast says it again.
    assert [out[f"toast{at}"] for at in (0, 100, 400, 2500)] == [""] * 4
    assert out["plays"] == [
        {"rating_key": "201", "position_s": 2460, "confirm": False},
        {"rating_key": "201", "position_s": 0, "confirm": False},
    ]
    assert out["errors"] == []


def test_a_film_whose_place_is_gone_by_the_next_answer_plays_from_the_start(evicted) -> None:
    out = evicted("placeDropped")
    assert out["back"][0].startswith("Resume")
    assert out["later"][0].startswith("Play") and "Start over" not in out["later"]
    assert out["errors"] == []


def test_a_film_opened_back_before_its_place_is_restored_resumes_where_the_server_says(
    evicted,
) -> None:
    out = evicted("freshKept")
    assert (
        out["look"]["buttons"][0].startswith("Resume") and out["look"]["buttons"][1] == "Start over"
    )
    assert out["plays"] == [{"rating_key": "201", "position_s": 2460, "confirm": False}]
    assert out["errors"] == []


def test_a_season_back_before_its_place_is_restored_resumes_its_episode_where_it_was_left(
    evicted,
) -> None:
    out = evicted("showKept")
    assert [p["position_s"] for p in out["plays"]] == [900, 900]
    assert out["errors"] == []


def test_down_from_a_lone_button_lands_on_the_first_face_of_the_cast(evicted) -> None:
    out = evicted("castUnderAButton")
    assert "Petra Lund" in out["focused"] and out["errors"] == []


@pytest.mark.parametrize(
    ("step", "state", "said"),
    [
        ("waiting_for_space", "Waiting for space", "carries on by itself once there is room"),
        ("needs_attention", "Needs attention", "An admin has to sort it out"),
        ("searching", "Looking for a copy", "Looking for a copy of Glass Orchard"),
    ],
)
def test_an_evicted_film_held_on_its_way_back_says_what_holds_it(
    step: str, state: str, said: str
) -> None:
    out = _title("evicted", step)
    assert (out["state"], out["errors"]) == ([state], [])
    assert said in out["said"]


def test_a_show_on_its_way_back_says_its_state_once() -> None:
    out = _title("evictedShow")
    assert (out["state"], out["errors"]) == (["Looking for a copy"], [])
