"""The numbers of AI in Settings: what the server renders, and
settings/ai_options.js run over it under node."""

from __future__ import annotations

import json
import re
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from mediaman.app import _TEMPLATE_DIR
from tests.helpers.node_batch import run_harness
from tests.helpers.templates import with_app_globals
from tests.unit.web.test_settings_ai_card import _Spec

HARNESS = Path(__file__).parent / "js" / "settings_ai_options_harness.js"
_ENV = with_app_globals(Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True))


def _section(settings: dict, picks_people: int = 2) -> str:
    return _ENV.get_template("settings/_sec_ai.html").render(
        settings=settings, timezones=[], ai_people=2, ai_picks_people=picks_people
    )


def _run(scenario: str, settings: dict | None = None, picks_people: int = 2) -> dict:
    parser = _Spec()
    parser.feed(_section(settings or {}, picks_people))
    return run_harness(HARNESS, scenario, input=json.dumps(parser.root))


def _tag(html: str, element_id: str) -> str:
    found = re.search(rf'<[a-z]+ [^>]*id="{element_id}"[^>]*>', html)
    assert found, element_id
    return found.group(0)


def test_each_number_is_served_with_its_range_its_unit_and_a_reset_only_off_its_default() -> None:
    html = _section({"ai_picks_per_person": 18, "ai_refreshes_per_day": 0})
    picks = _tag(html, "ai_picks_per_person")
    assert 'value="18"' in picks and 'min="6"' in picks and 'max="40"' in picks
    assert 'data-default="14"' in picks
    assert re.search(r'id="ai_refreshes_per_day-unit"[^>]*>Off<', html)
    resets = re.findall(r'data-aio-reset="(\w+)"[^>]*?( hidden)?>', html)
    assert [key for key, hidden in resets if not hidden] == [
        "ai_picks_per_person",
        "ai_refreshes_per_day",
    ]


def test_with_ai_recommendations_off_the_picks_are_served_shut_and_search_open() -> None:
    picks = _tag(_section({"suggestions_enabled": "false"}), "aio-picks")
    assert "is-shut" in picks and "inert" in picks
    assert "is-shut" not in _tag(_section({}), "aio-picks")


def test_the_model_of_the_picks_stands_between_what_shuts_with_ai_recommendations_off() -> None:
    html = _section({"suggestions_enabled": "false"})
    order = ['id="aio-picks"', 'data-aio-every="1"', 'data-job="picks"', 'id="aio-picks-more"']
    places = [html.index(part) for part in [*order, 'id="aio-more"']]
    assert places == sorted(places)
    parser = _Spec()
    parser.feed(html)

    def in_a_fold(node: list, inside: bool = False) -> list[bool]:
        inside = inside or "aio-fold" in node[1].get("class", "")
        own = [inside] if node[1].get("data-job") == "picks" else []
        return own + [f for c in node[2:] if isinstance(c, list) for f in in_a_fold(c, inside)]

    assert in_a_fold(parser.root) == [False]
    more = _tag(html, "aio-picks-more")
    assert "is-shut" in more and "inert" in more


def test_an_emptied_search_limit_goes_back_to_what_is_saved_a_zero_included() -> None:
    out = _run("emptied", {"ai_questions_per_day": 5, "ai_everyone_per_day": 250})
    assert out == {"questions": "0", "everyone": "250"}


def test_a_step_from_an_emptied_search_limit_counts_from_what_is_saved() -> None:
    out = _run("emptiedStep", {"ai_questions_per_day": 0, "ai_everyone_per_day": 250})
    assert out == {"questions": "1", "everyone": "249"}


def test_the_buttons_step_to_the_end_of_the_range_and_reset_brings_the_default_back() -> None:
    out = _run("steps")
    assert out["first"] == {
        "value": "14",
        "unit": "picks",
        "less": False,
        "more": False,
        "reset": "",
    }
    assert out["top"] == {
        "value": "40",
        "unit": "picks",
        "less": False,
        "more": True,
        "reset": "Reset to 14",
    }
    assert out["back"]["value"] == "14" and out["back"]["reset"] == ""
    # Each step that changed the number, and the reset, is an edit the save bar hears.
    assert out["edits"] == 27
    assert out["focused"] == "ai_picks_per_person"


def test_a_typed_number_is_held_to_its_range() -> None:
    out = _run("typed")
    assert (out["high"]["value"], out["high"]["more"]) == ("60", True)
    # Under the least while typed, as it may be the start of a number.
    assert out["typing"]["value"] == "3"
    assert out["low"]["value"] == "8"
    assert out["none"]["value"] == "24"


def test_the_keys_step_by_one_by_five_and_to_either_end() -> None:
    assert _run("keys") == {
        "Home": "1",
        "PageUp": "6",
        "ArrowUp": "7",
        "End": "50",
        "ArrowDown": "49",
        "PageDown": "44",
    }


def test_the_unit_is_said_for_one_and_off_for_none() -> None:
    assert _run("units") == {"one": ["person", "a day"], "off": ["Off", "Off"]}


def test_switching_ai_recommendations_off_shuts_the_picks_and_says_the_search_cost_alone() -> None:
    out = _run("off")
    assert out["was"] == {
        "shut": False,
        "cost": "With these settings, about $1.60 a month$1.20 for picks and $0.40 for search."
        " At most $9.00 if everyone uses every daily question and refresh.",
    }
    assert out["off"] == {
        "shut": True,
        "inert": True,
        "more": True,
        "searchShut": False,
        "cost": "With these settings, about $0.40 a monthFor search."
        " At most $6.00 if everyone uses every daily question.",
    }
    assert out["on"] == {"shut": False, "inert": False}


def test_the_cost_says_whom_picks_are_priced_for_only_when_fewer_than_everyone() -> None:
    assert "priced for" not in _run("cost")["cost"]
    some = _run("cost", picks_people=1)["cost"]
    assert "Picks are priced for 1 of the 2 people: those who used mediaman in the last 14" in some
    assert "at least 5 titles" in some
    assert "No one gets picks yet" in _run("cost", picks_people=0)["cost"]


def test_how_often_picks_are_made_is_chosen_and_put_back() -> None:
    out = _run("every", {"ai_picks_every_days": 7})
    assert out["first"]["checked"] == ["Weekly"]
    assert out["clicked"]["value"] == "3" and out["clicked"]["checked"] == ["Every 3 days"]
    assert out["keyed"]["value"] == "7" and out["keyed"]["focused"] == "7"
    assert out["back"]["checked"] == ["Daily"]
    # The thumb slides under the one chosen, and each choice is an edit the save bar hears.
    assert [out[k]["thumb"] for k in ("clicked", "keyed", "back")] == [1, 2, 0]
    assert out["edits"] == ["ai_picks_every_days", "ai_picks_every_days"]


def test_a_stored_choice_not_offered_is_served_as_daily() -> None:
    html = _section({"ai_picks_every_days": 5})
    assert 'value="1"' in _tag(html, "ai_picks_every_days")
    assert re.search(r'data-aio-every="1" aria-checked="true"', html)


def test_values_put_back_without_an_event_are_drawn_when_told() -> None:
    out = _run("sync")
    assert (out["changed"]["value"], out["changed"]["reset"]) == ("7", "Reset to 6")
    assert (out["back"]["value"], out["back"]["reset"]) == ("6", "")


def test_the_history_offers_its_default_back_once_changed() -> None:
    out = _run("history")
    assert (out["value"], out["reset"]) == ("51", "Reset to 50")


_NUMBERS = (
    "ai_picks_per_person",
    "ai_people_per_scan",
    "ai_history_titles",
    "ai_refresh_every_days",
    "ai_refreshes_per_day",
    "ai_answer_titles",
    "ai_phrases",
)


def _fold(html: str, fold: str) -> str:
    start = html.index(f'<details class="fold-more aio-more" id="{fold}"')
    return html[start : html.index("</details>", start)]


def test_each_number_waits_in_its_part_s_fold_and_the_rest_stays_in_view() -> None:
    html = _section({})
    picks, search = _fold(html, "aio-more"), _fold(html, "aio-more-search")
    assert [key for key in _NUMBERS if f'id="{key}"' in picks] == list(_NUMBERS[:5])
    in_search = ("ai_everyone_per_day", "ai_answer_titles", "ai_phrases")
    assert all(f'id="{key}"' in search for key in in_search)
    for kept in (
        'data-target="suggestions_enabled"',
        "data-aio-every",
        'id="ai_questions_per_day"',
        'id="ai_monthly_budget"',
        'id="aio-cost"',
    ):
        assert kept in html and kept not in picks + search, kept


def test_the_two_limits_of_search_are_steppers_with_no_reset() -> None:
    html = _section({"ai_questions_per_day": 7, "ai_everyone_per_day": 250})
    for key, value, most in (("ai_questions_per_day", 7, 200), ("ai_everyone_per_day", 250, 500)):
        tag = _tag(html, key)
        assert 'class="aio-step-v"' in tag and f'value="{value}"' in tag and f'max="{most}"' in tag
        assert f'data-aio-reset="{key}"' not in html


def test_both_folds_are_served_shut_even_where_a_number_is_off_its_default() -> None:
    html = _section(dict.fromkeys(_NUMBERS, 30))
    for fold in ("aio-more", "aio-more-search"):
        assert " open" not in _tag(html, fold), fold


def test_a_fold_is_shut_on_load_even_if_it_was_open() -> None:
    assert _run("shutOnLoad", {"ai_phrases": 3}) == {"open": False}


def test_a_number_refused_by_a_save_opens_the_fold_it_is_in() -> None:
    assert _run("refused") == {
        "outside": [False, False],
        "search": [False, True],
        "picks": [True, True],
    }
