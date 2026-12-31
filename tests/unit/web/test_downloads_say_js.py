"""downloads/say.js run under node: the words and numbers a title is told in, everywhere."""

from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "downloads_say_harness.js"


@cache
def _run(scenario: str, *node_args: str):
    return run_harness(HARNESS, scenario, node_args=node_args)


def _whens(scenario: str) -> dict[str, str]:
    return {key: told["say"]["when"] for key, told in _run(scenario).items()}


def test_every_state_answers_when_it_can_be_watched() -> None:
    assert _whens("admin") == {
        "movie-501": "Getting it",
        "movie-502": "Waiting for space",
        "tv-602": "Waiting its turn",
        "tv-603": "22 min",
        "movie-506": "Waiting for space",
        "movie-510": "Ready",
        "tv-606": "Ready",
        "movie-511": "Almost ready",
        "tv-601": "9 min",
        "movie-512": "12 min",
        "movie-513": "Making room",
        "movie-514": "Waiting its turn",
        "movie-515": "Still looking",
        "movie-505": "Still looking",
        "movie-503": "Still looking",
        "tv-605": "Still looking",
        "movie-516": "Still looking",
        "tv-604": "10\u00a0Mar",
        "movie-517": "2\u00a0Apr",
        "movie-508:better": "26 min",
    }


def test_a_search_a_librarys_disk_holds_up_is_on_hold() -> None:
    assert _run("diskAway") == "On hold"


def test_the_line_under_the_name_says_what_kind_of_thing_and_how_far() -> None:
    subs = {key: told["say"]["sub"] for key, told in _run("admin").items()}
    assert subs["movie-512"] == "Film · 63%"
    assert subs["tv-601"] == "S1 · 3 of 8 ready · next in 9 min"
    assert subs["tv-602"] == "Season 2 · 2 of 6 ready · waiting its turn · for sam and 2 others"
    assert subs["tv-605"] == "3 seasons · since last week"
    assert subs["movie-516"] == "Film · since 5\u00a0Jan · for mia"
    assert subs["movie-503"] == "Film · since Tuesday · for mia"
    assert subs["tv-604"] == "Season 4, episode 1"
    assert subs["movie-506"].startswith("There’s no room for it yet.")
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


def test_the_reason_of_a_stuck_part_names_its_episode_once() -> None:
    assert _run("busy")["stuck"] == [
        "Season 1, episode 2: The copy is locked.",
        "Episode 2: It stopped and can’t go on by itself.",
    ]


def test_a_title_that_is_here_never_reads_as_not_found() -> None:
    when, sub, _ = _run("busy")["replaced"]
    assert when == "No other copy yet" and sub.startswith("Season 1")


def test_a_row_with_play_still_says_how_it_stands() -> None:
    busy = _run("busy")
    assert [sub.split(" · ")[-1] for _, sub, _ in busy["nearly"]] == [
        "almost ready",
        "waiting its turn",
        "on hold",
    ]
    assert [pct for _, _, pct in busy["nearly"]] == [45, 45, 45]
    assert busy["held"][1].endswith("on hold")


def test_a_wait_for_room_names_the_folder_mediaman_can_not_delete_from() -> None:
    assert _run("shut") == (
        "The copy found needs 11 GB more on Films. mediaman can’t write to /films/A. "
        "It goes on by itself once there is room."
    )


def test_a_stuck_title_gives_an_admin_the_reason_with_the_disk_and_what_stayed() -> None:
    whys = {key: told["why"] for key, told in _run("admin").items() if told["why"]}
    assert whys == {
        "movie-501": "The download is password protected",
        "movie-502": "Films is full. This one needs 24 GB more. "
        "It goes on by itself once there is room.",
        "tv-603": "Season 1, episode 2: The copy is locked with a password.",
        "movie-506": "The copy found needs 11 GB more on Films. "
        "It goes on by itself once there is room.",
    }


def test_a_viewer_is_told_nothing_of_an_admin_s() -> None:
    told = _run("viewer")
    assert all(t["why"] == "" for t in told.values())
    assert told["movie-502"]["say"] == {
        "when": "Waiting for space",
        "sub": "There’s no room for it yet. It goes on once there is.",
        "pct": None,
        "live": False,
        "soft": True,
    }
    assert told["movie-501"]["say"]["sub"] == "It carries on by itself."
    made = _run("made")
    assert made["viewersDisk"]["sub"] == "It goes on by itself once it can."
    assert "disk isn’t connected" in made["adminsDisk"]["sub"]
    assert made["viewersLibrary"].startswith(
        "Part of the library isn’t connected right now. This goes on by itself once it is."
    )
    assert told["movie-501"]["facts"] == ""
    assert told["movie-501"]["pill"]["text"] == "Getting it"
    words = json.dumps(told)
    assert not any(w in words for w in ("password", "Films", "GB", "Asked for", "indexer"))
    assert _run("made")["viewerNoneTaken"] == "No good copy is out there yet."


def test_a_copy_that_may_be_another_titles_says_why_nothing_makes_room_for_it() -> None:
    made = _run("made")
    assert made["unsureRoom"] == (
        "A copy was found that may be another title’s, so nothing is removed to make room for it."
        " It goes on once there is room."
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
    for said in _run("made")["misfiled"]:
        assert (said["when"], said["pill"]) == ("Can’t play yet", "Can’t play yet")
        # As the title's own page says it.
        assert said["sub"] == "It’s here, but it can’t be played just now."


def test_a_title_in_place_that_plex_does_not_list_yet_is_never_ready() -> None:
    made = _run("made")
    assert made["arriving"]["when"] == "Almost ready"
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
        "No good copy is out there yet. mediaman keeps looking by itself. Looks again at 18:40."
    )
    assert admin["tv-605"]["facts"] == (
        "The copies out there don’t fit its rules. Looks again on Sunday."
    )
    assert admin["tv-604"]["facts"] == (
        "Expected on Tuesday 10 March. It’s looked for by itself from then on."
    )
    told = _run("made")["told"]
    assert told["daily_limit"].startswith("Its searches are used up for now.")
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
    assert pills["movie-505"]["text"] == "Still looking"
    assert pills["movie-503"]["text"] == "Still looking"
    assert pills["tv-604"]["text"] == "Out 10\u00a0Mar"
    assert pills["movie-501"]["text"] == "Getting it"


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
    assert made["outage"]["paused"]["link"]["href"] == "/?you=downloads"
    assert made["viewerOutage"]["retry"] is False
    assert made["viewerOutage"]["link"] is None


def test_the_pill_says_the_percent_too_where_it_is_asked_to() -> None:
    made = _run("made")
    assert made["percent"] == [
        "63% · 12 min left",
        "Getting it",
        "Still looking",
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
    assert (held["viewer"]["when"], held["viewer"]["pct"]) == ("Getting it", None)
    assert "GB" not in held["viewerFacts"]
    # While room is made the line says how much is to go.
    assert (held["waiting"]["sub"], held["waiting"]["pct"]) == ("Film · 38% · 9 GB to go", 38)
    assert (held["paused"]["sub"], held["paused"]["pct"]) == ("Film · 38%", 38)
    # The one button of a title's page does not fill for what stands still: full would read as done.
    assert held["pills"] == [None, None]


def test_a_stuck_better_copy_says_why_though_it_stays_in_the_background() -> None:
    better = _run("made")["better"]
    assert better["why"] == "The copy is locked."
    assert better["pill"]["text"] == "Getting it"


def test_searches_that_are_used_up_are_told_with_the_time_they_go_on_until_it_has_come() -> None:
    out = _run("usedUp")
    until = "Searches are used up until 23:30"
    assert out["admin"] == [[until, "It goes on by itself.", "care", False]]
    # Nobody else is told of searches or indexers.
    assert out["viewer"] == [["Looking goes on at 23:30", "", "care", False]]
    assert out["unknown"] == [
        ["Searches are used up for now", "It goes on by itself.", "care", False],
        ["Looking goes on by itself", "", "care", False],
    ]
    assert out["over"] == []
    assert [note[0] for note in out["beside"]] == ["Nothing can be filed", until]


def test_a_queue_a_full_disk_paused_goes_on_by_itself_and_leads_nowhere() -> None:
    [[title, line, tone, link]] = _run("usedUp")["full"]
    assert title == "Nothing is moving" and line.endswith("goes on by itself once there is room.")
    assert (tone, link) == ("care", False)


def test_a_title_no_search_of_which_has_ended_is_still_looked_for() -> None:
    out = _run("put_off")
    for who in ("admin", "viewer"):
        for told, said in out[who].items():
            assert said["pill"] == "Still looking", (who, told)
            assert said["facts"].endswith("Looks again at 23:30."), (who, told)
            assert "good copy" not in said["facts"], (who, told)
    seen = str(list(out["viewer"].values()))
    assert not any(w in seen for w in ("ndexer", "earches", "NZBGet", "disk"))
    assert out["admin"]["client_busy"]["facts"].startswith("NZBGet isn’t ready for it yet.")
    assert out["admin"]["disk_setup"]["facts"].startswith("mediaman is setting up a disk.")
    # It was searched for once, and only waits for more searches.
    assert out["before"] == "Still looking"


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
        line and note[2] == "/?you=downloads"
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

    assert turn["say"]["when"] == "Still looking"
    for facts in (turn["facts"], turn["viewers"]):
        assert facts.startswith("It’s looked for by itself when its turn comes."), facts


def test_what_cannot_be_filed_is_said_to_download_still_not_to_be_on_hold() -> None:
    out = _run("filing")
    assert out["say"]["when"] != "On hold" and "filed" in out["say"]["when"]
    assert out["say"]["pct"] is not None and "On hold" not in out["pill"]["text"]
    [[title, _]] = out["notes"]
    assert title == "Nothing can be filed"
    [[title, line]] = out["viewer"]
    assert "gets into the library" in title and "goes on" in line


def test_a_failed_copy_waiting_its_turn_says_it_failed_and_that_another_is_looked_for() -> None:
    out = _run("failedCopy")
    said = " ".join(
        [
            out["say"]["when"],
            out["say"]["sub"],
            out["facts"] if isinstance(out["facts"], str) else " ".join(out["facts"]),
        ]
    )
    assert out["say"]["when"] == "Still looking"
    assert "failed" in said and "turn comes" in said


def test_a_title_of_an_unwritable_folder_waits_for_an_admin_and_not_for_an_absent_disk() -> None:
    told = _run("unwritableFolder")
    words = "mediaman can’t write to the films folder. Check its permissions."
    assert (told["sub"], told["facts"]) == (words, words)
    assert told["viewers"] == "An admin has to look at the library first."


def test_a_size_under_a_gigabyte_is_said_in_megabytes() -> None:
    small, mixed, large, edge = _run("small")
    assert small.endswith("100 MB of 400 MB.")
    assert mixed.endswith("500 MB of 4 GB.")
    assert large.endswith("1.5 of 4 GB.")
    assert edge == "1 GB"


# A row is: big|short|read out|line|time|bar|part|ready|why.
_ROWS = {
    "one": [
        "12 min|12 min|12 minutes|Ready around 18:22|time|bar|||",
    ],
    "quick": [
        "Finding it…|Finding…|||||||",
    ],
    "fix": [],
    "season": [
        "40 min|40 min|40 minutes|Ready around 18:50|time|bar|Season 1|3 of 9 ready|",
    ],
    "three": [
        "Almost ready|Almost ready||||bar|||",
        "25 min|25 min|25 minutes|Ready around 18:35|time|bar|Season 1|2 of 6 ready|",
        "Waiting its turn|Waiting|||||||",
    ],
    "looking": [
        "Still looking|Still looking||Looks again tomorrow at 16:10|||||There are copies, but none fits your rules. Looking since Friday.",
        "Still looking|Still looking||Looks again tomorrow at 03:30|||||There are copies, but none fits your rules. Looking since 2 December 2025.",
        "Still looking|Still looking||Looks again tomorrow at 06:30|||||Nobody offers a copy yet. Looking since yesterday.",
        "At home from 14\xa0Jan|At home from 14\xa0Jan|||||||Not out to watch at home yet. mediaman gets it when it is.",
    ],
    "mixed": [
        "12 min|12 min|12 minutes|Ready around 18:22|time|bar|||",
        "25 min|25 min|25 minutes|Ready around 18:35|time|bar|Season 1|2 of 6 ready|",
        "Still looking|Still looking||Looks again tomorrow at 16:10|||||There are copies, but none fits your rules. Looking since Friday.",
    ],
    "broken": [
        "Still looking|Still looking||Looks again tomorrow at 16:10|||||The copy you chose was broken, so it was thrown away. mediaman is looking for another.",
    ],
    "mend": [
        "4 min|4 min|4 minutes|Ready around 18:14|time|bar|||",
        "Making room|Making room||11 GB still to free|||||",
    ],
    "empty": [],
    "disk": [
        "On hold|On hold||34% is here already||still|||",
        "On hold|On hold||8% is here already||still|Season 1|3 of 9 ready|",
    ],
    "quota": [
        "12 min|12 min|12 minutes|Ready around 18:22|time|bar|||",
        "Still looking|Still looking||Looks again tomorrow at 02:00|||||There are copies, but none fits your rules. Looking since Friday.",
    ],
    "away": [
        "12 min|12 min|12 minutes|Ready around 18:22|time|bar|||",
    ],
    "first": [
        "12 min|12 min|12 minutes|Ready around 18:22|time|bar|||",
    ],
    "out": [],
}


def test_every_moment_is_told_to_an_admin() -> None:
    told = _run("rowsAdmin")
    busy = told.pop("busy")
    assert told == _ROWS
    assert len(busy) == 20
    assert set(busy[4:]) >= {"Waiting its turn|Waiting|||||||"}


def test_a_viewer_is_told_the_same_time_and_no_more_of_why() -> None:
    told = _run("rowsViewer")
    assert told["one"] == _ROWS["one"]
    assert [row.split("|")[-1] for row in told["looking"]] == [
        "mediaman keeps looking by itself.",
        "mediaman keeps looking by itself.",
        "Not out to watch at home yet. mediaman gets it when it is.",
    ]
    assert told["mend"] == [_ROWS["mend"][0]]


def test_the_states_the_moments_do_not_have_and_the_little_words() -> None:
    assert _run("rowsEdge") == {
        "getting": ["Getting it", "", False],
        "hold": ["On hold", "Carries on by itself", False],
        "finished": ["Ready", "", True],
        "noTime": ["34%", "", False],
        "long": ["1 h 00", "Ready around 19:09", False],
        "filing": ["Can’t be filed yet", "", False],
        "filingAhead": ["34%", "Waits to be put in the library", False],
        "spentWhenOver": {"stopped": False, "unknown": False, "filing": False, "quota": ""},
        "days": ["on Friday", "on 20 January", "", ""],
        "numbers": ["1–3 and 5", "7 and 8", "4"],
    }


def _calls(*calls: list) -> list:
    return run_harness(HARNESS, "calls", json.dumps(calls))


_MOVING = {"stopped": False, "unknown": False, "filing": False, "quota": ""}


def _row(state: str, **more: object) -> dict:
    return {
        "kind": "film", "state": state, "percent": 0, "left": None, "size": None, "who": [],
        "mine": True, "press": "stop", "why": "", "none": "", "since": None, **more,
    }  # fmt: skip


def test_the_list_and_the_waits_give_a_long_download_the_same_minutes() -> None:
    films = [
        [
            ["say", {"kind": "film", "state": "downloading", "minutes": m, "can": []}],
            ["tell", _row("downloading", left=m * 60)],
        ]
        for m in (83, 605)
    ]
    said = _calls(*[call for film in films for call in film])
    assert [s.get("when", s.get("big")) for s in said] == ["1 h 23 min", "1 h 23", "10 h", "10 h"]


def test_from_ten_hours_on_the_time_is_read_out_as_it_is_shown() -> None:
    (told,) = _calls(["tell", _row("downloading", left=605 * 60)])
    assert (told["big"], told["said"]) == ("10 h", "10 hours")


def test_a_title_the_day_s_limit_holds_names_the_limit() -> None:
    (said,) = _calls(["saying", _row("room", held="limit"), _MOVING, True, False])
    assert "limit" in said


def test_each_state_is_one_sentence_and_a_viewer_is_told_no_reason() -> None:
    folder = {"folder": "films", "page": "/settings"}
    rows = [
        _row("finding"), _row("finding", hand=True), _row("waiting", percent=37),
        _row("getting"), _row("room"), _row("room", making=True), _row("hold", held_by="disk"),
        _row("hold", held_by="folder", asks=folder), _row("hold"), _row("downloading", percent=9),
        _row("placing"), _row("ready"), _row("later"), _row("looking", none="rules"),
        _row("looking", failed=True), _row("looking", hand_unfetched=True),
    ]  # fmt: skip
    said = _calls(*[["saying", row, _MOVING, True, False] for row in rows])
    assert said == [
        "Looking for a copy now. Most are found within a few minutes.",
        "Getting the copy you chose.",
        "A copy is found. It downloads when its turn comes. 37% is here already.",
        "It stopped for a moment. mediaman gets it going again by itself.",
        "There’s no room for it yet. It goes on once there is.",
        "Older titles are being cleared to make room for it.",
        "The library’s disk isn’t connected. It goes on once the disk is back.",
        "mediaman can’t write to the films folder. Check its permissions.",
        "It goes on by itself.",
        "Downloading. How long it takes isn’t known yet.",
        "Downloaded. It’s being put in its place.",
        "Ready to watch.",
        "mediaman gets it when it is out.",
        "There are copies, but none fits your rules.",
        "The last copy failed. mediaman looks for another.",
        "The copy you chose couldn’t be fetched. mediaman keeps looking.",
    ]
    held, away, gone = _calls(
        ["saying", _row("hold"), _MOVING, False, False],
        ["saying", _row("hold", held_by="disk"), _MOVING, False, False],
        ["saying", _row("looking", none="rules", failed=True), _MOVING, False, False],
    )
    assert held == "An admin has to look at the library first. This then goes on by itself."
    assert away == (
        "Part of the library isn’t connected right now. This goes on by itself once it is."
    )
    assert gone == "mediaman keeps looking by itself."
    stopped = {**_MOVING, "stopped": True}
    assert _calls(["saying", _row("downloading", percent=37), stopped, True, False]) == [
        "It goes on by itself once downloads do. 37% is here already."
    ]


def test_the_grey_line_says_a_viewer_no_size_room_chosen_copy_or_asker() -> None:
    size = {"done": 5 * 1073741824, "total": 14 * 1073741824}
    row = _row("downloading", percent=36, size=size, who=["Sam"], hand=True, why="person_copy")
    room = _row("room", room_bytes=3 * 1073741824)
    assert _calls(
        ["meta", row, _MOVING, True], ["meta", row, _MOVING, False],
        ["meta", room, _MOVING, True], ["meta", room, _MOVING, False],
    ) == [
        "36% · 5 of 14 GB · The copy you chose · The old one still plays · You and Sam asked",
        "36% · The old one still plays",
        "3 GB more is needed",
        "",
    ]  # fmt: skip


def test_an_almost_ready_title_stands_at_one_of_four_steps() -> None:
    at = {s: _calls(["steps", _row("placing", step=s), _MOVING, True])[0] for s in
          ("queued", "adding", "listing")}  # fmt: skip
    assert [[one["is"] for one in at[s]] for s in at] == [
        ["done", "now", "next", "next"],
        ["done", "done", "now", "next"],
        ["done", "done", "done", "now"],
    ]
    assert at["adding"][2]["words"] == "Adding it to your library"
    copying = _calls(["steps", _row("placing", step="adding", step_percent=41), _MOVING, True])[0]
    assert (copying[2]["words"], copying[2]["percent"]) == ("Copying it into your library", 41)
    assert _calls(["steps", _row("placing"), _MOVING, True]) == [[]]


def _eps(season: int, state: str, *numbers: int, **more: object) -> list[dict]:
    return [{"season": season, "n": n, "name": "", "state": state, **more} for n in numbers]


def _agenda(eps: list[dict]) -> list[list[str]]:
    lines = _calls(["agenda", _row("downloading", kind="show", eps=eps), _MOVING])[0]
    return [[one["label"], one["words"], one["right"]] for one in lines]


def test_a_show_says_which_episodes_are_almost_there_which_come_now_and_which_next() -> None:
    one = _agenda(
        _eps(3, "arriving", 4, step="unpacking", batch=0, percent=100)
        + _eps(3, "arriving", 5, batch=1, percent=20, left=360)
        + _eps(3, "waiting", 6, 7, 8)
    )
    assert one == [
        ["Almost", "Episode 4", "Unpacking"],
        ["Now", "Episode 5", "6 min"],
        ["Next", "Episodes 6–8", ""],
    ]
    together = _agenda(_eps(1, "arriving", 1, 2, 3, batch=0, left=1500))
    assert together == [["Now", "Episodes 1–3 together", "25 min"]]
    several = _agenda(
        _eps(2, "arriving", 5, batch=0, left=240)
        + _eps(2, "waiting", 6, 7)
        + _eps(3, "waiting", 1, 2)
    )
    assert several == [
        ["Now", "Season 2, episode 5", "4 min"],
        ["Next", "Season 2, episodes 6 and 7 and 2 more", ""],
    ]
    # Two packs: what follows the first is counted in episodes.
    packs = _agenda(
        _eps(1, "arriving", 1, 2, 3, 4, 5, batch=0) + _eps(2, "arriving", 1, 2, 3, 4, 5, 6, batch=1)
    )
    assert packs == [["Now", "Season 1, episodes 1–5 together and 6 more", ""]]
    # A server that tells no batch and no time: the episodes stand on one line.
    assert _agenda(_eps(1, "arriving", 1, 2)) == [["Now", "Episodes 1 and 2", ""]]


def test_no_time_is_given_of_episodes_while_the_library_cannot_be_written_to() -> None:
    eps = _eps(1, "arriving", 1, step="adding", batch=0) + _eps(1, "arriving", 2, batch=1, left=600)
    filing = {**_MOVING, "filing": True}
    lines = _calls(["agenda", _row("downloading", kind="show", eps=eps), filing])[0]
    assert [(line["label"], line["right"]) for line in lines] == [("Almost", ""), ("Now", "")]


def test_a_copy_that_is_found_and_waits_to_be_sent_is_not_said_to_be_looked_for() -> None:
    row = _row("finding", found=True)
    said, told = _calls(["saying", row, _MOVING, True, False], ["tell", row, _MOVING])
    assert said == "Found a copy. It starts as soon as the downloader takes it."
    assert (told["big"], told["short"]) == ("Starting soon", "Starting soon")
