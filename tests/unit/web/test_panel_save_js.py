"""The panel's saving, run under node against a made-up server and a clock the test moves."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mediaman.domain.ai.budget import DEFAULT as AI_BUDGET
from mediaman.domain.ai.options import OPTIONS as AI_OPTIONS
from mediaman.domain.ai.options import PICKS_EVERY_DAYS
from mediaman.domain.eviction import config as eviction
from mediaman.web.repository.search_assist import DAILY_LIMITS
from mediaman.web.repository.settings import SECRET_FIELDS
from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "panel_save_harness.js"

#: Each change that may let a title go, those that ask for less too: one may have stopped the line.
KINDS = [
    "eviction on",
    "more to keep free",
    "a higher limit",
    "the limit off",
    "unrecoverable too",
    "a library ticked",
    "a folder set",
    "a folder changed",
    "less to keep free",
    "only what comes back",
    "a library unticked",
    "a folder cleared",
]
WAYS = ["put", "through", "undo put", "undo through"]


def _run(scenario: str, **args):
    return run_harness(HARNESS, scenario, json.dumps(args))


def _gate(kind: str, way: str, answer: str, *, yes: bool):
    return _run("gate", kind=kind, way=way, answer=answer, yes=yes)


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("kind", KINDS)
def test_nothing_that_evicts_is_sent_without_a_yes_unless_nothing_would_go(
    kind: str, way: str
) -> None:
    for answer in ("two", "fail", "late", "unknown", "malformed"):
        got = _gate(kind, way, answer, yes=False)

        assert got["asked"] == 1 and got["sent"] == 0, (answer, got)
        assert got["early"]["sent"] == 0, (answer, got)
        assert got["posted"], (answer, got)
    said_none = _gate(kind, way, "none", yes=False)
    assert said_none["asked"] == 0 and said_none["sent"] == 1, said_none


@pytest.mark.parametrize("kind", ["less to keep free", "more to keep free"])
def test_the_control_rests_while_what_would_go_is_worked_out(kind: str) -> None:
    assert _gate(kind, "put", "late", yes=False)["resting"] == [True, False]


@pytest.mark.parametrize("way", ["put", "undo put"])
def test_a_yes_saves_and_a_no_leaves_the_earlier_value_standing(way: str) -> None:
    yes = _gate("more to keep free", way, "two", yes=True)
    no = _gate("more to keep free", way, "two", yes=False)

    assert yes["sent"] == 1 and yes["stored"]["keep_free_gb"] == 400
    assert no["sent"] == 0 and no["stored"]["keep_free_gb"] == 100 and no["shown"] == 100


def test_a_no_to_a_save_by_another_route_puts_the_page_back() -> None:
    yes = _gate("more to keep free", "through", "two", yes=True)
    no = _gate("more to keep free", "through", "two", yes=False)

    assert yes["sent"] == 1 and not yes["reverted"]
    assert no["sent"] == 0 and no["reverted"]


def test_a_no_to_the_undo_of_another_route_leaves_what_was_saved() -> None:
    yes = _gate("more to keep free", "undo through", "two", yes=True)
    no = _gate("more to keep free", "undo through", "two", yes=False)

    assert yes["sent"] == 1 and yes["reverted"]
    assert no["sent"] == 0 and not no["reverted"]


@pytest.mark.parametrize(
    "answer",
    [
        "no figure for today",
        "more today than at all",
        "a count and no names",
        "titles it does not tell apart",
        "names and a count of none",
        "no size",
        "known in words",
        "nothing",
    ],
)
def test_an_answer_that_cannot_be_trusted_is_asked_about(answer: str) -> None:
    got = _gate("more to keep free", "put", answer, yes=False)

    assert got["asked"] == 1 and got["sent"] == 0
    assert "can’t tell" in got["body"]


def test_an_answer_not_yet_come_holds_the_question_and_the_save_back() -> None:
    got = _gate("eviction on", "put", "late", yes=True)

    assert got["early"] == {"asked": 0, "sent": 0}
    assert got["asked"] == 1 and got["sent"] == 1
    assert "can’t tell" in got["body"]


def test_eviction_off_or_a_lower_limit_asks_nothing() -> None:
    assert _run("lessNeverAsks") == {"asked": 0, "posts": 0, "puts": 3}


def test_the_question_names_three_the_rest_the_size_and_how_many_go_today() -> None:
    body = _run("question", answer="many")["text"]

    for part in ("Monsoon Hotel", "Neon Pastoral", "Snowblind", "2 more", "61 GB", "3 of them"):
        assert part in body


@pytest.mark.parametrize(
    ("disks", "today", "words"),
    [
        (
            ["Films"],
            0,
            "Eviction has stopped on the Films disk and goes on once its space comes back."
            " Its titles may then go at once.",
        ),
        (
            ["Films", "TV"],
            1,
            "Eviction has stopped on the Films and TV disks and goes on once their space comes"
            " back. Their titles may then go at once. At least 1 of them goes today.",
        ),
    ],
)
def test_the_question_says_on_which_disks_eviction_has_stopped_and_that_it_goes_on(
    disks: list[str], today: int, words: str
) -> None:
    answer = {
        "known": True,
        "count": 2,
        "ids": ["1", "2"],
        "bytes": 3 * 2**30,
        "titles": [{"title": "Snowblind"}, {"title": "Neon Pastoral"}],
        "today": {"count": today},
        "stopped": disks,
    }

    body = _run("question", answer=answer)["text"]

    assert body == "Snowblind and Neon Pastoral would go, 3 GB. " + words


def test_an_estimate_is_told_as_one() -> None:
    asked = _run("question", answer="estimate")

    assert "about 13 titles" in asked["title"] and "about 130 GB" in asked["text"]


def test_what_the_page_already_showed_is_not_asked_twice_but_an_unknown_one_is() -> None:
    assert _run("seen", answer="two") == {"asked": 0, "stored": 400}
    assert _run("seen", answer="unknown")["asked"] == 1


@pytest.mark.parametrize("now", ["many", "others", "bigger", "fail", "unknown"])
def test_what_the_page_showed_is_no_yes_to_anything_else_or_to_not_knowing(now: str) -> None:
    assert _run("seen", answer="two", now=now) == {"asked": 1, "stored": 100}


def test_what_the_page_showed_is_a_yes_to_fewer() -> None:
    fewer = {
        "count": 1,
        "ids": ["2"],
        "titles": [{"title": "Neon Pastoral"}],
        "today": {"count": 1},
    }

    assert _run("seen", answer="two", over=fewer) == {"asked": 0, "stored": 400}


@pytest.mark.parametrize(
    ("now", "asked"),
    [
        ({"ids": ["1"], "bytes": 2**30}, 0),
        ({"ids": ["2"], "bytes": 2**30}, 1),
        ({"ids": ["1"], "bytes": 2 * 2**30}, 1),
    ],
    ids=["the same", "one that was going anyway goes sooner", "grown"],
)
def test_what_the_page_showed_is_a_yes_only_to_what_it_said_goes_sooner(
    now: dict, asked: int
) -> None:
    # Of two titles listed, the first goes because of the amount and the second would anyway.
    shown = {"sooner": ["1"], "sooner_bytes": 2**30}
    over = {"count": 1, "titles": [{"title": "Snowblind"}], "today": {"count": 1}, **now}

    assert _run("seen", answer="two", shown=shown, over=over)["asked"] == asked


@pytest.mark.parametrize("reauth", [False, True])
def test_a_yes_is_asked_for_again_where_more_would_go_by_the_time_it_is_sent(reauth: bool) -> None:
    # With "Confirm it's you" the first yes still holds as the save is first sent.
    answers = ["two", "two", "many"] if reauth else ["two", "many"]

    no = _run("lateYes", answers=answers, reauth=reauth)
    yes = _run("lateYes", answers=answers, reauth=reauth, yes=[True, True])

    assert no["asked"] == ["Save and evict 2 titles?", "Save and evict 5 titles?"]
    assert no["stored"] == no["shown"] == 100 and no["errors"] == []
    assert yes["asked"] == no["asked"] and yes["stored"] == 400


@pytest.mark.parametrize("now", ["others", "bigger"])
@pytest.mark.parametrize("reauth", [False, True])
def test_a_yes_is_asked_for_again_where_as_many_would_go_but_not_the_same(
    now: str, reauth: bool
) -> None:
    answers = ["two", "two", now] if reauth else ["two", now]

    no = _run("lateYes", answers=answers, reauth=reauth)
    yes = _run("lateYes", answers=answers, reauth=reauth, yes=[True, True])

    assert len(no["asked"]) == 2 and no["stored"] == 100
    assert len(yes["asked"]) == 2 and yes["stored"] == 400


@pytest.mark.parametrize("reauth", [False, True])
def test_a_yes_still_true_is_asked_for_once_and_the_control_is_busy_at_each_check(
    reauth: bool,
) -> None:
    same = _run("lateYes", answers=["two"], reauth=reauth)
    got = _run("lateYes", answers=["many", "two"], reauth=reauth)

    assert same["asked"] == ["Save and evict 2 titles?"] and same["stored"] == 400
    assert got["asked"] == ["Save and evict 5 titles?"] and got["stored"] == 400
    assert got["busy"] == [True] * (3 if reauth else 2) and got["resting"] is False


def test_a_save_refused_again_after_a_password_is_checked_again_before_it_is_sent() -> None:
    # More would go only by the time of the second password.
    answers = ["two", "two", "two", "many"]

    got = _run("realReauth", answers=answers, refusals=2, proofs=2, yes=[True, False])

    assert got["asked"] == ["Save and evict 2 titles?", "Save and evict 5 titles?"]
    assert got["dialogs"] == 2 and got["puts"] == 2
    assert got["stored"] == 100 and got["result"] == {"saved": False}


def test_a_save_that_is_always_refused_ends_as_the_password_is_not_given() -> None:
    got = _run("realReauth", answers=["none"] * 9, refusals=99, proofs=2, yes=[])

    assert got["dialogs"] == got["puts"] == 3  # each save after the first follows a password
    assert got["result"] == {"saved": False} and got["errors"] == []


def test_a_yes_to_not_knowing_is_asked_for_once() -> None:
    got = _run("lateYes", answers=["fail", "many"], reauth=True)

    assert len(got["asked"]) == 1 and got["stored"] == 400


def test_a_nothing_the_page_already_showed_is_asked_again() -> None:
    assert _run("seen", answer="none", now="two")["asked"] == 1
    assert _run("seen", answer="none", now="none") == {"asked": 0, "stored": 400}


def test_what_evicts_is_judged_by_what_the_server_holds_now() -> None:
    assert _run("staleRead") == {"asked": 1, "stored": 20}


def test_a_save_said_to_evict_in_unknown_terms_is_asked_about() -> None:
    assert _run("unreadTerms") == {"asked": 1, "sent": []}


@pytest.mark.parametrize(
    ("put", "words"),
    [
        (
            {"status": 422, "data": {"detail": [{"text": "Choose a day."}]}},
            "Choose a day.",
        ),
        ({"status": 403, "data": {}}, "admin access"),
        ({"status": 429, "data": {}}, "Try again in a minute."),
        (
            {"status": 429, "data": {"message": "Try again in 5 hours.", "retry_after": 18000}},
            "5 hours",
        ),
    ],
)
def test_a_refused_save_puts_the_saved_value_back_and_says_why(put: dict, words: str) -> None:
    got = _run("refusal", put=put)

    assert got["result"] == {"saved": False}
    assert got["shown"] == ["mon"] and got["stored"] == "mon"
    assert len(got["errors"]) == 1 and words in got["errors"][0]
    assert got["said"] == []


def test_turning_down_confirm_its_you_puts_the_old_value_back_without_a_message() -> None:
    got = _run("refusal", put="reauth", confirms=False)

    assert got["shown"] == ["mon"] and got["errors"] == [] and got["said"] == []
    assert got["stored"] == "mon"


def test_offline_keeps_the_control_at_rest_until_the_server_says_what_it_holds() -> None:
    got = _run("refusal", put="lostNot", get=["silent"])

    assert got["waiting"] == {"shown": [], "resting": [True]}
    assert got["shown"] == ["mon"] and got["resting"] == [True, False]
    assert len(got["errors"]) == 1 and got["puts"] == 1


@pytest.mark.parametrize(
    ("put", "stands", "said", "errors"),
    [("lostStored", "tue", ["Tuesday"], 0), ("lostNot", "mon", [], 1)],
)
def test_a_lost_answer_shows_a_value_only_once_the_server_has_said_which(
    put: str, stands: str, said: list, errors: int
) -> None:
    got = _run("lostThenAnswered", put=put)

    assert got["waiting"] == {"shown": [], "resting": [True], "said": 0, "errors": 0}
    assert got["shown"] == [stands] and got["values"] == stands
    assert got["said"] == said and len(got["errors"]) == errors


def test_a_lost_secret_that_cannot_be_read_back_says_it_may_have_been_stored() -> None:
    got = _run("secret", before="old", put="lostStored", value="new")

    assert got["result"] == {"saved": False, "maybe": True}
    assert "may have the new key" in got["errors"][0] and got["said"] == []


def test_a_first_secret_whose_answer_was_lost_is_known_to_be_stored() -> None:
    got = _run("secret", before="", put="lostStored", value="new")

    assert got["result"] == {"saved": True} and got["errors"] == []


def test_a_saved_secret_is_never_held_and_has_no_undo() -> None:
    got = _run("secret", before="old", value="new")

    assert got["values"] == "****" and got["shown"] == ["****"]
    assert got["undo"] == [False]


def test_the_mask_or_a_blank_is_never_sent_for_a_secret() -> None:
    assert _run("keptSecrets", keys=sorted(SECRET_FIELDS)) == []


def test_a_setting_no_page_named_is_refused_out_loud() -> None:
    got = _run("unnamed")

    assert got["result"] == {"saved": False} and got["puts"] == []
    assert got["errors"] == 1 and "scan_time" in got["logged"][0]
    assert got["shown"] == [{"scan_day": "mon", "scan_time": "09:00"}]


def test_presses_close_together_are_one_put_and_a_value_put_back_sends_nothing() -> None:
    got = _run("steppers")

    assert got["before"] == 0
    assert got["stepper"] == [{"daily_limit_gb": 400}]
    assert got["together"] == [{"scan_day": "tue", "scan_time": "10:00"}]
    assert got["flicked"] == []
    assert got["left"] == 1


@pytest.mark.parametrize("refuse", [False, True])
def test_saves_go_one_after_another_and_the_newer_change_keeps_its_control(refuse: bool) -> None:
    got = _run("oneAfterAnother", refuse=refuse)

    assert got["whileOut"] == 1
    assert got["puts"] == ["tue", "wed"] and got["stored"] == "wed"
    assert got["shown"] == ["wed"]


def test_undo_puts_back_the_value_before_the_last_change_and_only_that() -> None:
    got = _run("undo")

    assert got["stored"] == "tue" and got["shown"] == "tue"
    assert "undo" not in got["last"]
    assert got["neverSaved"] == "09:00"
    assert got["changedSince"] == "sat"
    assert got["without"] is False


def test_an_undo_leaves_what_another_device_has_saved_since() -> None:
    got = _run("undoAfterAnother")

    assert got["stored"] == "fri" and got["shown"] == "fri"
    assert got["puts"] == 1
    assert got["last"] == "Nothing to undo: it has been changed since."


def test_undos_pressed_one_upon_another_each_put_their_own_back() -> None:
    got = _run("quickUndos")

    assert got == {"stored": {"scan_day": "mon", "scan_time": "09:00"}, "errors": []}


@pytest.mark.parametrize(
    "put", [{"status": 422, "data": {}}, {"status": 429, "data": {}}, "reauth", "lostNot"]
)
def test_an_undo_that_is_not_taken_leaves_the_saved_value_showing(put) -> None:
    got = _run("undoRefused", put=put)

    assert got["stored"] == "tue" and got["shown"] == "tue"
    assert got["errors"] == (0 if put == "reauth" else 1)


def test_libraries_go_with_the_list_they_were_changed_from_and_undo_keeps_anothers() -> None:
    got = _run("libraries")

    assert got["sent"] == {"plex_libraries": ["1", "2"], "plex_libraries_base": ["1"]}
    assert got["stored"] == ["1", "9", "2"]
    assert got["undone"] == ["1", "9"]


def test_a_save_by_another_route_says_so_and_its_undo_shows_the_earlier_value() -> None:
    got = _run("through")

    assert got["calls"] == ["send", "back", "revert"]
    assert got["result"] == {"saved": True} and got["said"][0] == "Saved for bob"


@pytest.mark.parametrize(
    ("args", "calls", "result"),
    [
        ({"fail": {"status": 422, "message": "No."}}, ["send", "revert"], {"saved": False}),
        ({"fail": {"status": 500}}, ["send"], {"saved": False, "unsure": True}),
        ({"fail": {"status": 500}, "ask": False}, ["send", "revert"], {"saved": False}),
        ({"fail": {"status": 500}, "ask": True}, ["send", "back", "revert"], {"saved": True}),
    ],
)
def test_a_save_by_another_route_that_is_not_answered_well(
    args: dict, calls: list, result: dict
) -> None:
    got = _run("through", **args)

    assert got["calls"] == calls and got["result"] == result


def test_the_settings_are_read_again_once_the_panel_has_closed() -> None:
    assert _run("reread") == {"stepped": "mon", "reopened": "fri"}


def test_the_settings_are_read_anew_once_mediaman_answers_again_and_no_change_is_lost() -> None:
    assert _run("answersAgain") == {
        "stepped": "mon",
        "day": "fri",
        "libraries": ["1", "9", "2"],
        "stored": ["1", "9", "2"],
        "puts": 1,
    }


def test_a_setting_never_saved_reads_as_what_the_server_goes_by() -> None:
    got = _run("defaults")

    assert got["keep_free_gb"] == eviction.DEFAULT_KEEP_FREE_GB
    assert got["daily_limit_gb"] == eviction.DEFAULT_DAILY_LIMIT_GB
    assert got["eviction_mode"] == eviction.DEFAULT_MODE
    assert got["ai_monthly_budget"] == AI_BUDGET
    assert got["ai_picks_every_days"] == PICKS_EVERY_DAYS[0]
    assert {k: got[k] for k in AI_OPTIONS} == {k: v[0] for k, v in AI_OPTIONS.items()}
    assert {k: got[k] for k in DAILY_LIMITS} == {k: v[0] for k, v in DAILY_LIMITS.items()}
