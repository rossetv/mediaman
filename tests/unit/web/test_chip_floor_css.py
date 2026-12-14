"""The dark floor under a see-through chip: a background layer every engine draws the same."""

from __future__ import annotations

import re

import pytest

from tests.unit.web._css import rules, style, token

FLOORED_SHEETS = [
    "_watch_detail.css",
    "_download_page.css",
    "_watch_activity.css",
    "_history.css",
    "_settings_pg_panels.css",
    "_profile.css",
    "_watch_space.css",
    "_player.css",
]


def test_the_chip_floor_is_a_background_layer_and_not_a_wide_inset_shadow() -> None:
    # WebKit fills a pill narrower than an inset shadow's spread solid black.
    floor = token("--g-chip-floor")
    assert floor.startswith("linear-gradient("), floor
    assert "inset" not in floor and "px" not in floor, floor


@pytest.mark.parametrize("sheet", FLOORED_SHEETS)
def test_every_chip_lays_the_floor_as_its_background_image(sheet: str) -> None:
    uses = [
        (selectors, prop)
        for _, selectors, decls in rules(sheet)
        for prop, value in decls.items()
        if "--g-chip-floor" in value
    ]
    assert uses, sheet
    assert all(prop == "background-image" for _, prop in uses), uses


@pytest.mark.parametrize(
    ("tint", "sheet"),
    [
        (".watch-btn--keep.is-kept:hover", "_watch_detail.css"),
        (".ttl-rating--imdb", "_watch_detail.css"),
        (".ttl-rating--rt", "_watch_detail.css"),
        (".ttl-rating--tmdb", "_watch_detail.css"),
        (".ttl-rating--meta", "_watch_detail.css"),
        (".setg-pg .intg-card-hd .conn.ok", "_settings_pg_panels.css"),
        (".setg-pg .intg-card-hd .conn.warn", "_settings_pg_panels.css"),
        (".setg-pg .intg-card-hd .conn.err", "_settings_pg_panels.css"),
        (".setg-pg .intg-card .intg-why.is-warn", "_settings_pg_panels.css"),
        (".yo-role__pill.is-admin", "_profile.css"),
        *(
            (f".setg-pg .gy-{brand}", "_settings_pg_panels.css")
            for brand in (
                "plex",
                "sonarr",
                "radarr",
                "nzbget",
                "docker",
                "mailgun",
                "email",
                "ai",
                "tmdb",
                "omdb",
            )
        ),
    ],
)
def test_a_floored_chip_s_other_tint_keeps_the_floor_under_it(tint: str, sheet: str) -> None:
    # The background shorthand would reset the floor's layer to none.
    drawn = style(tint, sheet, "(hover: hover)" if ":hover" in tint else None)
    assert "background" not in drawn and "background-color" in drawn, drawn


# The order the pages load the sheets in: a later sheet wins a tie.
SHEET_ORDER = [
    "_tokens",
    "_base",
    "_forms",
    "_history",
    "_modal",
    "_login",
    "_nav",
    "_buttons",
    "_tiles",
    "_dl",
    "_download_page",
    "_settings",
    "_settings_pg",
    "_settings_pg_panels",
    "_settings_ai",
    "_profile",
    "_profile_plex",
    "_profile_picture",
    "_keep",
    "_ui_feedback",
    "_watch",
    "_player",
    "_tv_remote",
    "_play_on",
    "_utilities",
    "_watch_browse",
    "_watch_making",
    "_watch_search",
    "_watch_ask",
    "_watch_grid",
    "_watch_asked",
    "_watch_downloading",
    "_watch_explore",
    "_ratings",
    "_watch_cards",
    "_watch_detail",
    "_watch_cast",
    "_watch_collection",
    "_watch_preview",
    "_watch_next",
    "_you",
    "_watch_list",
    "_watch_space",
    "_watch_activity",
]

# Each floored chip, and the other classes the templates and scripts put on the same element.
# A solid green Ready pill drops the floor on purpose, so it is not listed; nor is .btn, whose
# rules are for every button, in places the Keep pill is not.
FLOORS = {
    (".ttl__cert", "_watch_detail.css"): [],
    (".watch-btn--keep.is-kept", "_watch_detail.css"): ["ttl-facts__btn"],
    (".ttl-rating", "_watch_detail.css"): [
        "ttl-rating--imdb",
        "ttl-rating--rt",
        "ttl-rating--tmdb",
        "ttl-rating--meta",
    ],
    (".dl-state:not(.dl-state--none)", "_watch_detail.css"): [
        "dl-state",
        "dl-state--queued",
        "dl-state--downloading",
        "dl-state--done",
    ],
    (".ttl .watch-ep__state", "_watch_detail.css"): ["watch-ep__state--active"],
    (".share-eps .dl-ep-status-pill", "_download_page.css"): [
        "downloading",
        "queued",
        "needs_attention",
    ],
    (".act-tag--away", "_watch_activity.css"): ["act-tag"],
    (".hx-day__top.is-stuck", "_history.css"): ["is-pushed"],
    (
        '.hx-tools.is-stuck :is(.hx-search input, .hx-group:not([aria-pressed="true"]), .hx-chip)',
        "_history.css",
    ): ["hx-group", "hx-chip", "is-set"],
    (".setg-pg .glyph", "_settings_pg_panels.css"): [
        f"gy-{brand}"
        for brand in (
            "plex",
            "sonarr",
            "radarr",
            "nzbget",
            "docker",
            "mailgun",
            "email",
            "openai",
            "tmdb",
            "omdb",
        )
    ],
    (".setg-pg .intg-card-hd .conn", "_settings_pg_panels.css"): ["ok", "warn", "err", "untested"],
    (".setg-pg .intg-card .intg-why", "_settings_pg_panels.css"): ["is-warn"],
    (".setg-pg .lib-pill.on", "_settings_pg_panels.css"): [],
    (".setg-pg .dt-head .dt-glyph", "_settings_pg_panels.css"): [],
    (".setg-pg .sub-row .sub-stat.active", "_settings_pg_panels.css"): [],
    (".setg-pg .usr-row .you-pill", "_settings_pg_panels.css"): [],
    (".yo-role__pill", "_profile.css"): ["is-admin"],
    (".dev-here", "_profile.css"): [],
    (".space-item .watch-keep::before", "_watch_space.css"): [],
    (".player-rate .rate__hl", "_player.css"): [],
    (".player-av-row.lp-fresh .player-av-tag", "_player.css"): ["lp-here", "lp-best"],
    (".lp-best", "_player.css"): ["player-av-tag", "lp-here"],
    (".lp-chip--want", "_player.css"): ["lp-chip"],
    (".lp-empty--error .lp-empty-dot", "_player.css"): [],
}

_FUNCS = re.compile(r":(is|not|has|where)\(")


def _specificity(selector: str) -> tuple[int, int, int]:
    """(ids, classes, elements) of a selector, :is/:not/:has counting their weightiest argument."""
    total = [0, 0, 0]
    while found := _FUNCS.search(selector):
        depth, end = 1, found.end()
        while depth:
            depth += {"(": 1, ")": -1}.get(selector[end], 0)
            end += 1
        inner = selector[found.end() : end - 1]
        if found[1] != "where":
            weight = max(_specificity(arg) for arg in _top_level_commas(inner))
            total = [t + w for t, w in zip(total, weight, strict=True)]
        selector = selector[: found.start()] + " " + selector[end:]
    ids = len(re.findall(r"#[\w-]+", selector))
    classes = len(re.findall(r"\.[\w-]+|\[[^\]]*\]|(?<!:):[\w-]+", selector))
    elements = len(re.findall(r"::[\w-]+|(?:^|[\s>+~])[a-zA-Z][\w-]*", selector))
    return (total[0] + ids, total[1] + classes, total[2] + elements)


def _top_level_commas(text: str) -> list[str]:
    parts, depth, start = [], 0, 0
    for i, c in enumerate(text):
        depth += {"(": 1, ")": -1}.get(c, 0)
        if c == "," and not depth:
            parts.append(text[start:i])
            start = i + 1
    return [*parts, text[start:]]


def _subject(selector: str) -> tuple[set[str], str]:
    """The classes on the element a selector draws, and its pseudo-element if any."""
    last = re.split(r"\s*[\s>+~]\s*(?![^(]*\))", selector.strip())[-1]
    pseudo = (re.search(r"::[\w-]+", last) or [""])[0]
    return set(re.findall(r"\.([\w-]+)", _FUNCS.sub("(", last).split("(")[0])), pseudo


def _ordered_rules():
    for rank, sheet in enumerate(SHEET_ORDER):
        for at, (where, selectors, decls) in enumerate(rules(f"{sheet}.css")):
            # Forced colours draw no gradient at all.
            if any("forced-colors" in w for w in where):
                continue
            for selector in selectors:
                yield (rank, at), selector, decls


@pytest.mark.parametrize(("floored", "sheet"), list(FLOORS), ids=[s for s, _ in FLOORS])
def test_no_rule_for_a_floored_chip_s_own_classes_wipes_the_floor(floored: str, sheet: str) -> None:
    # The background shorthand puts the floor's layer back to none on any rule that wins over it.
    assert style(floored, sheet)["background-image"] == "var(--g-chip-floor)"
    mine, pseudo = _subject(floored)
    mine |= set(FLOORS[(floored, sheet)])
    weight = _specificity(floored)
    where = next(
        pos for pos, sel, d in _ordered_rules() if sel == floored and "background-image" in d
    )
    wiping = [
        selector
        for pos, selector, decls in _ordered_rules()
        if "background" in decls
        and decls.get("background-image") != "var(--g-chip-floor)"
        and _subject(selector)[1] == pseudo
        and _subject(selector)[0] & mine
        and _subject(selector)[0] <= mine
        and (_specificity(selector), pos) > (weight, where)
    ]
    assert not wiping, wiping


def test_a_filter_chip_button_answers_a_tap_over_the_chip_s_own_rim() -> None:
    rim = style(".hx-chip > button::after", "_history.css", "(pointer: coarse)")
    assert rim["position"] == "absolute"
    assert rim["inset"] == "-1px 0"
