"""The numbers of the AI features card in Settings: what the server renders, and
settings/ai_options.js run over it under node."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from mediaman.app_factory import _TEMPLATE_DIR
from tests.helpers.templates import with_app_globals
from tests.unit.web.test_settings_ai_card import _Spec

HARNESS = Path(__file__).parent / "js" / "settings_ai_options_harness.js"
_ENV = with_app_globals(Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True))


def _section(settings: dict, picks_people: int = 2) -> str:
    return _ENV.get_template("settings/_sec_general.html").render(
        settings=settings, timezones=[], ai_people=2, ai_picks_people=picks_people
    )


def _run(scenario: str, settings: dict | None = None, picks_people: int = 2) -> dict:
    parser = _Spec()
    parser.feed(_section(settings or {}, picks_people))
    result = subprocess.run(
        ["node", str(HARNESS), scenario],
        input=json.dumps(parser.root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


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
        "cost": "With these settings, about $1.60 a month: $1.20 for picks and $0.40 for search."
        " At most $9.00 if everyone uses every daily question and refresh.",
    }
    assert out["off"] == {
        "shut": True,
        "inert": True,
        "searchShut": False,
        "cost": "With these settings, about $0.40 a month for search."
        " At most $6.00 if everyone uses every daily question.",
    }
    assert out["on"] == {"shut": False, "inert": False}


def test_the_cost_says_whom_picks_are_priced_for_only_when_fewer_than_everyone() -> None:
    assert "priced for" not in _run("cost")["cost"]
    some = _run("cost", picks_people=1)["cost"]
    assert "Picks are priced for 1 of the 2 people: those who used mediaman in the last 14" in some
    assert "at least 5 titles" in some
    assert "No one gets picks yet" in _run("cost", picks_people=0)["cost"]


def test_the_most_says_it_holds_the_web_searches_and_that_openai_sets_them_no_limit() -> None:
    out = _run("cost")
    assert "web searches" not in out["cost"]
    assert out["claude"].endswith(
        "At most $9.00 if everyone uses every daily question and refresh, web searches included."
    )
    assert "At most about $9.00" in out["openai"] and "OpenAI sets no limit" in out["openai"]


def test_how_often_picks_are_made_is_chosen_and_the_line_says_what_happens() -> None:
    out = _run("every", {"ai_picks_every_days": 7})
    assert out["first"]["checked"] == ["Weekly"]
    assert out["first"]["line"] == "New picks are made once a week for each person."
    assert out["clicked"]["value"] == "3" and out["clicked"]["checked"] == ["Every 3 days"]
    assert out["clicked"]["line"] == (
        "New picks are made every 3 days for anyone whose watching changed, and at least once a week."
    )
    assert out["keyed"]["value"] == "7" and out["keyed"]["focused"] == "7"
    assert out["back"]["checked"] == ["Daily"] and out["back"]["line"].startswith(
        "New picks are made each day"
    )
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


def _more(html: str) -> str:
    start = html.index('<details class="fold-more aio-more" id="aio-more"')
    return html[start : html.index("</details>", start)]


def test_every_number_is_in_more_settings_and_the_rest_stays_in_view() -> None:
    html = _section({})
    more = _more(html)
    assert [key for key in _NUMBERS if f'id="{key}"' in more] == list(_NUMBERS)
    for kept in (
        'data-target="suggestions_enabled"',
        'id="aio-when"',
        "data-aio-every",
        'id="aio-cost"',
    ):
        assert kept in html and kept not in more, kept


def test_more_settings_is_shut_while_every_number_is_its_default() -> None:
    assert " open" not in _tag(_section({}), "aio-more")
    # A default stored as text is still the default.
    assert " open" not in _tag(_section({"ai_phrases": "6", "ai_picks_per_person": 14}), "aio-more")


def test_more_settings_is_served_open_when_any_number_is_off_its_default() -> None:
    for key in _NUMBERS:
        settings = {key: 3 if key == "ai_refresh_every_days" else 30}
        assert " open" in _tag(_section(settings), "aio-more"), key


def test_with_ai_recommendations_off_only_a_search_number_off_its_default_opens_it() -> None:
    off = {"suggestions_enabled": "false"}
    # The picks are hidden, so one of theirs changed would open the fold on search alone.
    assert " open" not in _tag(_section({**off, "ai_picks_per_person": 30}), "aio-more")
    assert " open" in _tag(_section({**off, "ai_phrases": 3}), "aio-more")


def test_a_number_refused_by_a_save_opens_more_settings() -> None:
    assert _run("refused") == {"before": False, "picks": False, "number": True}


def test_more_settings_reads_fewer_settings_where_it_is_served_open() -> None:
    def words(settings: dict) -> str:
        tag = _section(settings)
        start = tag.index('id="aio-more-toggle"')
        return (
            re.sub(r"<[^>]+>", "", tag[start : tag.index("</summary>", start)])
            .split(">")[-1]
            .strip()
        )

    assert words({}) == "More settings"
    assert words({"ai_phrases": 3}) == "Fewer settings"
