"""Settings' integration cards and the buttons around them: names, words and folds.

The scripts run under node against the fake DOM (js/settings_cards_harness.js); the
markup is the real template rendered; the styles are read from the sheets.
"""

from __future__ import annotations

import json
import re
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import jinja2
import pytest

from tests.helpers.templates import with_app_globals
from tests.unit.web._css import px, rules, style

WEB = Path(__file__).resolve().parents[3] / "src/mediaman/web"
JS = Path(__file__).parent / "js"
PANELS = "_settings_pg_panels.css"
_VOID = {"input", "br", "img", "hr", "meta", "link", "use"}


def _node(harness: str, scenario: str, *args: str):
    result = subprocess.run(
        ["node", str(JS / harness), scenario, *args],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return json.loads(result.stdout)


def _cards(scenario: str, *args: str):
    return _node("settings_cards_harness.js", scenario, *args)


def _integrations() -> str:
    env = with_app_globals(
        jinja2.Environment(loader=jinja2.FileSystemLoader(WEB / "templates"), autoescape=True)
    )
    return env.get_template("settings/_sec_integrations.html").render(settings={})


class _Tree(HTMLParser):
    """Each element with its attributes and the elements open around it."""

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[dict[str, str | None]] = []
        self.seen: list[tuple[dict[str, str | None], list[dict[str, str | None]]]] = []

    def handle_starttag(self, tag, attrs):
        el = {"tag": tag, **dict(attrs)}
        self.seen.append((el, list(self.stack)))
        if tag not in _VOID:
            self.stack.append(el)

    def handle_endtag(self, tag):
        if tag not in _VOID and self.stack:
            self.stack.pop()

    def find(self, test):
        return [(el, around) for el, around in self.seen if test(el)]


def _tree() -> _Tree:
    tree = _Tree()
    tree.feed(_integrations())
    return tree


def _has_class(el, name: str) -> bool:
    return name in (el.get("class") or "").split()


# The TMDB card


def test_the_tmdb_card_asks_only_for_the_read_token_the_app_uses() -> None:
    html = _integrations()
    assert 'id="tmdb_api_key"' not in html
    assert 'id="tmdb_read_token"' in html


def test_a_save_no_longer_sends_the_tmdb_api_key() -> None:
    keys = _node("settings_harness.js", "payloadKeys")
    assert "tmdb_read_token" in keys
    assert "tmdb_api_key" not in keys


# Sync now


def test_a_passing_test_that_proves_less_says_what_is_still_unchecked() -> None:
    note = "Amazon SES took the keys and the region."
    out = _cards("passNote", json.dumps({"ok": True, "message": note}))
    assert out == {"pill": "Connected", "said": [["toast", note]]}
    assert _cards("passNote", json.dumps({"ok": True}))["said"] == []


def test_sync_now_says_how_many_items_synced() -> None:
    out = _cards("sync", json.dumps({"ok": True, "synced": 1204, "errors": 0, "removed": 0}))
    assert out["shown"] == "Synced ✓"
    assert [kind for kind, _ in out["said"]] == ["success"]
    assert "1,204 items" in out["said"][0][1]
    assert out["after"] == "Sync now"


def test_sync_now_with_nothing_synced_says_so_and_where_to_choose_libraries() -> None:
    out = _cards("sync", json.dumps({"ok": True, "synced": 0, "errors": 0, "removed": 0}))
    assert out["shown"] == "0 synced"
    (kind, words), *_ = out["said"]
    assert kind != "success"
    assert "Nothing synced" in words and "Libraries & Paths" in words


@pytest.mark.parametrize(("synced", "start"), [(10, "Synced 10 items"), (0, "Nothing synced")])
def test_sync_now_counts_what_failed(synced: int, start: str) -> None:
    out = _cards("sync", json.dumps({"ok": True, "synced": synced, "errors": 3, "removed": 0}))
    assert out["shown"] == "3 failed"
    assert out["said"][0][0] == "error"
    assert out["said"][0][1].startswith(start) and "3 failed" in out["said"][0][1]


# The cards' headers and buttons


def test_no_card_header_is_a_button_holding_another_button() -> None:
    tree = _tree()
    buttons = tree.find(lambda el: el["tag"] == "button" or el.get("role") == "button")
    assert buttons
    for _, around in buttons:
        assert not any(a["tag"] == "button" or a.get("role") == "button" for a in around)


def test_each_cards_title_is_the_button_that_folds_it() -> None:
    tree = _tree()
    folds = tree.find(lambda el: _has_class(el, "intg-fold"))
    assert len(folds) == 9
    for fold, around in folds:
        assert fold["tag"] == "button" and fold.get("aria-expanded") == "false"
        assert fold["aria-controls"].startswith("intg-body-")
        assert around[-1]["tag"] == "h3"
    assert tree.find(lambda el: el.get("id") == "intg-body-sonarr")


def test_each_test_button_is_named_for_its_service() -> None:
    names = {
        el["data-test-service"]: el.get("aria-label")
        for el, _ in _tree().find(lambda el: "data-test-service" in el)
    }
    assert names["sonarr"] == "Test Sonarr"
    assert names["email"] == "Test Email"
    # The AI card tests the key it shows, beside that key.
    assert len(names) == 8


def test_the_server_has_no_card_since_its_size_comes_from_docker() -> None:
    tree = _tree()
    assert not tree.find(
        lambda el: el.get("id") in ("intg-server", "server_memory_gb", "server_cores")
    )
    assert ">Server</button>" not in _integrations()


SERVICES = ["plex", "sonarr", "radarr", "nzbget", "docker", "email", "ai", "tmdb", "omdb"]
# Email wears its provider's mark: Mailgun's, while no other provider has been chosen.
MARKS = {"email": "mailgun"}


def _logos() -> set[str]:
    sprite = (WEB / "templates/settings/_logos.html").read_text(encoding="utf-8")
    return set(re.findall(r'<symbol id="([^"]+)"', sprite))


def test_each_card_shows_its_service_s_logo_not_a_letter() -> None:
    tree = _tree()
    for service in SERVICES:
        card = next(el for el, _ in tree.find(lambda el, s=service: el.get("id") == f"intg-{s}"))
        uses = [
            el["href"]
            for el, around in tree.find(lambda el: el["tag"] == "use")
            if card in around and any(_has_class(a, "glyph") for a in around)
        ]
        assert uses == [f"#logo-{MARKS.get(service, service)}"], service
    # A tile holds its mark and no letters.
    assert not re.search(r'class="glyph[^"]*"[^>]*>\s*\w', _integrations())
    # The AI and Email cards draw each provider's glyph on its choice.
    assert {f"logo-{s}" for s in SERVICES} | {
        "logo-mailgun",
        "logo-openai",
        "logo-claude",
        "logo-ses",
        "logo-smtp",
    } == _logos()


def test_the_overview_shows_every_service_s_logo_and_links_to_its_row() -> None:
    env = with_app_globals(
        jinja2.Environment(loader=jinja2.FileSystemLoader(WEB / "templates"), autoescape=True)
    )
    html = env.get_template("settings/_sec_overview.html").render(settings={})
    assert sorted(re.findall(r'data-ov-service="(\w+)"', html)) == sorted(SERVICES)
    for service in SERVICES:
        tile = html[html.index(f'data-ov-service="{service}"') :]
        tile = tile[: tile.index("</li>")]
        assert f'href="#intg-{service}"' in tile, service
        assert f'href="#logo-{MARKS.get(service, service)}"' in tile, service
        # Each is listed once, on the services card and not again under Extras.
        assert html.count(f'href="#intg-{service}"') == 1, service
    assert "OMDB" not in html


@pytest.mark.parametrize(
    ("saved", "listed"),
    [
        ({}, True),
        ({"eviction_mode": "off"}, True),
        ({"eviction_mode": "trial"}, True),
        ({"eviction_mode": "on"}, False),
        ({"eviction_mode": '"ON"'}, False),
        ({"radarr_url": "http://radarr", "radarr_api_key": "k"}, False),
        ({"sonarr_url": "http://sonarr", "sonarr_api_key": "k"}, False),
        ({"radarr_url": "http://radarr"}, True),
        (
            {"radarr_url": "http://radarr", "radarr_api_key": "k", "eviction_mode": "off"},
            True,
        ),
        (
            {"sonarr_url": "http://sonarr", "sonarr_api_key": "k", "eviction_mode": "trial"},
            True,
        ),
        ({"radarr_url": "http://radarr", "radarr_api_key": "k", "eviction_mode": "soon"}, False),
    ],
)
def test_extras_offers_to_turn_on_cleanup_only_when_eviction_is_effectively_off_by(saved, listed):
    env = with_app_globals(
        jinja2.Environment(loader=jinja2.FileSystemLoader(WEB / "templates"), autoescape=True)
    )

    html = env.get_template("settings/_sec_overview.html").render(settings=saved)

    assert ('aria-label="Turn on Cleanup"' in html) is listed


@pytest.mark.parametrize(
    ("saved", "shown", "mark"),
    [
        ({}, "mailgun", "mailgun"),
        ({"mail_provider": "mailgun"}, "mailgun", "mailgun"),
        ({"mail_provider": "ses"}, "ses", "email"),
        ({"mail_provider": "smtp"}, "smtp", "email"),
    ],
)
def test_the_email_card_shows_the_fields_and_mark_of_its_provider(saved, shown, mark) -> None:
    env = with_app_globals(
        jinja2.Environment(loader=jinja2.FileSystemLoader(WEB / "templates"), autoescape=True)
    )
    html = env.get_template("settings/_sec_integrations.html").render(settings=saved)
    rows = re.findall(
        r'<div class="fld-row[^"]*"\s+data-shown-by="mail_provider"\s+data-shown-for="(\w+)"( hidden)?',
        html,
    )
    assert {p for p, hidden in rows if not hidden} == {shown}
    assert {p for p, _ in rows} == {"mailgun", "ses", "smtp"}
    assert re.search(rf'<input type="hidden" id="mail_provider" value="{shown}"', html)
    card = html[html.index('id="intg-email"') :]
    cards = card[: card.index('id="intg-ai"')]
    assert re.findall(r'data-prov="(\w+)"[^>]*\s+aria-checked="true"', cards) == [shown]
    assert card.index(f'href="#logo-{mark}"') < card.index("intg-card-bd")
    overview = env.get_template("settings/_sec_overview.html").render(settings=saved)
    tile = overview[overview.index('data-ov-service="email"') :]
    assert tile.index(f'href="#logo-{mark}"') < tile.index("</li>")


def test_a_connected_service_is_a_dot_named_connected_with_no_words() -> None:
    out = _cards("dots")
    assert out["ok"] == {
        "shown": True,
        "role": "img",
        "name": "Connected",
        "tip": "Connected",
        "word": None,
        "quiet": False,
    }
    # Still being checked, it says nothing beside its dot either.
    assert out["testing"]["word"] is None and out["testing"]["name"] == "Testing…"


def test_a_service_with_a_problem_says_it_in_words_beside_its_dot() -> None:
    out = _cards("dots")
    for tone, word in (
        ("err", "Not answering"),
        ("refused", "Key refused"),
        ("warn", "Rate limited"),
        ("off", "Not set up"),
    ):
        assert out[tone]["word"] == word, tone
        assert out[tone]["shown"] and out[tone]["tip"] == word


def test_an_optional_service_left_unset_says_so_quietly_on_its_card() -> None:
    out = _cards("dots")
    assert out["optionalOff"]["shown"] and out["optionalOff"]["word"] == "Not set up"
    assert out["optionalOff"]["quiet"] is True
    # A service mediaman needs, left unset, is not quiet about it.
    assert out["off"]["quiet"] is False
    assert out["optionalOk"]["shown"] is True and out["optionalOk"]["name"] == "Connected"


def _plain(out: dict) -> dict:
    """The lines as read, with the spaces that keep each part of them together made plain."""
    return {
        **out,
        "summary": out["summary"].replace("\u00a0", " "),
        "list": out["list"].replace("\u00a0", " "),
    }


def _overview(tones: dict[str, str]):
    return _plain(_cards("overview", json.dumps({"tones": tones})))


def _overview_saved(settings: dict[str, str]):
    """The overview once the page's own checks have answered for the saved settings."""
    return _plain(_cards("overview", json.dumps({"settings": settings})))


def test_the_overview_says_once_that_every_service_is_connected() -> None:
    out = _overview(dict.fromkeys(SERVICES, "ok"))
    assert out["summary"] == "All 9 services connected"
    assert all(
        t["word"] is None and t["name"] == "Connected" and not t["bad"]
        for t in out["tiles"].values()
    )


def test_an_unset_optional_service_is_shown_as_not_set_up_and_not_as_a_problem() -> None:
    out = _overview({**dict.fromkeys(SERVICES, "ok"), "docker": "off", "ai": "off"})
    assert out["tiles"]["ai"] == {
        "href": "#intg-ai",
        "word": "Not set up",
        "name": None,
        "bad": False,
        "tone": "off",
        "dot": "off",
    }
    assert out["summary"] == "7 connected · 2 not set up"


def test_one_service_down_is_named_in_the_line_above_the_tiles() -> None:
    out = _overview({**dict.fromkeys(SERVICES, "ok"), "radarr": "err"})
    assert out["tiles"]["radarr"] == {
        "href": "#intg-radarr",
        "word": "Not answering",
        "name": None,
        "bad": True,
        "tone": "err",
        "dot": "err",
    }
    assert out["summary"] == "Radarr not answering · 8 of 9 connected"


def test_a_needed_service_left_unset_is_a_problem_and_named() -> None:
    out = _overview({**dict.fromkeys(SERVICES, "ok"), "email": "off"})
    assert out["tiles"]["email"]["word"] == "Not set up" and out["tiles"]["email"]["bad"]
    assert out["summary"] == "Email not set up · 8 of 9 connected"


def test_several_problems_are_counted_apart_from_what_is_not_set_up() -> None:
    out = _overview(
        {
            **dict.fromkeys(SERVICES, "ok"),
            "radarr": "err",
            "sonarr": "off",
            "ai": "refused",
            "tmdb": "off",
        }
    )
    assert out["tiles"]["ai"]["word"] == "Key refused"
    # Radarr down, Sonarr needed and unset, AI's key refused; TMDB can be done without.
    assert out["summary"] == "3 services need attention · 5 connected · 1 not set up"
    # A narrow line breaks between its parts and never inside one.
    raw = _cards(
        "overview", json.dumps({"tones": {**dict.fromkeys(SERVICES, "ok"), "tmdb": "off"}})
    )
    assert raw["summary"] == "8\u00a0connected ·\u00a01\u00a0not\u00a0set\u00a0up"


def test_the_overview_says_so_when_nothing_is_set_up() -> None:
    out = _overview(dict.fromkeys(SERVICES, "off"))
    assert len(out["tiles"]) == 9
    assert out["summary"] == "None set up yet"


def test_ai_is_set_up_only_once_the_chosen_provider_has_a_key() -> None:
    other = _overview_saved({"ai_provider": "anthropic", "openai_api_key": "****"})
    assert other["tiles"]["ai"]["tone"] == "off" and other["tiles"]["ai"]["word"] == "Not set up"
    own = _overview_saved({"ai_provider": "anthropic", "anthropic_api_key": "****"})
    assert own["tiles"]["ai"]["tone"] == "ok"


@pytest.mark.parametrize(
    "tones",
    [
        dict.fromkeys(SERVICES, "ok"),
        {**dict.fromkeys(SERVICES, "ok"), "docker": "off", "omdb": "off"},
        {**dict.fromkeys(SERVICES, "ok"), "email": "off", "tmdb": "off"},
        {**dict.fromkeys(SERVICES, "ok"), "radarr": "err"},
        {**dict.fromkeys(SERVICES, "ok"), "plex": "err", "radarr": "warn", "sonarr": "off"},
    ],
)
def test_the_section_list_counts_the_services_as_the_overview_does(tones) -> None:
    out = _overview(tones)
    assert out["list"] == out["summary"]


def test_the_overview_says_it_is_checking_until_every_service_has_answered() -> None:
    out = _overview({"plex": "ok", "sonarr": "untested"})
    assert out["summary"] == "Checking services…"


def test_a_test_buttons_name_follows_its_words() -> None:
    out = _cards("testNames")
    # A card holding edits is tested with them, so its button says Test like any other.
    assert out["painted"] == [["Test", "Test Sonarr"], ["Test", "Test Radarr"]]
    # While it works it is named by what it shows.
    assert out["testing"] == ["Testing…", None]
    # A repaint while it works leaves it as it is.
    assert out["repainted"] == out["testing"]


def test_a_reveal_button_says_what_it_shows_and_hides() -> None:
    assert _cards("reveal") == [
        ["Hide", "Hide Plex API Key", "text"],
        ["Show", "Show Plex API Key", "password"],
    ]


def test_the_title_and_the_rest_of_the_header_fold_the_card_but_test_does_not() -> None:
    out = _cards("fold")
    assert out["button"] == [True, "true"]
    assert out["header"] == [False, "false"]
    assert out["test"] == out["answer"] == [False, "false"]
    assert out["chevron"] == [True, "true"]
    assert len(out["folds"]) == 3


def test_the_ring_of_the_fold_button_goes_round_the_whole_header() -> None:
    ring = style(".setg-pg .intg-card-hd:has(.intg-fold:focus-visible)", PANELS)["outline"].split()
    assert px(ring[0]) >= 2 and ring[1] == "solid"
    # the title draws none of its own inside it
    assert style(".setg-pg .intg-fold:focus-visible", PANELS)["outline"] in ("0", "none")


# Folds and danger buttons


def test_a_fold_does_not_ease_its_border_width() -> None:
    eased = {
        part.split()[0] for part in style(".setg-pg .setg-fold", PANELS)["transition"].split(",")
    }
    shut = style(".setg-pg .setg-fold.is-shut", PANELS)
    assert "grid-template-rows" in shut and "grid-template-rows" in eased
    # a shut fold drops its border width, and that width is not among what eases
    assert any(prop.startswith("border") for prop in shut)
    assert "all" not in eased and not any(prop.startswith("border") for prop in eased)


def test_remove_and_delete_keep_a_border_in_forced_colours() -> None:
    edge = style(".setg-pg .link-danger", PANELS, "(forced-colors: active)")["border"].split()
    assert px(edge[0]) >= 1 and edge[1] == "solid"


def test_the_list_says_how_a_service_stands_in_a_word_while_it_is_tested() -> None:
    out = _cards("answers")
    assert out["testing"] == ["Testing…", None]


def test_an_open_card_says_the_whole_answer_above_its_fields_and_the_single_pill_span_keeps_a_word() -> (
    None
):
    out = _cards("answers")
    long = "The service refused the request: check the API key and the address."
    assert out["err"] == ["Not answering", long]
    assert out["warn"] == ["Rate limited", None]
    assert out["ok"] == ["Connected", None]
    assert out["off"] == ["Not set up", None]


def test_a_card_with_edits_offers_save_beside_its_test_and_a_clean_one_does_not() -> None:
    out = _cards("saveInCard")
    assert out["sonarr"] is None
    assert out["radarr"] == ["Save", "intg-acts", "radarr"]
    # a press with the pointer is told apart from a key, so a phone keeps its keyboard down
    assert out["saved"] == [False, True]


def test_once_saved_the_cards_save_goes_and_the_focus_moves_on_to_test() -> None:
    out = _cards("saveInCard")
    assert out["after"] is None
    assert out["focus"] == "radarr"


def test_an_open_cards_fields_run_in_one_column_to_its_edges() -> None:
    tracks = style(".setg-pg .intg-card-bd .fld-row", PANELS)["grid-template-columns"]
    # one flexible track: a fixed width would stop it at the card's edge
    assert re.fullmatch(r"(minmax\(0(px)?,\s*)?\d*\.?\d+fr\)?", tracks.strip()), tracks
    # every width cap a field or its wrap carries elsewhere is lifted inside a card; a count
    # stays as short as its number
    shapes = {
        name
        for el, _ in _tree().find(
            lambda el: el["tag"] in ("input", "select", "div") and el.get("type") != "number"
        )
        for name in (el.get("class") or "").split()
        if name.startswith("inp")
    }
    capped = {
        name
        for name in shapes
        for _, sels, decls in rules("_settings_pg.css")
        if f".setg-pg .{name}" in sels and decls.get("max-width", "none") != "none"
    }
    assert {"inp--lg", "inp-wrap"} <= capped
    for name in capped:
        assert style(f".setg-pg .intg-card-bd .{name}", PANELS)["max-width"] == "none", name


def _inline(padding: str) -> str:
    """The inline value of a padding shorthand."""
    sides = padding.split()
    return sides[1] if len(sides) > 1 else sides[0]


def test_the_badge_the_fields_and_the_dividers_share_one_gutter() -> None:
    header = _inline(style(".setg-pg .intg-card-hd", PANELS)["padding"])
    body = _inline(style(".setg-pg .intg-card-bd > .setg-fold-inner", PANELS)["padding"])
    divider = style(".setg-pg .intg-card + .intg-card::before", PANELS)["left"]
    assert header == body == divider == "var(--intg-gutter)"
    # the token itself must be declared on the card, and be a real width
    assert px(style(".setg-pg .intg-card", PANELS)["--intg-gutter"]) > 0
    # a narrow screen gives the row more height and keeps the gutter, in any media block
    assert "padding-block" in style(".setg-pg .intg-card-hd", PANELS, "(max-width: 520px)")
    sides = {"padding", "padding-inline", "padding-left", "padding-right"}
    for where, sels, decls in rules(PANELS):
        if where and ".setg-pg .intg-card-hd" in sels:
            assert not sides & set(decls), where


def test_the_logo_sprite_takes_no_room_on_the_page() -> None:
    assert style(".logo-sprite", "_base.css")["display"] == "none"


def test_every_service_tile_is_tinted_in_its_own_colour() -> None:
    # The AI is no one brand: its tile is the AI's purple.
    for service in (s for s in SERVICES if s != "ai"):
        tint = style(f".setg-pg .gy-{service}", PANELS)["background-color"]
        assert tint == f"var(--brand-{service}-bg)", service


def test_a_service_tile_on_the_overview_lifts_under_the_pointer_but_not_with_reduced_motion() -> (
    None
):
    lift = style(".setg-pg .ov-svc:hover", PANELS, "(hover: hover)")["transform"]
    assert lift.startswith("translateY(-")
    assert "transform" in style(".setg-pg .ov-svc", PANELS)["transition"]
    still = style(
        ".setg-pg .ov-svc:hover", PANELS, "(hover: hover) and (prefers-reduced-motion: reduce)"
    )
    assert still["transform"] == "none"


def test_services_the_page_marks_unused_are_not_asked_counted_or_shown() -> None:
    out = _cards("unusedServices")
    assert "sonarr" not in out["asked"] and "radarr" not in out["asked"]
    assert "plex" in out["asked"]
    # Seven services are counted: two connected, four optional ones not set up, and the mail.
    assert out["summary"].replace("\u00a0", " ") == "Email not set up · 2 connected · 4 not set up"
    assert out["hidden"] == [True, True]
