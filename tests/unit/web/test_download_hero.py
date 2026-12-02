"""The emailed download page's hero: a wide backdrop, or the poster as a poster, never stretched."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import jinja2

from mediaman.crypto import sign_tmdb_image_url
from tests.unit.web._css import px, style

WEB = Path(__file__).resolve().parents[3] / "src/mediaman/web"
_ENV = jinja2.Environment(loader=jinja2.FileSystemLoader(WEB / "templates"), autoescape=True)

# Signed as the page's route signs them.
_EXPIRES_AT = 1_900_000_000
POSTER = sign_tmdb_image_url(
    "https://image.tmdb.org/t/p/w300/p.jpg", "w500", "k" * 64, expires_at=_EXPIRES_AT
)
BACKDROP = sign_tmdb_image_url(
    "https://image.tmdb.org/t/p/w1280/b.jpg", "w1280", "k" * 64, expires_at=_EXPIRES_AT
)


def _css(name: str) -> str:
    return (WEB / "static/css" / name).read_text(encoding="utf-8")


def _page(**item: object) -> str:
    item = {"title": "Ember Coast", "media_type": "movie", "notify_by_email": False, **item}
    return _ENV.get_template("download.html").render(state="confirm", item=item)


def _hero_images(**item: object) -> dict[str, str]:
    """Each hero picture's tag by its class."""
    tags = re.finditer(
        r'<img class="(?:watch-banner__bg )?watch-banner__([\w-]+)"[^>]*>', _page(**item)
    )
    return {m.group(1): m.group(0) for m in tags}


def test_a_poster_is_never_the_hero_backdrop() -> None:
    images = _hero_images(poster_url=POSTER)

    assert set(images) == {"bg--fill", "poster"}
    assert all("/w500/p.jpg" in tag for tag in images.values())


def test_the_backdrop_leads_and_the_poster_stands_in_when_it_is_unfit() -> None:
    images = _hero_images(poster_url=POSTER, backdrop_url=BACKDROP)

    assert list(images) == ["bg--art", "bg--fill", "poster"]
    assert BACKDROP in images["bg--art"] and "data-wide-art" in images["bg--art"]
    assert all("data-broken-on-error" in tag for tag in images.values())
    for stand_in in (".watch-banner__bg--fill", ".watch-banner__poster"):
        assert f".watch-banner__bg--art:not([data-broken]) ~ {stand_in}" in _css("_watch.css")


def test_no_hero_picture_tells_its_host_the_link_it_is_on() -> None:
    images = _hero_images(poster_url=POSTER, backdrop_url=BACKDROP)

    assert len(images) == 3
    assert all('referrerpolicy="no-referrer"' in tag for tag in images.values())


def test_a_page_with_only_something_to_say_has_a_fingers_button_and_fits_a_phone_held_sideways() -> (
    None
):
    css = _css("_share.css")

    assert re.search(r"\.share-note \.btn \{[^}]*min-height: 46px", css)
    sideways = re.search(
        r"@media \(max-height: 500px\) and \(orientation: landscape\) and \(min-aspect-ratio: 4 / 3\) "
        r"\{(.*?)\n\}",
        css,
        re.S,
    )
    assert sideways and re.search(r"\.share-note \.login-card \{ padding: 18px", sideways[1])


def test_a_hero_with_no_picture_keeps_no_room_for_one_on_a_phone() -> None:
    phone = re.search(r"@media \(max-width: 699\.98px\) \{(.*?)\n\}", _css("_share.css"), re.S)

    assert phone and re.search(
        r"\.share-hero:not\(:has\(> img:not\(\[data-broken\]\)\)\) \{ --top: 176px", phone[1]
    )


def test_a_hero_with_no_picture_shows_its_glyph_above_the_title_on_a_phone() -> None:
    glyph = style(
        ".share-page .share-hero > .watch-banner__blank::before",
        "_share.css",
        "(max-width: 699.98px)",
    )
    # The banner's own rule drops the glyph under 600 wide; this one, more specific, keeps it.
    assert glyph["content"] == '""'
    assert glyph["left"] == "50%"
    # In the room --top keeps above the title, below the bar.
    assert px(glyph["top"]) >= 64
    assert px(glyph["top"]) + px(glyph["width"]) <= 176
    tint = style(
        ".share-page .share-hero > .watch-banner__blank", "_share.css", "(max-width: 699.98px)"
    )
    assert "var(--tint)" in tint["background"]


def test_the_backdrop_waits_to_be_known_for_a_wide_picture_before_it_shows() -> None:
    css = _css("_watch.css")

    assert re.search(
        r"@media \(scripting: enabled\) \{\s*"
        r"\.watch-banner__bg--art:not\(\[data-fit\]\) \{ opacity: 0; \}",
        css,
    )
    assert '.watch-banner__bg--art[data-fit="at-once"]' in css


def test_the_reason_has_a_heading_and_is_no_taller_than_its_own_text() -> None:
    html = _page(reason="Because sand.")

    assert re.search(r'<div class="ttl__reason"><h2[^>]*>.*?Why this one</h2>', html)
    assert re.search(
        r"\.share-body \.ttl__reason \{ align-self: start; \}", _css("_download_page.css")
    )


def test_the_button_comes_before_the_summary_and_the_cast() -> None:
    html = _page(description="Salt.", cast_list=[{"name": "Ada Vale", "character": "Lead"}])

    assert html.index('id="btn-download"') < html.index("Salt.") < html.index("Ada Vale")


def test_a_failure_stands_after_its_button_and_is_read_out() -> None:
    html = _page()

    for part in ("try-again", "refused"):
        answer = re.search(rf'<template data-part="{part}">(.*?)</template>', html, re.S)[1]
        button = re.search(r'<(?:button|a) [^>]*aria-describedby="dl-failed"', answer)
        message = answer.index('id="dl-failed" role="alert"')
        assert button and button.start() < message
    assert re.search(r'<span class="sr-only" role="status" data-said>', html)


def test_a_long_word_wraps_inside_the_page_body() -> None:
    rule = re.search(r"\.share-body \{([^}]*)\}", _css("_download_page.css"))

    assert rule and "overflow-wrap: anywhere" in rule[1]


def _queries_of(css: str, selector: str, declaration: str) -> set[str]:
    """The conditions of the `@media` blocks that set `declaration` on `selector`."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    found = set()
    for query in re.finditer(r"@media ([^{]+)\{", css):
        depth, end = 1, query.end()
        while depth:
            depth += {"{": 1, "}": -1}.get(css[end], 0)
            end += 1
        for head, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css[query.end() : end - 1]):
            if selector in [s.strip() for s in head.split(",")] and declaration in body:
                found.add(query[1].strip())
    return found


def test_the_main_button_takes_a_line_of_its_own_only_where_the_others_fill_theirs() -> None:
    main = _queries_of(
        _css("_share.css"), ".share-act .watch-actions .watch-btn--play", "flex-basis: 100%"
    )
    others = _queries_of(_css("_watch.css"), ".watch-banner .watch-actions .btn", "flex: 1 1 0")
    assert main and main <= others


def test_a_phone_held_sideways_gives_the_buttons_the_width_of_the_text_and_the_poster() -> None:
    spans = _queries_of(
        _css("_share.css"), ".share-page .watch-banner .share-act", "grid-column: 1 / -1"
    )
    sideways = [query for query in spans if "orientation: landscape" in query]
    assert sideways
    # A near-square window is a phone held upright, as on the sign-in page and Watch.
    assert all("min-aspect-ratio: 4 / 3" in query for query in sideways), sideways


def _share_pictures(*args: object) -> str:
    return _ENV.get_template("_share.html").module.pictures(*args)  # type: ignore[attr-defined]


def test_a_share_hero_with_no_art_draws_the_tinted_stand_in_of_its_kind() -> None:
    assert (
        '<span class="watch-banner__blank" data-tint="5" data-tv aria-hidden="true"></span>'
        in _share_pictures(None, None, "Ember Coast", "show")
    )
    film = _share_pictures(None, None, "Ember Coast", "movie")
    assert 'data-tint="5" aria-hidden' in film


def test_a_late_picture_in_the_ask_pane_is_not_hidden_while_it_fades_in() -> None:
    css = _css("_watch_ask.css")
    assert '.ask__because-pic > img[data-broken=""] { display: none; }' in css


def test_the_hero_pictures_are_asked_for_at_once_as_they_stand_above_the_fold() -> None:
    images = _hero_images(poster_url=POSTER, backdrop_url=BACKDROP)

    assert set(images) == {"bg--art", "bg--fill", "poster"}
    assert not any("loading=" in tag for tag in images.values())
    assert re.search(
        r'<script src="/static/js/share-pictures\.js\?v=[^"]*" defer>', _page(poster_url=POSTER)
    )


def test_a_hero_picture_fades_in_once_it_has_loaded_and_one_already_there_shows_at_once() -> None:
    result = subprocess.run(
        ["node", str(Path(__file__).parent / "js" / "share_pictures_harness.js")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    # the wide picture is broken-poster.js's to show
    assert out["atOnce"] == {"art": None, "fill": None, "poster": "at-once"}
    assert out["loaded"] == {"art": None, "fill": "", "poster": "at-once"}


def test_a_hero_picture_is_hidden_until_marked_only_where_scripts_run() -> None:
    scripted = re.search(r"@media \(scripting: enabled\) \{(.*?)\n\}", _css("_share.css"), re.S)
    assert scripted and re.search(
        r"\.share-hero > :is\(\.watch-banner__bg--fill, \.watch-banner__poster\)"
        r":not\(\[data-shown\]\) \{ opacity: 0; \}",
        scripted[1],
    )
