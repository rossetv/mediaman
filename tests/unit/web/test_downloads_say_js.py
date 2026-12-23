"""downloads/say.js run under node: the words and numbers a title is told in, everywhere."""

from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "downloads_say_harness.js"


@cache
def _run(scenario: str, *node_args: str):
    result = run_node(HARNESS, scenario, node_args=node_args)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _whens(scenario: str) -> dict[str, str]:
    return {key: told["say"]["when"] for key, told in _run(scenario).items()}


def test_every_state_answers_when_it_can_be_watched() -> None:
    assert _whens("admin") == {
        "movie-501": "",
        "movie-502": "",
        "tv-602": "",
        "tv-603": "22 min",
        "movie-506": "",
        "movie-510": "Ready",
        "tv-606": "Ready",
        "movie-511": "Nearly there",
        "tv-601": "9 min",
        "movie-512": "12 min",
        "movie-513": "Making room",
        "movie-514": "Up next",
        "movie-515": "Looking",
        "movie-505": "Looking",
        "movie-503": "Not found yet",
        "tv-605": "Not found yet",
        "movie-516": "Couldn’t find it",
        "tv-604": "10\u00a0Mar",
        "movie-517": "2\u00a0Apr",
        "movie-508:better": "26 min",
        "kept:ab12": "3.1 GB",
        "movie-507:tried": "",
    }


def test_the_line_under_the_name_says_what_kind_of_thing_and_how_far() -> None:
    subs = {key: told["say"]["sub"] for key, told in _run("admin").items()}
    assert subs["movie-512"] == "Film · 63%"
    assert subs["tv-601"] == "S1 · 3 of 8 ready · next in 9 min"
    assert subs["tv-602"] == "Season 2 · 2 of 6 ready · for sam and 2 others"
    assert subs["tv-605"] == "3 seasons · since last week"
    assert subs["movie-516"] == "Film · still looks once a week · for mia"
    assert subs["movie-503"] == "Film · since Tuesday · for mia"
    assert subs["tv-604"] == "Season 4, episode 1"
    assert subs["movie-506"] == "Film"
    assert subs["movie-508:better"] == "Better copy · 34%"
    assert subs["movie-515"] == "Finding another copy"
    assert subs["movie-513"] == "Film · 9 GB to go"
    assert subs["movie-510"] == "Film · arrived 17:40"
    assert subs["tv-606"] == "Season 4, episode 1 · arrived yesterday · for mia"


def test_a_row_with_play_says_in_its_line_that_the_other_copy_waits() -> None:
    assert _run("playsAndWaits") == [
        "Another copy · waiting for space",
        "Another copy · making room",
    ]


def test_a_show_with_many_downloads_says_when_all_are_in_and_when_the_next_one_is() -> None:
    busy = _run("busy")
    assert busy["way"] == ["3 h", "2 seasons · 45% · next in 4 min", 45]
    assert busy["pill"] == "45% · 3 h left"
    assert busy["plays"][1] == "2 seasons · 45% · next in 4 min"
    assert "84 episodes are on their way" in busy["facts"]
    # Each comes by itself, though all of the season are on their way.
    assert busy["apart"] == "The next one in 4 min."
    # How far all of them are is not said of the one episode that is left.
    assert busy["last"][1] == "Season 1 · 45% · next in 4 min"


def test_a_show_a_part_of_which_stands_still_is_given_no_time_for_all_of_it() -> None:
    still = _run("busy")["still"]
    assert still["say"] == ["Downloading", "2 seasons · 45% · next in 4 min", 45]
    assert "All downloaded" not in still["facts"] and "84 episodes" in still["facts"]
    assert still["pill"] == "Downloading"


def test_a_question_says_beside_it_how_much_else_of_the_show_is_on_its_way() -> None:
    assert _run("busy")["asks"][1] == "2 seasons · 45% · 84 on the way"


def test_the_reason_of_a_stuck_part_names_its_episode_once() -> None:
    assert _run("busy")["stuck"] == [
        "Season 1, episode 2: The copy is locked.",
        "Episode 2: It stopped and can’t go on by itself.",
    ]


def test_a_title_that_is_here_never_reads_as_not_found() -> None:
    when, sub, _ = _run("busy")["replaced"]
    assert when == "No other copy yet" and sub.startswith("Season 1")


def test_a_question_says_beside_it_which_part_is_paused() -> None:
    assert _run("busy")["paused"].endswith("isn’t sure: x. Episode 2: Paused in NZBGet.")


def test_a_copy_that_is_downloaded_but_not_unpacked_is_not_told_as_part_done_or_paused() -> None:
    asked, alone = _run("busy")["fetched"]
    assert asked["sub"] == "Another copy · downloaded"
    for told in (asked, alone):
        assert "NZBGet hasn’t unpacked it" in told["why"] and "Paused" not in told["why"]


def test_beside_a_question_the_copy_on_its_way_is_told_apart_from_the_one_asked_about() -> None:
    assert _run("busy")["beside"] == "Another copy on its way · 45%"


def test_a_row_with_play_still_says_how_it_stands() -> None:
    busy = _run("busy")
    assert [sub.split(" · ")[-1] for _, sub, _ in busy["nearly"]] == [
        "nearly there",
        "up next",
        "paused",
    ]
    assert [pct for _, _, pct in busy["nearly"]] == [45, 45, 45]
    assert busy["held"][1].endswith("on hold")


def test_the_leftovers_of_a_title_are_counted_and_no_size_is_made_up() -> None:
    unknown, known = _run("leftovers")
    assert unknown[:2] == ["", "7 leftover downloads"]
    assert known[0] == "3 GB"
    assert "these videos" in known[2]


def test_the_question_about_a_copy_names_what_a_yes_ends() -> None:
    asked = "Is this Example? mediaman isn’t sure: x."
    assert _run("yesEnds") == [
        asked,
        f"{asked} Using it replaces the copy you have.",
        f"{asked} Using it stops the copy someone picked.",
        f"{asked} Using it replaces the copy you have and stops the copy someone picked.",
    ]


def test_a_stuck_title_gives_an_admin_the_reason_with_the_disk_and_what_stayed() -> None:
    whys = {key: told["why"] for key, told in _run("admin").items() if told["why"]}
    assert whys == {
        "movie-501": "The download is password protected",
        "movie-502": "Films is full. This one needs 24 GB more. "
        "It goes on by itself once there is room.",
        "tv-602": "Paused in NZBGet.",
        "tv-603": "Season 1, episode 2: The copy is locked with a password.",
        "movie-506": "Two went, 13 GB. Hollow Summer was kept meanwhile. 11 GB more is needed.",
    }
    assert _run("made")["plexSilent"] == "Nothing was removed: Plex didn’t answer."


def test_room_that_is_made_names_what_goes_and_what_it_waits_for() -> None:
    room = _run("made")["room"]
    assert room["names"] == [
        "Making room",
        "Removing Hollow Summer, The Lantern Year and Marble Parade.",
    ]
    assert room["many"][1] == "Removing A, B, C and 3 more."
    assert room["plex"][0] == room["disk"][0] == "Waiting for space"
    assert "Plex" in room["plex"][1] and "watched" in room["plex"][1]
    assert "disk" in room["disk"][1]
    assert room["done"][1].endswith("It carries on by itself")


def test_room_that_was_not_made_says_first_that_nothing_went() -> None:
    room = _run("made")["room"]
    assert room["kept"] == (
        "Nothing was removed. Hollow Summer was kept meanwhile, and the rest is not enough."
    )
    # With none of them left there is no rest.
    assert room["all"] == (
        "Nothing was removed. Hollow Summer was kept meanwhile and Marble Parade is playing."
    )
    for word in ("grown", "client", "late"):
        assert room[word].startswith("Nothing was removed")


def test_a_viewer_is_told_nothing_of_an_admin_s() -> None:
    told = _run("viewer")
    assert all(t["why"] == "" for t in told.values())
    assert told["movie-502"]["say"] == {
        "when": "Delayed",
        "sub": "There’s no room for it yet. It goes on once there is.",
        "pct": None,
        "live": False,
        "soft": True,
    }
    assert told["movie-501"]["say"]["sub"] == "An admin has to sort this one out."
    assert "disk isn’t connected" in _run("made")["viewersDisk"]["sub"]
    assert told["movie-501"]["facts"] == "You don’t need to do anything."
    assert told["movie-501"]["pill"]["text"] == "Delayed"
    words = json.dumps(told)
    assert not any(w in words for w in ("password", "Films", "GB", "Asked for", "Next look"))
    assert _run("made")["viewerNoneTaken"] == "No good copy is out there yet."


def test_a_copy_that_may_be_another_titles_waits_for_an_admin_in_every_row_that_tells_of_it():
    made = _run("made")
    kept = "A copy was found that may be another title’s, so it was kept for you."
    assert made["maybeAnother"] == [
        kept,
        "A copy was found that may be another title’s. An admin has to look at it first.",
    ]
    assert made["anothers"] == [
        "Eight copies were, or may be, another show’s. Only one that says it’s this show is taken now, until"
        " someone looks for it again.",
        "No good copy is out there yet.",
    ]
    assert made["unsureRoom"] == (
        "A copy was found that may be another title’s, so nothing is removed to make room for it."
        " It goes on once there is room."
    )
    assert (made["triedInDoubt"]["sub"], made["triedInDoubt"]["facts"]) == (
        "The copy you have stays",
        kept,
    )


def test_no_time_is_told_while_the_download_program_or_mediaman_cannot_be_reached() -> None:
    client, unreached = _run("client"), _run("unreached")
    for key in ("tv-601", "movie-512", "movie-514", "movie-511", "movie-513"):
        assert client[key]["say"]["when"] == "On hold", key
        assert unreached[key]["say"]["when"] == "", key
    assert "Downloaded at" not in client["movie-512"]["facts"]
    # Nothing can be played through a server that does not answer.
    assert unreached["movie-510"]["pill"]["state"] != "ready"
    made = _run("made")
    assert (made["noTime"]["when"], made["noTime"]["sub"]) == ("Downloading", "Film")


def test_a_viewer_reads_that_a_title_filed_as_another_cannot_be_played_yet() -> None:
    for noun, said in zip(("film", "show"), _run("made")["misfiled"], strict=True):
        assert (said["when"], said["pill"]) == ("Can’t play yet", "Can’t play yet")
        # As the title's own page says it.
        assert said["sub"] == (
            f"It’s here, but filed as another {noun} by mistake, so it can’t be played until"
            " an admin puts it right."
        )


def test_a_title_in_place_that_plex_does_not_list_yet_is_never_ready() -> None:
    made = _run("made")
    assert made["arriving"]["when"] == "Nearly there"
    assert made["arrivingPill"]["state"] != "ready"
    assert _run("admin")["movie-511"]["facts"].startswith("It’s in place. It plays as soon as Plex")


def test_long_and_short_times_are_rounded() -> None:
    made = _run("made")
    assert (made["long"], made["short"]) == ("21 h", "<1 min")


def test_the_facts_say_when_the_download_ends_and_how_big_it_is() -> None:
    admin = _run("admin")
    assert admin["movie-512"]["facts"] == "Downloaded at about 18:12. 2.7 of 4.4 GB."
    # A show with episodes there already has no one time for all of it.
    assert "Downloaded at" not in admin["tv-601"]["facts"]
    assert admin["tv-601"]["facts"].endswith("Asked for by mia.")
    assert admin["movie-503"]["facts"] == (
        "No good copy is out there yet. mediaman keeps looking by itself. Next look in 40 min."
    )
    assert admin["tv-605"]["facts"] == (
        "The copies out there don’t fit its rules. Next look on Sunday."
    )
    assert admin["tv-604"]["facts"] == (
        "Expected on Tuesday 10 March. It’s looked for by itself from then on."
    )
    told = _run("made")["told"]
    assert told["daily_limit"].startswith("The indexers are at their daily limit.")
    assert told["unavailable"].startswith("No indexer answered.")
    assert "disk isn’t connected" in told["library_away"]
    assert "that had a copy didn’t answer" in told["unheard"]


def test_the_episodes_say_what_is_next_only_as_far_as_it_is_known() -> None:
    eps = _run("admin")["tv-601"]["episodes"]
    assert [(e["n"], e["state"]) for e in eps["list"][:5]] == [
        (1, "ready"),
        (2, "ready"),
        (3, "ready"),
        (4, "moving"),
        (5, "waits"),
    ]
    assert eps["list"][0]["play"] == "/watch/play/5511?resume=1"
    assert eps["list"][3]["play"] is None
    assert eps["note"] == "Episode 4, Static, in 9 min."
    made = _run("made")
    assert made["several"]["note"] == "The next one in 9 min."
    assert made["together"] == {"list": [], "note": "All 8 episodes come together."}
    assert made["one"] is None


def test_of_several_seasons_nothing_is_said_that_is_true_of_one_alone() -> None:
    assert _run("made")["seasons"] == {
        "together": None,
        "next": "The next one in 9 min.",
        "some": "",
        "sub": "2 seasons · 38% · for mia",
    }


def test_the_pill_goes_from_get_it_to_play() -> None:
    pills = {key: told["pill"] for key, told in _run("admin").items()}
    assert _run("made")["nothing"]["text"] == "Get it"
    assert (pills["movie-512"]["text"], pills["movie-512"]["pct"]) == ("12 min left", 63)
    assert (pills["tv-601"]["text"], pills["tv-601"]["play"]) == (
        "Play",
        "/watch/play/5511?resume=1",
    )
    assert pills["movie-505"]["text"] == "Looking for a copy"
    assert pills["movie-503"]["text"] == "Not found yet"
    assert pills["tv-604"]["text"] == "Out 10\u00a0Mar"
    assert pills["movie-501"]["text"] == "Needs you"


def test_rows_only_searched_for_say_so_while_setup_is_not_done() -> None:
    told = _run("setup")
    for key in ("movie-503", "movie-505", "tv-605"):
        assert told[key]["say"]["when"] == "Not looking yet", key
        assert told[key]["say"]["sub"] == "Add an indexer in Settings and it starts looking."
        # Nothing under it may claim a search is under way.
        assert "Looking" not in told[key]["facts"] and "looking" not in told[key]["facts"], key
    assert told["movie-512"]["say"]["when"] == "12 min"


def test_an_outage_is_named_and_offers_try_again_only_where_that_can_help() -> None:
    made = _run("made")
    assert {code: words["retry"] for code, words in made["outage"].items()} == {
        "off": False,
        "starting": False,
        "engine": True,
        "client": True,
        "news_server": False,
        "paused": False,
        "unreached": True,
    }
    assert made["outage"]["unreached"]["line"] == "As it was 2 min ago."
    assert "news server" in made["outage"]["news_server"]["line"]
    assert made["outage"]["paused"]["link"]["href"] == "/settings#setg-downloading"
    assert made["viewerOutage"]["retry"] is False
    assert made["viewerOutage"]["link"] is None


def test_the_pill_says_the_percent_too_where_it_is_asked_to() -> None:
    made = _run("made")
    assert made["percent"] == [
        "63% · 12 min left",
        "Needs you",
        "Not found yet",
        "Play",
        "Play",
    ]
    assert made["percentOnHold"] == "63% · On hold"
    assert made["noPercent"] == "12 min left"
    assert _run("admin")["movie-512"]["pill"]["text"] == "12 min left"


def test_the_words_load_on_an_old_tv_s_browser() -> None:
    assert _run("es5", "--expose-internals") == "ES5"
    js = (HARNESS.parents[4] / "src/mediaman/web/static/js/downloads/say.js").read_text()
    for new in (
        r"\bfetch\(",
        r"\bPromise\b",
        r"\.(closest|dataset|forEach|includes|matches|startsWith|endsWith|append|prepend)\b",
        r"\b(Object\.(assign|entries|values)|Array\.from|URLSearchParams|AbortController)\b",
        r"\btoLocale\w*String\b",
    ):
        assert not re.search(new, js), new


def test_a_held_title_says_how_much_of_it_came() -> None:
    held = _run("made")["held"]
    assert (held["say"]["when"], held["say"]["sub"], held["say"]["pct"]) == (
        "",
        "Film · 38% · for jo",
        38,
    )
    assert held["facts"].endswith("1.5 of 4 GB.")
    assert (held["viewer"]["when"], held["viewer"]["pct"]) == ("Delayed", 38)
    assert "GB" not in held["viewerFacts"]
    # While room is made the bar is of the room, and the line says how much came.
    assert (held["waiting"]["sub"], held["waiting"]["pct"]) == ("Film · 38% · 9 GB to go", 60)
    assert (held["paused"]["sub"], held["paused"]["pct"]) == ("Film · 38%", 38)
    # The one button of a title's page does not fill for what stands still: full would read as done.
    assert held["pills"] == [None, None]


def test_a_stuck_better_copy_is_an_admin_s_to_act_on_though_it_stays_in_the_background() -> None:
    better = _run("made")["better"]
    assert better["why"] == "The copy is locked."
    assert (better["say"]["when"], better["say"]["sub"]) == ("", "Better copy")
    assert better["facts"].startswith("This copy won’t be tried again")
    assert better["pill"]["text"] == "Needs you"


def test_each_thing_that_stops_all_downloading_has_its_note_naming_the_cause() -> None:
    notes = _run("notes")
    causes = {code: note[1] for code, note in notes["causes"].items()}
    # Only a program that does not answer is said not to be answering.
    assert [code for code, line in causes.items() if "isn’t answering" in line] == ["nzbget_down"]
    assert causes["nzbget_down"] == "NZBGet isn’t answering."
    assert causes["nzbget_paused"] == "NZBGet is paused."
    assert "login" in causes["nzbget_login"] and "address" in causes["nzbget_address"]
    assert "switched off" in causes["nzbget_off"] and "connected" in causes["no_nzbget"]
    assert all(
        line and note[2] == "/settings#setg-downloading"
        for line, note in zip(causes.values(), notes["causes"].values(), strict=True)
    )
    assert len(set(causes.values())) == len(causes)
    assert not [code for code, line in causes.items() if "says why" in line]
    # Two indexers out of searches are one thing.
    assert len(notes["spent"]) == 1
    assert len(notes["several"]) == 3
    # An admin knows the program by its name; nobody else is told of one.
    assert not [code for code, line in causes.items() if "download program" in line]
    assert "NZBGet" not in str(notes["viewer"])
    assert [note[2] for note in notes["viewer"]] == [None]
    assert notes["none"] == []
    assert [note[0] for note in notes["lost"]] == ["Can’t reach mediaman"]
    assert len(notes["engine"]) == 1


def test_notes_under_one_heading_stand_as_one_and_are_red_only_where_nothing_can_download() -> None:
    out = _run("grouped")
    [[title, line, bad]] = out["same"]
    assert "No library folder" in line and "category" in line and bad == "bad"
    assert [note[0] for note in out["mixed"]] == [
        "Nothing new can be found",
        "Nothing can be filed",
    ]
    # What is only not set up yet is not red.
    assert out["unset"][0][2] == "off"
    [[title, line, _]] = out["viewer"]
    assert "already on its way carries on" in line and "Downloads aren’t" not in title
    assert out["outages"] == {
        "client": "bad",
        "paused": "bad",
        "news_server": "bad",
        "engine": "bad",
        "starting": "care",
        "unreached": "care",
    }


def test_a_title_waiting_its_turn_is_not_said_to_be_looked_for_now() -> None:
    turn = _run("made")["turn"]

    assert turn["say"]["when"] == "Not looked for yet"
    for facts in (turn["facts"], turn["viewers"]):
        assert facts.startswith("It’s looked for by itself when its turn comes."), facts


def test_what_cannot_be_filed_is_said_to_download_still_not_to_be_on_hold() -> None:
    out = _run("filing")
    assert out["say"]["when"] != "On hold" and "filed" in out["say"]["when"]
    assert out["say"]["pct"] is not None and "On hold" not in out["pill"]["text"]
    [[title, _]] = out["notes"]
    assert title == "Nothing can be filed"
    [[title, line]] = out["viewer"]
    assert "still download" in line


def test_a_failed_copy_waiting_its_turn_says_it_failed_and_that_another_is_looked_for() -> None:
    out = _run("failedCopy")
    said = " ".join(
        [
            out["say"]["when"],
            out["say"]["sub"],
            out["facts"] if isinstance(out["facts"], str) else " ".join(out["facts"]),
        ]
    )
    assert "Not found yet" not in said and "failed" in said and "turn comes" in said


def test_a_title_of_an_empty_folder_waits_for_a_yes_and_not_for_an_absent_disk() -> None:
    told = _run("emptyFolder")
    words = "The films folder is empty. Say whether its disk is connected."
    assert (told["sub"], told["facts"]) == (words, words)
    assert told["viewers"] == "The anime folder is empty. It waits for an admin."
    assert told["unwritable"] == "mediaman can’t write to the films folder. Check its permissions."
    assert told["notes"] == ["A library folder is empty. Say whether its disk is connected."]
