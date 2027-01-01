"""The home's AI picks and Trending in Watch next, its library row and Keep from Leaving soon, run
under node against a fake DOM."""

from __future__ import annotations

import json
import re
from functools import partial
from pathlib import Path

import jinja2

from tests.helpers.node_batch import run_harness

STATIC = Path(__file__).parents[3] / "src" / "mediaman" / "web" / "static"
HARNESS = Path(__file__).parent / "js" / "watch_browse_harness.js"


_run = partial(run_harness, HARNESS)


def test_trending_cards_carry_their_badges_and_drop_a_bad_ref() -> None:
    out = _run("trendingCards")
    assert out["refs"] == ["movie-11", "tmdb-movie-2", "tmdb-tv-3", "tmdb-movie-4", "tmdb-movie-5"]
    assert out["badges"] == ["Ready", "Waiting its turn", "Downloading 42%", None]


def test_cards_open_by_title_ref_keep_a_link_and_say_their_kind() -> None:
    out = _run("trendingCards")
    assert out["hrefs"][0] == "/watch/movie/11"
    assert out["hrefs"][1] == "/movie/title-tmdb-movie-2-2024-tmdb2"
    kinds = dict(out["kinds"])
    assert (kinds["tmdb-tv-3"], kinds["tmdb-movie-2"]) == ("show", "movie")


def test_a_title_from_the_server_is_text_never_markup() -> None:
    assert _run("trendingCards")["hostileTitle"] == 0


def test_new_in_the_library_asks_for_its_later_pages_as_the_home_s_row() -> None:
    assert _run("newRow") == ["GET /api/watch/library/recent/row?after=p2&home=1"]


def test_the_later_pages_of_new_in_the_library_say_what_stands_at_the_top() -> None:
    out = _run("newRowSaysItsTop")
    path = "GET /api/watch/library/recent/row?after=p2&home=1"
    # Only the address asked is looked at.
    assert out == {
        "justAdded": [path + "&arrived=movie-7&arrived=movie-9"],
        "dismissed": [path + "&up_next=movie-7"],
        "none": [path],
    }


def test_see_all_of_new_in_the_library_reads_the_full_page_from_its_first_cards() -> None:
    assert _run("libraryGrids") == {
        "start": [0, ""],
        "first": ["movie-1", "movie-2", "movie-3"],
        "later": 9,
        "az": "z",
    }


def test_see_all_opens_with_the_first_page_read_as_it_was_pressed() -> None:
    assert _run("libraryGridAhead")["inHand"] == {
        "early": 0,
        "reads": 1,
        "refs": ["movie-1", "movie-2"],
        "next": "k",
        "total": 9,
        "later": 1,
    }


def test_see_all_reads_its_own_first_page_when_none_is_in_hand_or_a_title_changed() -> None:
    out = _run("libraryGridAhead")
    for case in ("notCome", "changed"):
        assert (out[case]["refs"], out[case]["next"]) == ([], ""), case
        # The header's count and its sort button stand from the start: the row says how many.
        assert out[case]["total"] == 9, case


def test_no_card_says_when_its_title_leaves_or_offers_a_keep() -> None:
    assert _run("leavingCards") == [[[None, None, 0], [None, None, 0]]] * 2


def test_a_title_change_updates_the_badge_on_its_cards() -> None:
    out = _run("titleChanged")
    assert out == {
        "queued": "Waiting its turn",
        "says": "Not found yet",
        "downloading": "Downloading 42%",
        "importing": "Almost ready",
        "inLibrary": "Ready",
    }


def test_a_title_change_reaches_the_pick_of_the_same_title_kind_and_year() -> None:
    out = _run("titleChangedOnAnotherRef")
    assert out["queued"] == ["Waiting its turn", "Waiting its turn", None, None]
    assert out["downloading"] == ["Downloading 42%", "Downloading 42%", None, None]


def test_a_title_change_reaches_no_card_of_a_namesake_with_another_id() -> None:
    assert _run("titleChangedOfANamesake") == [None, None, "Waiting its turn", None]


def test_titles_that_could_not_be_had_come_with_try_again_and_take_the_focus() -> None:
    out = _run("failedThenTriedAgain")
    assert out["trending"] == {"said": "Couldn’t load titles.", "left": 0, "focus": "movie-11"}
    assert out["ai"] == {"said": "Couldn’t load your picks.", "left": 0, "focus": "rec-7"}


def test_only_an_admin_is_told_that_recommendations_are_switched_off() -> None:
    out = _run("recsOff")
    told = "Recommendations are switched off. Turn them on in Settings"
    for name in ("admin", "adminNoTmdb"):
        assert out[name] == {"said": told, "link": "/settings/ai", "tools": 0}
    for name in ("viewer", "viewerNoTmdb"):
        assert out[name] == {"said": "", "link": None, "tools": 0}


def test_under_another_choice_the_line_says_only_what_must_be_known_or_acted_on() -> None:
    out = _run("lineByChoice")

    def said(ai: str, other: str) -> dict[str, str]:
        return {"ai": ai, "all": other, "movie": other, "tv": other, "trending": other}

    assert out["plays"] == said("From your plays.", "")
    assert out["off"] == said(
        "From your plays. New picks on request are turned off.",
        "New picks on request are turned off.",
    )
    paused = "New picks are paused until 1 January."
    assert out["paused"] == said(paused, paused)
    assert out["noKeyViewer"] == said("From your plays.", "")
    key = "New ones need an OpenAI key, set in Settings."
    assert out["noKeyAdmin"] == said(key, key)
    busy = "Making your picks. It can take a minute or two."
    assert out["busy"] == said(busy, busy)


def test_see_all_counts_every_pick_and_stands_only_under_ai_picks_and_trending() -> None:
    assert _run("seeAll") == {
        "ai": ["Best fits and all 41 picks", "/?all=recommended", "recommended"],
        "all": None,
        "trending": ["See all", "/?all=trending", "trending"],
        "none": None,
    }


def test_no_picks_is_said_once_and_points_to_the_check_in_that_makes_them() -> None:
    out = _run("noPicks")
    plays = "No picks yet. Play a few titles and your own start here."
    # The titles' place says it, and the line over it has nothing to add.
    assert out["viewer"] == [plays, "", None, []]
    assert out["admin"] == [plays, "", None, []]
    told = "No picks yet. Tell mediaman what you like, and your own start here."
    assert out["checkin"] == [told, "", "Get to know you", [{"from": "invite", "opener": True}]]
    # Where picks cannot be made, no check-in is offered for them; an admin's line says why.
    nokey = "No picks yet. Play a few titles, or tell mediaman what you like."
    assert out["noKey"][0] == nokey
    assert "OpenAI key" in out["noKey"][1]
    assert out["noKey"][2] is None


def test_recommended_opened_with_no_picks_says_what_the_home_row_says() -> None:
    out = _run("gridNoPicks")
    played = "Play a few titles, or tell mediaman what you like."
    told = "Tell mediaman what you like, and your own start here."
    # Where no check-in is offered, What you like is, as beside the home row's words.
    assert out["noTaste"] == ["No picks yet", played, None, []]
    assert out["noKey"] == [
        "No picks yet",
        played,
        "What you like",
        [{"from": "link", "opener": True}],
    ]
    assert out["few"] == [
        "No picks yet",
        told,
        "Get to know you",
        [{"from": "invite", "opener": True}],
    ]
    assert out["invited"] == [
        "No picks yet",
        played,
        "Get to know you",
        [{"from": "invite", "opener": True}],
    ]


def test_someone_not_known_yet_is_invited_to_check_in_and_the_strip_goes_once_seen() -> None:
    out = _run("invite")
    assert out["invitation"] is True
    assert out["words"] == [
        "Let mediaman get to know you",
        "A few quick cards, about a minute. Your own picks start here, from what you say.",
        "Get started",
        "Not now",
    ]
    assert out["opened"] == [{"from": "invite", "opener": True}]
    # With picks of their own already, a strip over the titles, not a card among them.
    assert (out["card"], out["strip"], out["stripAfterSeen"]) == (0, 1, 0)
    assert out["learningSays"] == [
        "mediaman is still getting to know you. A few quick cards, about a minute, and your picks fit better.",
        "Get to know you",
        "Not now",
        "wn__invite",
    ]
    # Never without the check-in to open, nor without the server's word.
    assert (out["withoutTaste"], out["withoutInvite"]) == (False, False)


def test_not_now_puts_the_invitation_aside_on_the_server_and_says_there_are_no_picks() -> None:
    out = _run("inviteLater")
    ok = out["ok"]
    assert ok["label"] == "Not now"
    assert (ok["put"], ok["bodies"]) == (["PUT /api/account/taste/invite"], [{"did": "later"}])
    assert (ok["invitation"], ok["focus"], ok["opened"]) == (0, "fpill on", 0)
    assert ok["note"] == "No picks yet. Tell mediaman what you like, and your own start here."
    refused = out["refused"]
    assert (refused["invitation"], refused["toasts"]) == (1, ["error"])


def test_the_strip_says_what_moved_and_its_x_puts_it_aside_on_the_server() -> None:
    out = _run("strips")
    moved = out["moved"]
    assert moved["says"] == [
        "Your taste moved this week. Grounded space science fiction is up to 22%."
        " Broad silly comedy is new.",
        "Check in",
    ]
    assert moved["opened"] == [{"from": "invite", "opener": True}]
    # Put aside: the portrait as it is now is seen, so neither the strip nor the dot comes back.
    assert (moved["put"], moved["bodies"]) == (
        ["PUT /api/account/taste/seen"],
        [{"made_at": "2026-11-20T03:00:00+00:00"}],
    )
    assert moved["gone"] is True
    # Nothing of note moved, or the portrait did not load: the strip still says it moved.
    assert out["still"]["says"][0] == "Your taste moved this week. See how mediaman sees you now."
    assert out["unread"]["says"][0] == out["still"]["says"][0]
    assert (out["unread"]["put"], out["unread"]["gone"]) == ([], True)
    learning = out["learning"]
    assert (learning["put"], learning["bodies"], learning["gone"]) == (
        ["PUT /api/account/taste/invite"],
        [{"did": "later"}],
        True,
    )


def test_answers_from_the_invitation_show_picks_being_made_until_they_come() -> None:
    out = _run("making")
    comes = out["comes"]
    assert (comes["invitation"], comes["working"]) == (0, True)
    assert comes["says"] == "Making your picks. It can take a minute or two."
    assert (comes["after"], comes["still"]) == (2, False)
    assert comes["asked"] == 3
    # Asked again soon, then less often: never a tight loop, and not for ever.
    never = out["never"]
    waits = never["waits"]
    assert waits[0] <= 5000
    assert waits == sorted(waits)
    assert sum(waits) <= 10 * 60 * 1000
    assert never["asked"] == len(waits)
    assert never["still"] is False


def test_answers_whose_picks_were_held_say_where_they_stand_in_the_invitation_s_place() -> None:
    out = _run("heldAnswers")
    tomorrow = (
        "No picks yet. Your answers are kept. New picks can be made for you tomorrow at 09:00."
    )
    assert (out["invitation"], out["says"], out["offers"]) == (0, tomorrow, [])
    # Each later visit: no invitation and no strip, and the day said as people say it.
    assert out["tomorrow"] == [0, tomorrow]
    assert out["today"] == [
        0,
        "No picks yet. Your answers are kept. New picks can be made for you today at 23:59.",
    ]
    assert out["later"][0] == 0
    assert re.fullmatch(
        r"No picks yet\. Your answers are kept\. New picks can be made for you on \d{1,2}"
        r" [A-Z][a-z]{2}( \d{4})? at 09:00\.",
        out["later"][1],
    )
    assert out["off"] == [
        0,
        "No picks yet. Your answers are kept. New picks can’t be made for you just now.",
    ]


def test_answers_owed_picks_have_them_made_on_the_row_without_being_asked_again() -> None:
    out = _run("owedPicks")
    made = out["made"]
    assert made["posts"] == ["POST /api/account/taste/picks"]
    being_made = "Making your picks. It can take a minute or two."
    assert (made["making"], made["invitation"], made["offers"]) == (being_made, 0, 0)
    assert made["after"] == 1
    held = out["held"]
    assert (held["making"], held["invitation"], held["offers"]) == ("", 0, 0)
    assert held["says"] == (
        "No picks yet. Your answers are kept. New picks can’t be made for you just now."
    )


def test_watch_next_has_one_refresh_the_person_s_own_for_everyone_and_no_menu_of_batches() -> None:
    assert _run("tools") == [[0, ["Refresh my picks"], []]] * 3


def test_a_session_lost_before_the_rows_load_goes_to_login_not_an_error() -> None:
    out = _run("loggedOutOnLoad")
    assert out == {"href": "/login?out=expired", "failed": 0}


def test_a_long_menu_stays_on_screen_and_scrolls_to_the_focused_choice() -> None:
    out = _run("longMenu")
    assert out["top"] >= 0
    assert out["bottom"] <= 500  # above the pill, the side with the room
    assert out["capped"] and float(out["capped"].removesuffix("px")) < out["full"]
    assert out["lastFocused"] is True
    assert out["menuTop"] <= out["lastTop"]
    assert out["lastBottom"] <= out["menuBottom"]


def test_a_menu_too_tall_for_the_room_ends_halfway_down_a_row() -> None:
    out = _run("longMenuCutMidRow")
    item = out["ITEM"]
    assert out["room"] - item < out["cut"] <= out["room"]
    assert (out["cut"] - out["border"] - out["PAD"]) % item == item / 2


def test_a_person_s_own_picks_open_by_their_own_refs_marked_as_ai_picks() -> None:
    out = _run("ownRow")
    # An older batch repeats a title under another number, and lists a ref that is none.
    assert out["refs"] == ["movie-11", "pick-2", "rec-7", "pick-31"]
    assert out["picks"] == ["pick-1", "pick-2", "rec-7", "pick-31"]
    assert out["marked"] == ["AI pick"] * 4
    assert out["line"]["text"] == "From your plays."
    # The mark is no part of what a card of the same title is found by.
    assert out["updated"] == "Waiting its turn"


def test_the_line_says_why_there_are_no_new_picks_to_be_had() -> None:
    out = _run("ownStates")
    assert out["wait"]["button"] == "Refresh in 6 days"
    assert out["wait"]["toasts"] == ["Your picks can be refreshed again in 6\u00a0days."]
    assert (out["limit"]["button"], out["limit"]["off"]) == ("Refresh in 5 h", True)
    assert out["limit"]["text"] == "That’s all the refreshes for now."
    assert (out["few"]["text"], out["few"]["button"]) == (
        "From what you told mediaman.",
        None,
    )
    assert (out["noKeyViewer"]["text"], out["noKeyViewer"]["button"]) == ("From your plays.", None)
    assert "OpenAI key" in out["noKeyAdmin"]["text"]
    assert out["noClaudeKeyAdmin"]["text"] == "New ones need a Claude key, set in Settings."
    # With no TMDB either, that is what an admin is first asked for.
    assert out["noTmdbAdmin"]["text"] == "Connect TMDB in Settings to get picks."
    assert out["noTmdbViewer"]["text"] == "From your plays."
    assert (out["refused"]["text"], out["refused"]["button"]) == (
        "AI isn’t available right now.",
        None,
    )
    assert (out["paused"]["text"], out["paused"]["button"]) == (
        "New picks are paused until 1 January.",
        None,
    )
    assert {v["posts"] for v in out.values()} == {0}


def test_the_way_to_what_you_like_promises_own_picks_only_where_they_can_be_made() -> None:
    out = _run("tasteWords")
    assert {k: v["words"] for k, v in out.items()} == {
        "ready": "What you like",
        "wait": "What you like",
        "busy": "What you like",
        "own": "What you like",
        "few": "What you like",
        "noKey": "What you like",
        "off": "What you like",
        "paused": "What you like",
    }
    assert {tuple((c["from"], c["opener"]) for c in v["checkins"]) for v in out.values()} == {
        (("link", True),)
    }
    # Not the thumb a card is liked with: this tunes the picks, it likes none of them.
    assert {v["icon"] for v in out.values()} == {"#i-sliders"}


def test_a_person_has_their_own_picks_made_and_they_come_in_place() -> None:
    out = _run("ownRefreshDone")
    assert out["before"]["button"] == "Refresh my picks"
    assert (out["busy"]["button"], out["busy"]["spinning"]) == ("Refreshing…", True)
    assert out["posts"] == ["POST /api/watch/picks/refresh"]
    assert out["refs"] == ["movie-11", "pick-2", "rec-7"]
    assert out["after"]["button"] == "Refresh in 6 days"
    assert (out["sameRow"], out["focus"], out["toasts"]) == (True, True, ["Your new picks are in."])


def test_the_words_change_while_picks_are_made_and_a_screen_reader_is_told_once() -> None:
    out = _run("ownMaking")["made"]
    assert (out["before"]["shown"], out["before"]["reel"], out["before"]["twinkles"]) == (
        None,
        False,
        False,
    )
    assert (out["busy"]["heard"], out["busy"]["role"], out["busy"]["reel"]) == (
        False,
        "status",
        True,
    )
    assert out["busy"]["shown"] and out["busy"]["twinkles"]
    assert out["later"]["shown"] != out["busy"]["shown"]
    assert out["starts"] == 1
    assert out["told"] == ["Making your picks. It can take a minute or two."]


def test_the_end_shows_here_they_are_then_the_usual_words_and_is_told_by_the_toast_alone() -> None:
    out = _run("ownMaking")["made"]
    assert (out["end"]["shown"], out["end"]["live"], out["beating"]) == ("Here they are.", "off", 0)
    assert (out["after"]["shown"], out["after"]["heard"]) == (None, True)
    assert out["after"]["status"] == "From your plays."
    assert (out["after"]["twinkles"], out["after"]["reel"]) == (False, False)
    assert out["toasts"] == ["Your new picks are in."]


def test_a_failure_says_its_own_words_at_once() -> None:
    out = _run("ownMaking")["failed"]
    assert (out["end"]["shown"], out["end"]["heard"], out["end"]["live"]) == (None, True, None)
    assert out["end"]["status"] == "Couldn’t make new ones. Try again."
    assert out["beating"] == 0


def test_picks_made_again_at_once_go_on_without_an_end() -> None:
    out = _run("ownMaking")["again"]
    assert out["end"]["shown"] not in (None, "Here they are.")
    assert (out["end"]["twinkles"], out["beating"]) == (True, 1)


def test_a_press_that_fails_after_one_that_made_picks_has_no_happy_end() -> None:
    out = _run("ownMakingThenBroken")
    assert out["first"] == "Here they are."
    assert out["busy"]["shown"] not in (None, "Here they are.")
    assert (out["busy"]["heard"], out["second"], out["heard"]) == (False, None, True)


def test_someone_who_rated_few_titles_is_told_so_kindly() -> None:
    source = (STATIC / "js" / "watch" / "making.js").read_text(encoding="utf-8")
    few = re.search(r"var FEW = \[(.*?)\];", source, re.DOTALL)
    assert few and f"'{_run('ownMaking')['few']}'" in few[1]


def test_own_picks_that_could_not_be_made_leave_the_row_and_can_be_tried_again() -> None:
    out = _run("ownRefreshFailed")
    assert out["failed"]["text"].startswith("Couldn’t make new ones")
    assert (out["failed"]["button"], out["failed"]["off"]) == ("Refresh my picks", False)
    assert out["failed"]["variant"] == "error"
    assert out["sameCards"] is True
    assert out["again"]["text"].startswith("Making your picks")


def test_own_picks_refused_by_openai_say_the_ai_is_unavailable_and_offer_no_try_again() -> None:
    out = _run("ownRefreshOff")
    assert out["text"] == "AI isn’t available right now."
    assert out["toasts"] == ["AI isn’t available right now."]


def test_a_refused_refresh_of_own_picks_says_why_and_keeps_the_focus() -> None:
    out = _run("ownRefused")
    assert (out["wait"]["button"], out["wait"]["focus"]) == ("Refresh in 6 days", "row-tool")
    assert out["few"]["text"] == "From what you told mediaman."
    assert (out["few"]["button"], out["few"]["focus"]) == (None, "fpill")
    assert out["running"]["button"] == "Refreshing…"
    assert (out["broken"]["button"], out["broken"]["toasts"]) == ("Refresh my picks", 1)
    assert out["out"]["href"] == "/login?out=expired"


def test_a_session_lost_while_own_picks_are_made_goes_to_login() -> None:
    assert _run("ownLoggedOut") == [["/login?out=expired", 0, 0]] * 2


def test_own_picks_being_made_when_the_page_loads_are_followed_to_their_end() -> None:
    out = _run("ownRunningAtLoad")
    assert out["made"]["busy"].startswith("Making your picks")
    assert out["made"]["toasts"] == ["Your new picks are in."]
    assert out["none"]["toasts"] == []
    assert out["none"]["after"].startswith("From your plays")
    assert len(out["failed"]["toasts"]) == 1


def test_own_picks_found_being_made_by_a_later_answer_are_followed_to_their_end() -> None:
    out = _run("ownRunningElsewhere")
    assert out["busy"]["button"] == "Refreshing…"
    # The one followed is over, another is running: no word of a failure, and that one is followed.
    assert (out["still"]["button"], out["still"]["toasts"]) == ("Refreshing…", 0)
    assert out["polls"] == 2
    assert (out["after"]["button"], out["toasts"]) == (
        "Refresh in 6 days",
        ["Your new picks are in."],
    )


def test_own_picks_nobody_can_tell_of_any_more_can_be_tried_again() -> None:
    out = _run("ownLost")
    for lost in (out["status"], out["picks"]):
        assert (lost["button"], lost["off"]) == ("Refresh my picks", False)
        assert (lost["text"], lost["toasts"], lost["timers"]) == (
            "From your plays.",
            1,
            0,
        )


def test_a_newer_shared_batch_is_not_told_as_new_own_picks_but_still_shown() -> None:
    out = _run("ownFailedNewerBatch")
    for at, ref in ((out["hadOwn"], "rec-50"), (out["hadNone"], "rec-51")):
        assert at["refs"] == [ref]
        assert at["text"].startswith("Couldn’t make new ones")
        assert at["toasts"] == ["Couldn’t make new picks for you. Try again."]


def test_a_failure_that_cannot_be_tried_again_does_not_say_to() -> None:
    out = _run("ownFailedLast")
    assert out["limit"]["text"] == "That’s all the refreshes for now."
    assert out["limit"]["off"] is True
    assert out["few"]["text"] == "From what you told mediaman."
    assert out["noKey"]["text"] == "Couldn’t make new ones."
    assert {t for at in out.values() for t in at["toasts"]} == {"Couldn’t make new picks for you."}


def test_the_day_s_limit_is_no_longer_told_once_its_wait_is_over() -> None:
    out = _run("ownLimitPasses")
    assert (out["before"]["text"], out["before"]["off"]) == (
        "That’s all the refreshes for now.",
        True,
    )
    assert out["after"] == {
        "text": "From your plays.",
        "button": "Refresh my picks",
        "off": False,
    }
    assert out["posts"] == 1


def test_on_a_phone_refresh_says_its_state_in_fewer_words_and_keeps_its_width() -> None:
    assert _run("ownNarrow") == {
        "ready": "My picks",
        "wait": "In 6\u00a0days",
        "busy": "Making…",
    }
    css = (STATIC / "css" / "_watch_browse.css").read_text(encoding="utf-8")
    assert ".row-tool__face[data-narrow]::after { content: attr(data-narrow)" in css
    assert re.search(r"\.row-tool--refresh::before \{ content: attr\(data-widest\)", css)


def test_a_pick_has_its_icon_beside_the_words_of_its_caption_at_every_width() -> None:
    css = (STATIC / "css" / "_watch_browse.css").read_text(encoding="utf-8")
    hidden = [
        head
        for head, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
        if "display: none" in body and "watch-card__ai" in head
    ]
    assert hidden == []


def test_landing_from_recommended_scrolls_watch_next_into_view_and_cleans_the_address() -> None:
    out = _run("landOnRecommended")
    # The marker goes before anything reads the address; an old pick link's hash stays.
    assert out["landed"]["replacedAtOnce"] == ["/#recommendation-5"]
    assert out["landed"]["scrolls"] == [{"top": 958, "behavior": "auto"}]
    assert out["withMotion"]["replacedAtOnce"] == ["/?view=rows"]
    assert out["withMotion"]["scrolls"] == [{"top": 958, "behavior": "smooth"}]
    assert out["plain"] == {"replacedAtOnce": [], "scrolls": []}
    # No AI picks for a viewer with picks off, and nobody is pulled back from where they scrolled.
    assert out["picksOff"] == {"replacedAtOnce": ["/"], "scrolls": []}
    assert out["alreadyScrolled"]["scrolls"] == []


def test_a_row_loads_page_after_page_to_the_last_and_never_shows_a_title_twice() -> None:
    out = _run("pagesToTheEnd")
    assert out["calls"] == [2, 3, 4]
    assert out["refs"] == [f"movie-{n}" for n in range(1, 5)]
    assert (out["things"], out["more"], out["next"]) == (4, False, False)


def test_one_page_is_asked_for_at_a_time_with_placeholders_and_next_still_shown() -> None:
    out = _run("pageOnItsWay")
    assert out["far"] == {"calls": 0}
    assert out["waiting"] == {
        "calls": [2],
        "things": 26,
        "busy": "true",
        "hidden": True,
        "next": True,
    }
    assert (out["kept"], out["cards"], out["things"], out["busy"]) == (True, 40, 40, None)


def test_a_row_with_plenty_left_to_scroll_asks_for_nothing() -> None:
    assert _run("pageNotNear") == []


def test_pages_of_nothing_but_repeats_end_the_row_instead_of_looping() -> None:
    assert _run("pagesOfRepeats") == {"calls": 8, "things": 1, "more": False}


def test_a_page_that_fails_offers_try_again_and_waits_for_it() -> None:
    out = _run("pageFailed")
    assert out["failed"] == {
        "calls": [2],
        "things": 2,
        "text": "Couldn\u2019t load more.Try again",
        "toasts": 0,
        "next": True,
    }
    assert out["still"]["calls"] == [2, 2]
    assert len(out["still"]["toasts"]) == 1
    assert (out["still"]["busy"], out["still"]["focus"]) == ("false", True)


def test_next_at_the_end_tries_a_failed_page_again_and_focus_goes_on_to_the_new_cards() -> None:
    out = _run("pageFailed")
    assert out["refs"] == ["movie-1", "movie-2", "movie-3"]
    assert out["calls"] == [2, 2, 2, 3]
    assert out["focus"] == "movie-2"
    assert out["tiles"] == 1


def test_a_row_asked_too_often_waits_longer_each_time_then_offers_try_again() -> None:
    out = _run("pageTooMany")
    assert out["quiet"] == {"tile": False, "skel": 6}
    assert out["calls"] == 1
    assert out["waits"] == sorted(out["waits"]) and len(out["waits"]) == 5
    assert (out["total"], out["tile"], out["toasts"]) == (6, True, 0)


def test_posters_far_off_the_screen_are_unloaded_and_come_back() -> None:
    out = _run("farPosters")
    poster = "/api/watch/img/tmdb/w342/a.jpg"
    assert out["atStart"] == [poster, None]
    assert out["atEnd"] == [None, poster]
    assert (out["back"], out["cards"]) == (poster, 100)


def test_a_library_poster_far_off_the_screen_drops_its_widths_and_gets_them_back() -> None:
    out = _run("farPosters", "own")
    widths = "/api/poster/1?w=200 1x, /api/poster/1?w=480 2x"
    assert out["atStart"] == [widths, None]
    assert out["atEnd"] == [None, widths]
    assert out["back"] == widths


def test_a_library_poster_in_a_row_is_asked_for_at_card_size_for_the_screen() -> None:
    assert _run("cardPosters") == [
        ["/api/poster/1?w=200", "/api/poster/1?w=200 1x, /api/poster/1?w=480 2x"],
        ["/api/poster/2?w=200", None],
        ["/api/watch/img/tmdb/w342/a.jpg", None],
    ]


def test_the_picks_go_on_to_older_batches_from_the_latest() -> None:
    out = _run("olderPicks")
    # rec-10 is rec-7 again and rec-13 rec-9; the batch between them is gone.
    assert out == {"refs": ["rec-7", "rec-8", "rec-9", "rec-12"], "more": False}


def test_picks_whose_first_batch_is_gone_start_at_the_older_one_they_go_on_to() -> None:
    assert _run("goneStart") == ["rec-7", "rec-8", "rec-9", "rec-10"]


def test_picks_whose_older_batches_are_gone_end() -> None:
    assert _run("goneBatches") == {"refs": ["rec-7", "rec-8"], "asked": 3}


def test_a_gone_batch_is_not_asked_for_twice_when_the_picks_have_no_start() -> None:
    assert _run("goneWithoutStart") == ["GET /api/watch/recommended?batch=2026-11-14"]


def test_picks_of_one_name_kind_and_year_are_told_apart_by_their_tmdb_id() -> None:
    assert _run("picksOfOneName") == ["pick-1", "rec-1", "rec-3", "rec-6"]


def test_an_older_batch_on_its_way_when_the_picks_start_again_is_not_added() -> None:
    assert _run("refreshedWhileLoading") == {"old": ["rec-7", "rec-8"], "now": ["pick-30"]}


def test_a_library_row_loads_on_from_the_page_s_cards_to_its_end() -> None:
    out = _run("libraryRow")
    assert out["refs"] == ["show-1", "show-2", "show-3", "show-4"]
    assert out["calls"] == [
        "GET /api/watch/library/tv/row?after=a%3D1",
        "GET /api/watch/library/tv/row?after=b2",
    ]
    assert out["more"] is False
    # As the page draws it: its mark and its eye, and no Keep outside Leaving soon.
    assert out["third"] == ["show/3", True, True, False]


def test_a_discover_card_is_rated_and_marked_by_the_library_s_title_or_tmdb_s_and_nothing_else() -> (
    None
):
    assert _run("discoverMarks") == [
        ["movie/11", True, ["Mark as watched"], None, False],
        [None, False, [], None, False],
        ["tmdb-movie-4", True, ["Mark as watched", "Rate Title tmdb-movie-4"], "-2", False],
        [None, False, [], None, False],
    ]


def test_the_buttons_of_a_card_are_one_tab_stop_the_first_drawn() -> None:
    assert _run("cardStop") == [None, "-1"]


def test_a_pick_has_its_thumb_and_eye_whether_the_library_holds_it_or_not() -> None:
    caption = ["watch-card__lead", "watch-card__tail"]
    assert _run("pickMore") == [
        ["tmdb-tv-5", ["Mark show as watched", "Rate Title rec-1"], caption],
        ["movie/11", ["Mark as watched", "Rate Title pick-2"], caption],
        [None, [], []],
    ]


def test_a_card_shows_what_critics_scored_it_and_nothing_where_none_is_known() -> None:
    out = _run("scores")
    rt = "watch-score watch-score--rt"
    # The title and caption stand under the poster, the scores under them, and why it is there last.
    under = [
        "watch-card__poster",
        "watch-card__title",
        "watch-card__sub",
        "watch-card__scores",
        "wn-why wn-why--trending",
    ]
    assert out == [
        {
            "under": under,
            "marked": True,
            "each": [
                [rt + " is-fresh", "#i-tomato", "Rotten Tomatoes 85%"],
                ["watch-score", "#i-star", "IMDb 7.8"],
            ],
        },
        {
            "under": under,
            "marked": True,
            "each": [
                [rt + " is-rotten", "#i-splat", "Rotten Tomatoes 59%"],
                ["watch-score", "#i-star", "TMDB 6.4"],
            ],
        },
        None,
        None,
    ]


def test_a_card_with_no_poster_asks_for_no_picture_and_is_tinted_by_its_title_and_kind() -> None:
    assert _run("noArt") == [
        [False, True, "1", False],
        [False, True, "1", True],
        [True, False, "2", False],
    ]


def test_a_title_takes_the_same_tint_from_the_page_and_from_the_cards_built_here() -> None:
    titles = [
        "Har Har Gange",
        "Harimogu Harry",
        "Harry",
        "Amélie",
        "千と千尋の神隠し",
        "🎬 Reel",
        "",
    ]
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(STATIC.parent / "templates"))
    tint = env.get_template("_watch_card.html").module.tint  # type: ignore[attr-defined]

    page = [str(tint(title)) for title in titles]
    assert _run("tints", json.dumps(titles)) == page
    assert len(set(page)) > 2


def test_a_poster_s_title_breaks_only_between_its_words() -> None:
    word = "watch-card__word"
    assert _run("titleWords") == {
        "words": [[word, "Supercalifragilistic"], [word, "Nights"]],
        "text": "Supercalifragilistic Nights",
    }


def test_new_picks_on_request_turned_off_is_told_and_offers_no_refresh() -> None:
    out = _run("ownOff")
    assert out["own"]["text"] == "From your plays. New picks on request are turned off."
    assert out["none"]["text"] == "New picks on request are turned off."
    assert out["own"]["button"] in ("", None)


def test_the_top_picks_go_by_fit_alone_so_a_visit_never_reorders_them() -> None:
    out = _run("spotlight")
    # The page's first ask is the visit, and the row and the grid share it.
    assert out["visits"] == 1
    # The visit's spotlight (pick-2) takes no place of its own: the best fit leads, in the home's
    # row as over the grid, and one with no rank comes last.
    assert out["row"] == ["pick-3", "pick-2", "pick-1", "pick-4"]
    assert out["top"] == ["pick-3", "pick-2", "pick-1", "pick-4"]
    assert (out["ranks"], out["first"]) == (["Number 1", "Number 2", "Number 3", "Number 4"], 1)
    # The grid holds them all: how many the top row shows changes with the width.
    assert sorted(out["grid"]) == ["pick-1", "pick-2", "pick-3", "pick-4"]
    assert out["more"] == "More picks"
    assert out["turns"] == 0
    # Over the row: who sees these, how many are new, and the way to what shapes them.
    assert out["intro"] == [
        "Only you see these",
        "2 new since your last visit",
        "What you like",
    ]
    assert out["introOpens"] == [{"from": "link", "opener": True}]


def test_a_pick_made_since_the_last_visit_says_new_on_its_poster() -> None:
    assert _run("spotlight")["fresh"] == ["", "New", "New", ""]


def test_recommended_says_the_taste_is_being_updated_and_reads_its_picks_once_it_is_made() -> None:
    out = _run("tasteUpdating")
    # From the first paint, and again once the check-in is left with a style changed.
    for said in (out["atLoad"], out["left"]):
        assert (said["text"], said["flagged"]) == ("Updating your taste…", True)
    assert out["idle"]["text"] == "From your plays."
    assert (out["idle"]["asked"], out["idle"]["timers"]) == (0, 0)
    assert out["stillMaking"]["text"] == "Updating your taste…"
    assert out["stillMaking"]["asked"] == out["atLoad"]["asked"] + 1
    # Made: the line goes, the new picks are in the row that was there, and nothing is asked again.
    assert (out["landed"]["text"], out["landed"]["flagged"]) == ("From your plays.", False)
    assert out["landed"]["refs"] == ["pick-40", "pick-41"]
    assert out["landed"]["asked"] == out["stillMaking"]["asked"] + 1
    assert out["quiet"]["asked"] == out["landed"]["asked"]
    assert out["quiet"]["timers"] == 0


def test_the_picks_that_follow_the_taste_update_take_over_the_line() -> None:
    out = _run("tasteUpdating")
    assert out["picks"]["text"].startswith("Making your picks")
    assert out["picks"]["flagged"] is False
    assert out["picks"]["button"] == "Refreshing…"
    # Begun a moment after the portrait was done, they are found just the same.
    assert out["late"]["text"].startswith("Making your picks")


def test_recommended_stops_asking_about_the_taste_when_it_cannot_say_more() -> None:
    out = _run("tasteUpdatingEnds")
    for ended in ("forever", "off", "failing"):
        assert out[ended]["timers"] == 0
        assert out[ended]["last"] == "From your plays."
    assert out["forever"]["asked"] < 100
    assert out["off"]["asked"] == 1
    assert 1 < out["failing"]["asked"] <= 5
    assert out["failing"]["toasts"] == 0
    # A session that ran out goes to the login page; a row nobody said was updating asks nothing.
    assert out["loggedOut"]["href"].startswith("/login")
    assert (out["notFlagged"]["first"], out["notFlagged"]["asked"]) == ("From your plays.", 0)


def test_refresh_of_own_picks_waits_for_the_taste_update_and_is_back_when_it_ends() -> None:
    out = _run("tasteUpdating")
    for waiting in (out["atLoad"], out["left"]):
        assert waiting["refresh"]["off"] is True
        assert waiting["refresh"]["title"] == "Your taste is updating"
        assert "Your taste is updating" in waiting["refresh"]["label"]
    # The words and the room of the button are those of a ready one.
    assert out["atLoad"]["refresh"]["words"] == "Refresh my picks"
    assert out["pressed"]["posts"] == []
    assert out["pressed"]["toasts"] == 1
    # Not while nothing is being updated, and back once it is made.
    for free in (out["idle"], out["landed"]):
        assert free["refresh"]["off"] is False
        assert free["refresh"]["title"] is None
        assert free["refresh"]["label"] == "Refresh my picks"


def test_the_invitations_to_check_in_wait_while_the_taste_updates_and_return_after() -> None:
    out = _run("tasteUpdatingStrips")
    for kind in ("moved", "unknown"):
        assert out[kind] == {"during": [True], "after": [False]}
