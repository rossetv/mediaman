"""The Watch browse pages render what their context says, and stay CSP-safe."""

from __future__ import annotations

import itertools
import re
import xml.etree.ElementTree as ET
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

import jinja2
import pytest

from mediaman.web.bundles import BUNDLES
from mediaman.web.routes.watch.all_titles import TYPES
from mediaman.web.routes.watch.pages import settings_section_valid
from tests.helpers.assets import loaded_files

TEMPLATES = Path(__file__).resolve().parents[3] / "src/mediaman/web/templates"
CSS = Path(__file__).resolve().parents[3] / "src/mediaman/web/static/css"

# The nav belongs to another page's concerns; one with only the places the Watch page
# fills keeps these tests about the Watch templates.
_NAV = "{% block nav_center %}{% endblock %}{% block nav_end %}{% endblock %}"
_ENV = jinja2.Environment(
    loader=jinja2.ChoiceLoader(
        [jinja2.DictLoader({"_nav.html": _NAV}), jinja2.FileSystemLoader(TEMPLATES)]
    ),
    autoescape=True,
)


def _render(name: str, **ctx: object) -> str:
    return _ENV.get_template(name).render(**ctx)


def _card(**over: object) -> dict:
    card = {
        "kind": "movie",
        "title": "Brightwater",
        "subtitle": "Movie · 2019",
        "poster_url": "/api/poster/1",
        "href": "/watch/movie/1",
        "progress_pct": None,
        "minutes_left": None,
        "watched": False,
        "leaving_days": None,
        "keep_id": None,
    }
    card.update(over)
    return card


def _watch(**over: object) -> str:
    ctx: dict = {
        "banner": None,
        "rows": [],
        "watch_error": None,
        "is_admin": False,
        "view": "rows",
        "q": "",
        "tmdb_configured": False,
        "picks_on": False,
        "list_html": None,
        "page_data": {},
    }
    ctx.update(over)
    return _render("watch.html", **ctx)


def test_the_play_on_sheet_and_its_symbols_are_there_before_what_opens_it() -> None:
    state = SimpleNamespace(username="maren", google_cast=False)
    html = _watch(request=SimpleNamespace(state=state, query_params={}))
    files = loaded_files(html)
    assert html.count('id="play-on-tv"') == 1
    for once in ("js/watch/play-on.js", "css/_play_on.css"):
        assert files.count(once) == 1, once
    assert files.index("js/watch/play-on.js") < files.index("js/watch/airplay.js")
    assert files.index("js/watch/play-on.js") < files.index("js/watch/detail.js")
    assert files.index("js/watch/play-on.js") < files.index("js/watch/preview.js")


def test_what_dims_the_page_is_beside_the_title_so_that_a_trailer_can_lie_between_them() -> None:
    html = _watch(
        request=SimpleNamespace(
            state=SimpleNamespace(username="maren", google_cast=False), query_params={}
        )
    )
    assert re.search(r'</div>\s*<div class="ttl__dim"></div>\s*</div>', html)
    files = loaded_files(html)
    assert files.index("js/watch/carry.js") < files.index("js/watch/preview.js")


class _Inspect(HTMLParser):
    """Collect the markup facts the CSP cares about."""

    def __init__(self) -> None:
        super().__init__()
        self.inline_scripts = 0
        self.style_attrs = 0
        self.style_tags = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "script" and "src" not in a and a.get("type") != "application/json":
            self.inline_scripts += 1
        if tag == "style":
            self.style_tags += 1
        if "style" in a:
            self.style_attrs += 1


def test_rows_render_and_an_empty_row_is_left_out() -> None:
    html = _watch(
        rows=[
            {"title": "Recently added", "items": [_card(), _card(title="Fieldwork")]},
            {"title": "Anime", "items": []},
        ]
    )
    assert "Recently added" in html
    assert html.count('class="watch-card"') == 2
    assert "Anime" not in html


class _Scrollers(HTMLParser):
    """Collect the attributes of every row scroller."""

    def __init__(self) -> None:
        super().__init__()
        self.found: list[dict] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if "watch-row__scroll" in (a.get("class") or "").split():
            self.found.append(a)


def test_each_row_is_a_keyboard_reachable_region_named_after_its_title() -> None:
    html = _watch(
        rows=[
            {"title": "Recently added", "items": [_card()]},
            {"title": "Movies", "items": [_card()]},
        ]
    )
    scrollers = _Scrollers()
    scrollers.feed(html)

    assert [(s.get("role"), s.get("tabindex"), s.get("aria-label")) for s in scrollers.found] == [
        ("region", "0", "Recently added"),
        ("region", "0", "Movies"),
    ]


def _evicted(state: str | None = None, pct: int | None = None) -> dict:
    """A card of the Evicted filter, as All titles gives it."""
    return _card(
        key="evicted:70",
        title="Tallow Hill",
        subtitle="Movie · 2019",
        tmdb_ref="tmdb-movie-7",
        in_library=False,
        download_state=state,
        download_pct=pct,
    )


def _grid(*items: dict, is_admin: bool = False) -> str:
    grid = {
        "id": "library",
        "title": "All titles",
        "total": len(items),
        "type": "evicted",
        "sort": "added",
        "counts": {"": 0},
        "items": list(items),
    }
    return _watch(grid=grid, library_types=(), is_admin=is_admin)


def test_an_evicted_card_is_drawn_as_any_title_s_and_opens_its_page() -> None:
    html = _grid(_evicted())
    tree = _Tree(html)
    [card] = [a for t, a, _ in tree.found if t == "article"]
    assert card["class"].split() == ["watch-card", "has-tools"]
    assert card["data-tmdb-ref"] == "tmdb-movie-7"
    assert "evict" not in html.lower().replace('data-key="evicted:70"', "")
    assert "data-watch-again" not in html and "watch-art" not in html
    # The person's own tools, as on any title not on disk: their mark and rating.
    assert tree.having("data-mark-toggle") and tree.having("data-card-rate")
    assert "watch-badge--state" not in html


@pytest.mark.parametrize(
    ("state", "pct", "badge"),
    [("queued", None, "watch-badge--queued"), ("downloading", 42, "watch-badge--downloading")],
)
def test_an_evicted_card_on_its_way_back_has_the_badge_of_any_download(
    state: str, pct: int | None, badge: str
) -> None:
    html = _grid(_evicted(state, pct))
    assert badge in html
    assert ("42%" in html) is (pct == 42)


def test_no_card_says_when_it_leaves_or_offers_a_keep_whatever_it_is_given() -> None:
    html = _watch(
        rows=[{"title": "Recently added", "items": [_card(leaving_days=1, keep_id="m1")]}]
    )
    assert "Leaving" not in html and "data-watch-keep" not in html and "data-keep-id" not in html


def test_only_an_admin_s_page_has_the_keep_menu() -> None:
    assert 'id="watch-keep-menu"' in _watch(is_admin=True)
    assert 'id="watch-keep-menu"' not in _watch(is_admin=False)


@pytest.mark.parametrize(
    ("over", "classes"),
    [
        ({}, "watch-card"),
        ({"tmdb_ref": "tmdb-movie-7"}, "watch-card has-tools"),
        ({"admin": {"key": 1}}, "watch-card has-tools"),
        (
            {"mark_kind": "movie", "mark_key": 1, "admin": {"key": 1}},
            "watch-card has-tools has-tool-row",
        ),
        (
            {
                "tmdb_ref": "tmdb-movie-7",
                "mark_kind": "episode",
                "mark_key": 9,
                "dismiss_ref": "show-2",
            },
            "watch-card has-tools has-three-tools",
        ),
    ],
)
def test_a_card_says_by_its_class_how_many_buttons_stand_under_it(over: dict, classes: str) -> None:
    html = _watch(rows=[{"title": "Rows", "items": [_card(**over)]}])
    card = re.search(r'<article class="([^"]*)"', html)
    assert card and card[1] == classes
    shown = html.count('class="card-tool card-tool--')
    assert ("has-tools" in classes) == (shown > 0) and ("has-three-tools" in classes) == (shown > 2)
    # With no thumb, a touch screen shows every button in a row, not the thumb alone.
    thumb = "card-tool--thumb" in html
    assert ("has-tool-row" in classes) == (not thumb and shown > 1)


def test_progress_and_watched_marks_follow_the_card() -> None:
    html = _watch(
        rows=[
            {"title": "Continue watching", "items": [_card(progress_pct=38, minutes_left=31)]},
            {"title": "Movies", "items": [_card(watched=True)]},
        ]
    )
    assert 'value="38"' in html
    assert "31 min left" in " ".join(_captions(html))
    assert ">Watched<" in html


_TOGETHER = {
    "names": ["Noa <3"],
    "long": "With Noa <3",
    "avatar": "/api/avatar/2",
}


def test_a_card_watched_together_says_with_whom_on_its_poster_and_no_other_does() -> None:
    html = _watch(
        rows=[
            {"title": "Continue watching", "items": [_card(progress_pct=38, together=_TOGETHER)]},
            {"title": "Movies", "items": [_card(), _card(together=None)]},
        ]
    )
    assert html.count('class="watch-card__with"') == 1
    assert (
        '<span class="watch-card__with" title="With Noa &lt;3">'
        '<span class="avatar avatar--pic" aria-hidden="true"><img src="/api/avatar/2" alt="" loading="lazy" decoding="async" data-broken-on-error></span>'
        '<span class="watch-card__with-name">With Noa &lt;3</span></span>'
    ) in re.sub(r">\s+<", "><", html)


def test_the_banner_says_with_whom_after_its_label_and_only_when_watched_together() -> None:
    banner = {
        "why": {"kind": "resume", "words": "Continue watching · you watched it today"},
        "title": "The Long Coast",
        "line": "Season 2 · Episode 4",
        "progress_pct": 38,
        "primary": {"label": "Resume", "href": "/watch/play/9?resume=1"},
        "episodes_href": None,
        "backdrop_url": None,
    }
    assert "watch-banner__with" not in _watch(banner=banner)
    assert "watch-banner__with" not in _watch(banner={**banner, "together": None})
    html = re.sub(r">\s+<", "><", _watch(banner={**banner, "together": _TOGETHER}))
    assert (
        '<span class="watch-banner__with">'
        '<span class="avatar avatar--pic" aria-hidden="true"><img src="/api/avatar/2" alt="" decoding="async" data-broken-on-error></span>'
        "<span>With Noa &lt;3</span></span>"
    ) in html


def test_a_card_watched_with_several_counts_the_rest_apart_from_the_first_ones_name() -> None:
    several = {**_TOGETHER, "names": ["Noa <3", "Wes", "Sof"], "long": "With Noa <3 and 2 others"}
    html = _watch(rows=[{"title": "Continue watching", "items": [_card(together=several)]}])
    assert (
        '<span class="watch-card__with" title="With Noa &lt;3 and 2 others">'
        '<span class="avatar avatar--pic" aria-hidden="true"><img src="/api/avatar/2" alt="" loading="lazy" decoding="async" data-broken-on-error></span>'
        '<span class="watch-card__with-name">With Noa &lt;3</span>'
        '<span class="watch-card__with-more">+2</span></span>'
    ) in re.sub(r">\s+<", "><", html)


def test_banner_shows_episodes_button_only_when_given() -> None:
    banner = {
        "why": {"kind": "resume", "words": "Continue watching · you watched it today"},
        "title": "The Long Coast",
        "line": "Season 2 · Episode 4",
        "progress_pct": 38,
        "primary": {"label": "Resume", "href": "/watch/play/9?resume=1"},
        "episodes_href": None,
        "backdrop_url": None,
    }
    without = _watch(banner=banner)
    with_eps = _watch(banner={**banner, "episodes_href": "/watch/show/s"})
    assert "Resume" in without and "Continue watching" in without
    assert ">Episodes<" not in without
    assert ">Episodes<" in with_eps


def test_banner_shows_why_it_leads_and_nothing_when_it_has_no_reason() -> None:
    banner = {
        "why": {"kind": "recent", "words": "From your library"},
        "title": "Salt & Iron",
        "line": "Movie",
        "progress_pct": None,
        "primary": {"label": "Play", "href": "/watch/play/1"},
        "episodes_href": None,
        "backdrop_url": None,
    }
    html = _watch(banner=banner)
    assert re.search(
        r'<p class="watch-lead__why watch-lead__why--recent">.*?<span>From your library</span></p>',
        html,
    )
    assert "New in the library" not in html and "Continue watching" not in html
    assert "watch-lead__why" not in _watch(banner={**banner, "why": None})


def test_banner_poster_waits_for_the_backdrop_and_every_picture_may_fail() -> None:
    banner = {
        "title": "Salt & Iron",
        "line": "Movie",
        "progress_pct": None,
        "primary": {"label": "Play", "href": "/watch/play/1"},
        "episodes_href": None,
        "backdrop_url": "/api/poster/1?kind=art",
        "next_backdrop_url": "/api/poster/1?kind=art&source=tmdb",
        "poster_url": "/api/poster/1",
    }
    html = _watch(banner=banner)
    images = re.findall(r'<img class="watch-banner__[^>]*>', html)

    assert [re.search(r'src="([^"]*)"', i).group(1) for i in images] == [
        "/api/poster/1?kind=art",
        "/api/poster/1?w=200",
        "/api/poster/1",
    ]
    assert ['loading="lazy"' in i for i in images] == [False, True, True]
    assert all("data-broken-on-error" in i for i in images)
    # The backdrop is judged on its shape once it has loaded; the poster copies never are.
    assert ["data-wide-art" in i for i in images] == [True, False, False]
    # Only the backdrop has another picture to try first.
    assert ['data-next-src="/api/poster/1?kind=art&amp;source=tmdb"' in i for i in images] == [
        True,
        False,
        False,
    ]
    retrying = _declarations_of("_watch.css", ".watch-banner__bg--art[data-retrying]")
    assert "opacity: 0" in retrying
    css = (CSS / "_watch.css").read_text()
    for part in ("bg--fill", "poster"):
        assert f".watch-banner__bg--art:not([data-broken]) ~ .watch-banner__{part}" in css


def test_with_scripts_on_the_backdrop_waits_to_be_known_for_a_wide_picture() -> None:
    art = ".watch-banner__bg--art"
    scripted = _in_media("_watch.css", "(scripting: enabled)")

    assert "opacity: 0" in _declarations_in(scripted, f"{art}:not([data-fit])")
    # Only there: with scripts off nothing would ever mark it.
    assert (CSS / "_watch.css").read_text().count(f"{art}:not([data-fit])") == 1
    assert "transition: none" in _declarations_of("_watch.css", f'{art}[data-fit="at-once"]')


def test_not_set_up_links_to_plex_setup_for_admins_only() -> None:
    admin = _watch(watch_error="not_set_up", is_admin=True)
    viewer = _watch(watch_error="not_set_up", is_admin=False)
    assert "Plex isn’t set up yet." in admin and 'href="/setup/plex"' in admin
    assert "Plex isn’t set up yet." in viewer and "/setup" not in viewer


def test_unreachable_offers_try_again_and_no_browse_content() -> None:
    html = _watch(watch_error="unreachable", rows=[{"title": "Movies", "items": [_card()]}])
    assert "Can’t reach Plex right now." in html
    assert "data-watch-retry" in html and "Try again" in html
    assert "watch-card" not in html


def test_plex_notice_sits_above_the_rows_and_keeps_them() -> None:
    html = _watch(plex_unreachable=True, rows=[{"title": "Movies", "items": [_card()]}])
    assert html.index("Can’t reach Plex right now.") < html.index("Movies")
    assert "data-watch-retry" in html and "watch-card" in html and "watch-search" in html
    assert "Can’t reach Plex" not in _watch(rows=[{"title": "Movies", "items": [_card()]}])


def test_titles_from_plex_are_escaped() -> None:
    html = _watch(rows=[{"title": "Movies", "items": [_card(title="<script>alert(1)</script>")]}])
    assert "<script>alert(1)" not in html
    assert "&lt;script&gt;alert(1)" in html


def test_pages_have_no_inline_script_or_style() -> None:
    banner = {
        "title": "T",
        "line": "L",
        "progress_pct": 50,
        "primary": {"label": "Play", "href": "/watch/play/1"},
        "episodes_href": "/watch/show/s",
        "backdrop_url": "/api/watch/thumb/1",
    }
    pages = [
        _watch(
            banner=banner,
            rows=[
                {
                    "title": "Leaving soon",
                    "items": [_card(leaving_days=2, keep_id="m1", progress_pct=40, watched=True)],
                }
            ],
        ),
        _watch(watch_error="unreachable"),
    ]
    for html in pages:
        found = _Inspect()
        found.feed(html)
        assert (found.inline_scripts, found.style_attrs, found.style_tags) == (0, 0, 0)
        assert "js/watch.js" in loaded_files(html)


def _captions(html: str) -> list[str]:
    """What each card's caption says to anyone who reads it out, whatever is drawn of it."""
    found = re.findall(r'<span class="watch-card__sub">(.*?)</span>\s*</a>', html, re.S)
    return [unescape(re.sub(r"<[^>]+>", "", caption)) for caption in found]


@pytest.mark.parametrize("minutes", [60, 120, 180])
@pytest.mark.parametrize(("kind", "lead"), [("movie", "Movie"), ("show", "S2 · E4")])
def test_exact_hour_time_left_is_said_once(minutes, kind, lead):
    hours = f"{minutes // 60} h"
    item = _card(kind=kind, subtitle=f"{lead} · {hours} left", minutes_left=minutes)

    html = _watch(rows=[{"title": "Continue watching", "items": [item]}])

    assert _captions(html) == [f"{lead} · {hours} left"]


def test_card_without_time_in_its_caption_gets_it_appended():
    item = _card(subtitle="Movie", minutes_left=120)

    html = _watch(rows=[{"title": "Continue watching", "items": [item]}])

    assert _captions(html) == ["Movie · 2 h left"]


def test_banner_carries_a_short_line_for_phones():
    banner = {
        "title": "The Long Coast",
        "line": 'Season 2 · Episode 4 · "Low Water" · 31 min left',
        "line_short": "S2 · E4 · 31 min left",
        "progress_pct": 40,
        "primary": {"label": "Resume", "href": "/watch/play/9"},
        "episodes_href": None,
        "backdrop_url": None,
    }

    html = _watch(banner=banner)

    assert "S2 · E4 · 31 min left" in html
    assert "Season 2 · Episode 4" in html


def test_search_has_a_clear_button_and_announces_outside_the_hidden_results():
    html = _watch()

    assert 'id="watch-search-clear"' in html
    top, results = html.split('id="watch-results"')
    assert 'id="watch-search-status" role="status"' in top
    # The title overlay, after the results, has a status line of its own.
    results, overlay = results.split('id="ttl"')
    assert 'role="status"' not in results
    assert "watch-search-status" not in overlay


def test_a_titles_page_does_not_hide_the_bar_of_a_tv_from_a_screen_reader():
    tag = re.search(r'<div class="ttl"[^>]*>', _watch())
    assert tag is not None
    assert 'role="dialog"' in tag.group(0)
    assert "aria-modal" not in tag.group(0)


def test_the_watch_page_loads_what_asks_the_ai():
    files = loaded_files(_watch())
    assert {"js/watch/ask.js", "js/watch/tonight.js", "css/_watch_ask.css"} <= set(files)


def test_another_language_loads_on_the_title_page_and_the_player_alone():
    assert loaded_files(_watch()).count("js/watch/languages.js") == 1
    holders = sorted(
        str(t.relative_to(TEMPLATES))
        for t in TEMPLATES.rglob("*.html")
        if "watch/languages.js" in t.read_text()
    )
    bundled = sorted(name for name, files in BUNDLES.items() if "js/watch/languages.js" in files)
    # Every other page, sign-in and a download's page among them, extends base.html.
    assert holders == ["watch_player.html"]
    assert bundled == ["watch.js"]


def test_a_phone_s_keyboard_offers_search_and_leaves_what_is_typed_alone() -> None:
    field = re.search(r'<input id="watch-search"[^>]*>', _watch())
    assert field is not None
    for attr in ('enterkeyhint="search"', 'autocapitalize="off"', 'autocorrect="off"'):
        assert attr in field.group(0)


def _choices(**over: object) -> list[str]:
    return re.findall(r'data-wn-filter="(\w+)"', _watch(username="maren", **over))


@pytest.mark.parametrize(
    ("tmdb", "picks", "choices"),
    [
        (True, True, ["all", "movie", "tv", "ai", "trending"]),
        (False, True, ["all", "movie", "tv", "ai"]),
        (True, False, ["all", "movie", "tv", "trending"]),
        (False, False, []),
    ],
)
def test_watch_next_offers_the_choices_it_can_fill(
    tmdb: bool, picks: bool, choices: list[str]
) -> None:
    assert _choices(tmdb_configured=tmdb, picks_on=picks) == choices


def test_with_neither_tmdb_nor_picks_only_an_admin_has_the_line_of_watch_next() -> None:
    assert 'id="watch-next"' not in _watch(username="maren")
    admin = _watch(username="maren", is_admin=True)
    assert 'id="watch-next"' in admin and 'role="status"' in admin
    assert "watch-next-grid" not in admin


_DOORS = [{"id": "movies", "name": "Movies", "count": 1248, "unit": "films"}]


def _recent(items: list[dict]) -> dict:
    return {
        "id": "recent",
        "title": "New in the library",
        "items": items,
        "total": len(items),
        "kind": "recent",
        "next": None,
        "page_size": 30,
    }


def _links(html: str) -> list[tuple[str, str]]:
    return re.findall(
        r'<a class="lib-link[^"]*" href="[^"]*" data-row-open="(\w+)" aria-label="([^"]*)"', html
    )


def test_new_in_the_library_links_the_whole_library_and_each_kind_with_its_count() -> None:
    card = {"ref": "movie-1", "title": "Glasshouse", "kind": "movie", "year": 2024}
    html = _watch(
        rows=[_recent([card])],
        doors=_DOORS,
        library_total=1300,
        dock_title="Just added",
    )

    # Nothing is hidden for what stands at the lead's foot: the server has left those titles out.
    assert 'aria-label="New in the library"' in html
    assert _links(html) == [
        ("library", "All titles, 1,300"),
        ("movies", "Movies, 1,248 films"),
    ]


def test_with_nothing_new_the_library_s_heading_and_links_stand_alone() -> None:
    html = _watch(doors=_DOORS, library_total=1300)

    assert ">Your library</h2>" in html
    assert "New in the library" not in html
    assert len(_links(html)) == 2
    assert "lib-link" not in _watch(library_total=1300)


def test_banner_details_opens_the_title_overlay() -> None:
    banner = {
        "title": "The Long Coast",
        "ref": "show-500",
        "href": "/show/the-long-coast-500",
        "line": "",
        "progress_pct": None,
        "primary": {"label": "Play", "href": "/watch/play/9"},
        "episodes_href": "/show/the-long-coast-500/season-1",
        "backdrop_url": None,
    }
    html = _watch(banner=banner)
    actions = html.split('class="watch-actions"', 1)[1].split("</div>", 1)[0]
    details = re.search(r'<a [^>]*data-title-ref="show-500"[^>]*>(?=Details</a>)', actions)
    assert details is not None
    assert 'href="/show/the-long-coast-500"' in details.group(0)
    assert 'data-title="The Long Coast"' in details.group(0)
    assert "watch-btn--grey" in details.group(0)
    assert "Details</a>" in actions


def _phone_rules(sheet: str) -> list[tuple[str, str]]:
    """(selectors, declarations) of every rule inside a `@media (max-width: 699.98px)` block."""
    css = re.sub(r"/\*.*?\*/", "", (CSS / sheet).read_text(encoding="utf-8"), flags=re.S)
    blocks = re.findall(r"@media \(max-width: 699\.98px\) \{((?:[^{}]*\{[^{}]*\})*)\s*\}", css)
    return [
        (head.strip(), body)
        for block in blocks
        for head, body in re.findall(r"([^{}]+)\{([^{}]*)\}", block)
    ]


def test_banner_episodes_opens_the_title_overlay_at_its_episodes() -> None:
    html = _watch(
        banner={**_BANNER, "ref": "show-500", "episodes_href": "/watch/show/500?season=2"}
    )
    link = re.search(r"<a [^>]*>Episodes</a>", html)
    assert link is not None
    assert 'href="/watch/show/500?season=2"' in link.group(0)
    assert 'data-title-ref="show-500"' in link.group(0)
    assert 'data-title-at="episodes"' in link.group(0)


def test_the_refresh_tool_is_44px_tall_below_700px() -> None:
    rules = _phone_rules("_watch_browse.css")
    assert any(
        head == ".row-tool" and re.search(r"(?<![\w-])height:\s*44px", body) for head, body in rules
    )


def test_the_icon_only_row_tool_is_44px_wide_below_700px() -> None:
    # Below 600px the long label drops away and only the icon is left: padding alone is 35px.
    rules = _phone_rules("_watch_browse.css")
    assert any(
        head == ".row-tool" and re.search(r"(?<![\w-])min-width:\s*44px", body)
        for head, body in rules
    )


def _declarations_of(sheet: str, selector: str) -> str:
    css = re.sub(r"/\*.*?\*/", "", (CSS / sheet).read_text(encoding="utf-8"), flags=re.S)
    return "".join(
        body
        for head, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
        if selector in [s.strip() for s in head.split(",")]
    )


@pytest.mark.parametrize("selector", [".ttl-rating--rt", ".ttl__error"])
def test_the_title_overlay_sets_red_text_on_the_one_red_text_token(selector: str) -> None:
    # A pink --danger-soft beside the coral leaving line made three reds on one panel.
    body = _declarations_of("_watch_detail.css", selector)
    assert re.search(r"(?<![\w-])color:\s*var\(--danger-text\)", body), body
    assert "danger-soft" not in (CSS / "_watch_detail.css").read_text(encoding="utf-8")


@pytest.mark.parametrize("part", ["::-webkit-progress-value", "::-moz-progress-bar"])
def test_a_little_progress_still_shows_a_mark_and_none_shows_nothing(part: str) -> None:
    assert "min-width: 6px" in _declarations_of("_watch.css", f'.watch-bar:not([value="0"]){part}')
    assert "min-width" not in _declarations_of("_watch.css", f".watch-bar{part}")


def _in_media(sheet: str, query: str) -> str:
    """The rules inside every `@media` block whose query holds *query*."""
    css = re.sub(r"/\*.*?\*/", "", (CSS / sheet).read_text(encoding="utf-8"), flags=re.S)
    blocks = re.findall(r"@media ([^{]*)\{((?:[^{}]*\{[^{}]*\})*)\s*\}", css)
    return "".join(body for head, body in blocks if query in head)


def _declarations_in(rules: str, selector: str) -> str:
    return "".join(
        body
        for head, body in re.findall(r"([^{}]+)\{([^{}]*)\}", rules)
        if selector in [s.strip() for s in head.split(",")]
    )


@pytest.mark.parametrize(
    ("sheet", "poster"),
    [
        ("_watch.css", ".watch-banner__poster"),
        ("_watch_detail.css", ".ttl__poster"),
    ],
)
def test_a_poster_standing_in_for_a_backdrop_keeps_its_own_shape(sheet: str, poster: str) -> None:
    body = _declarations_of(sheet, poster)

    assert "aspect-ratio: auto 2 / 3" in body and "height: auto" in body
    assert "object-fit: cover" not in body and "filter" not in body


def test_a_long_banner_title_is_marked_long_and_every_title_clamps() -> None:
    banner = {
        "title": "It",
        "line": "Movie",
        "progress_pct": None,
        "primary": {"label": "Play", "href": "/watch/play/1"},
        "episodes_href": None,
    }
    long = "An Improbable Chronicle of the Winter Orchard and the Ferryman"

    assert "watch-banner__title--long" not in _watch(banner=banner)
    assert "watch-banner__title--long" in _watch(banner={**banner, "title": long})
    assert "line-clamp: var(--title-lines)" in _declarations_of(
        "_watch.css", ".watch-banner__title"
    )


def test_a_very_long_banner_title_is_marked_longest() -> None:
    banner = {
        "title": "Dr. Aldermoor's Improbable Chronicle of the Winter Orchard, the Ferryman, "
        "and Everything That Happened After the Lanterns Went Out: Part Two",
        "line": "Movie",
        "progress_pct": None,
        "primary": {"label": "Play", "href": "/watch/play/1"},
        "episodes_href": None,
    }
    very_long = ".watch-banner__title--longest"

    assert f"watch-banner__title {very_long[1:]}" in _watch(banner=banner)


def test_forced_colors_drop_the_pictures_and_keep_progress_visible() -> None:
    forced = _in_media("_watch.css", "forced-colors: active")

    assert "display: none" in _declarations_in(forced, ".watch-banner__bg")
    bar = _declarations_in(forced, "progress.watch-bar")
    assert "forced-color-adjust: none" in bar and "CanvasText" in bar
    for part in ("::-webkit-progress-value", "::-moz-progress-bar"):
        assert "Highlight" in _declarations_in(forced, f"progress.watch-bar{part}")
    overlay = _in_media("_watch_detail.css", "forced-colors: active")
    assert "display: none" in _declarations_in(overlay, ".ttl__art")


def test_a_search_in_the_address_opens_the_page_on_its_results() -> None:
    def open_panels(html: str) -> tuple[bool, bool]:
        browse = re.search(r'<div id="watch-browse"([^>]*)>', html)
        results = re.search(r'<section class="watch-results"[^>]*>', html)
        assert browse and results
        return "hidden" in browse.group(1), "hidden" in results.group(0)

    assert open_panels(_watch(q="orchard")) == (True, False)
    assert open_panels(_watch(q="")) == (False, True)
    for key in ("genre", "person"):
        asked = SimpleNamespace(query_params={key: "28"})
        assert open_panels(_watch(request=asked)) == (True, False)


def test_the_watch_page_links_every_script_and_sheet_it_names_and_the_ones_it_needs() -> None:
    state = SimpleNamespace(username="maren", google_cast=False)
    html = _watch(request=SimpleNamespace(state=state, query_params={}))
    static = TEMPLATES.parent / "static"
    files = loaded_files(html)
    for path in files:
        assert (static / path).is_file(), path
    # Rows load their next page through watch-rows.js; Watch's styles and the player's come from the base.
    assert re.search(r'<script src="/static/bundle/watch\.js[^"]*" defer>', html)
    assert {"js/watch-rows.js", "css/_watch.css", "css/_player.css"} <= set(files)


def test_the_watch_scripts_load_in_the_order_they_need_each_other() -> None:
    files = loaded_files(_watch())
    scripts = [f[3:-3] for f in files if f.startswith("js/watch")]
    scripts.remove("watch/languages")  # with tracks, whose chooser alone calls it
    scripts.remove("watch/arrive")  # in the head, before the first paint, and needs none of them
    place = {name: n for n, name in enumerate(scripts)}

    assert scripts[0] == "watch/core"
    assert place["watch/address"] == 1
    for first, then in [
        ("keep", "search"),
        ("search", "browse"),
        ("rows-load", "grid"),
        ("grid", "explore"),
        ("search", "explore"),
        ("collection", "detail"),
    ]:
        assert place[f"watch/{first}"] < place[f"watch/{then}"]
    # It starts them all and opens what the address names.
    assert place["watch"] > place["watch/explore"]
    assert files.index("js/ratings.js") < files.index("js/watch/marks.js")


@pytest.mark.parametrize(
    ("picked", "tmdb", "leads", "never"),
    [
        (True, True, ["/settings#setg-general"], ["Pick the libraries", "Connect TMDB"]),
        (True, False, ["/settings/integrations/tmdb"], ["Pick the libraries", "Sync now"]),
        (False, True, ["/settings/libraries"], ["Connect TMDB"]),
        (False, False, ["/settings/libraries", "/settings/integrations/tmdb"], ["Sync now"]),
    ],
)
def test_an_admin_s_empty_home_asks_only_for_what_is_missing_and_leads_there(
    picked: bool, tmdb: bool, leads: list[str], never: list[str]
) -> None:
    html = _watch(is_admin=True, libraries_picked=picked, tmdb_configured=tmdb)
    empty = re.search(r'<section class="watch-empty">(.*?)</section>', html, re.S)

    assert empty
    text = empty.group(1)
    assert "Nothing to watch yet" in text
    assert re.findall(r'<a [^>]*href="([^"]*)"', text) == leads
    for words in never:
        assert words not in text
    assert ("Connect TMDB" in text) is not tmdb
    assert ("Pick the libraries" in text) is not picked
    # No scan may have run yet, so nothing is said of what the libraries hold.
    assert "library is empty" not in text
    for href in leads:
        section, _, sub = href.removeprefix("/settings").split("#")[0].strip("/").partition("/")
        assert not section or settings_section_valid(section, sub or None)


@pytest.mark.parametrize(
    ("picked", "tmdb", "leads"),
    [
        (True, True, ["/settings/downloading", "/settings#setg-general"]),
        (True, False, ["/settings/integrations/tmdb", "/settings/downloading"]),
        (False, True, ["/settings/libraries", "/settings/downloading"]),
    ],
)
def test_an_admin_s_empty_home_with_no_downloading_set_up_leads_there(
    picked: bool, tmdb: bool, leads: list[str]
) -> None:
    html = _watch(
        is_admin=True, libraries_picked=picked, tmdb_configured=tmdb, downloads_unset=True
    )
    empty = re.search(r'<section class="watch-empty">(.*?)</section>', html, re.S)

    assert empty
    assert "set up downloading" in empty.group(1)
    assert "something to download" not in empty.group(1)
    assert "to download." not in empty.group(1)
    assert re.findall(r'<a [^>]*href="([^"]*)"', empty.group(1)) == leads


@pytest.mark.parametrize("tmdb", [True, False])
def test_an_empty_home_promises_no_download_while_downloads_are_switched_off(tmdb: bool) -> None:
    html = _watch(is_admin=True, libraries_picked=True, tmdb_configured=tmdb, downloads_off=True)
    empty = re.search(r'<section class="watch-empty">(.*?)</section>', html, re.S)

    assert empty
    assert "download" not in empty.group(1)
    # Its words name Settings, so a button opens it.
    assert 'href="/settings#setg-general"' in empty.group(1)


def test_a_viewer_s_empty_home_sends_them_to_whoever_runs_it() -> None:
    html = _watch(is_admin=False)
    empty = re.search(r'<section class="watch-empty">(.*?)</section>', html, re.S)

    assert empty
    assert "ask whoever runs mediaman" in empty.group(1)
    assert "<a " not in empty.group(1)


def test_an_admin_whose_scans_found_titles_watch_cannot_open_is_sent_to_all_titles() -> None:
    html = _watch(is_admin=True, tmdb_configured=True, library_total=3)
    empty = re.search(r'<section class="watch-empty">(.*?)</section>', html, re.S)

    assert empty
    assert "can’t open what the scans found" in empty.group(1)
    assert "see all titles below" in empty.group(1)
    assert "Your library is empty" not in empty.group(1)


def test_a_library_with_titles_or_a_plex_error_has_no_empty_state() -> None:
    row = {"title": "Movies", "items": [_card()], "library": True}

    assert "watch-empty" not in _watch(rows=[row])
    assert "watch-empty" not in _watch(watch_error="not_set_up")


def _scrim_at(sheet: str, selector: str, position: float) -> float:
    """The scrim alpha (%) of the selector's gradient at *position* % of its length."""
    body = _declarations_of(sheet, selector)
    found = re.findall(r"(?:--scrim\) (\d+)%, )?transparent\)? (\d+)%", body)
    stops = [(float(pos), float(alpha or 0)) for alpha, pos in found]
    for (p0, a0), (p1, a1) in itertools.pairwise(stops):
        if p0 <= position <= p1:
            return a0 + (a1 - a0) * (position - p0) / (p1 - p0)
    raise AssertionError(stops)


def test_a_four_line_card_title_sits_on_at_least_half_dark() -> None:
    # Four lines of 14px reach a third of the way up a poster; white on a pale one needs about half.
    assert _scrim_at("_watch.css", ".watch-card__poster::after", 67) >= 50


class _Tree(HTMLParser):
    """Every element's tag and attributes, each with the tags it stands in."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.found: list[tuple[str, dict, list[str]]] = []
        self._open: list[str] = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.found.append((tag, dict(attrs), list(self._open)))
        if tag not in ("img", "input", "br", "hr", "meta", "link", "use", "path"):
            self._open.append(tag)

    def handle_endtag(self, tag):
        if tag in self._open:
            while self._open.pop() != tag:
                pass

    def having(self, attr: str) -> list[dict]:
        return [a for _tag, a, _in in self.found if attr in a]


def _marked(**over: object) -> dict:
    return _card(mark_kind="movie", mark_key="1", dismiss_ref=None, **over)


_BANNER = {
    "why": {"kind": "resume", "words": "Continue watching · you watched it today"},
    "title": "Salt & Iron",
    "ref": "movie-1",
    "line": "31 min left",
    "progress_pct": 40,
    "primary": {"label": "Resume", "href": "/watch/play/1"},
    "episodes_href": None,
    "backdrop_url": None,
    "dismiss_ref": "movie-1",
}


def test_a_card_has_its_eye_only_when_it_can_be_marked() -> None:
    tree = _Tree(_watch(rows=[{"title": "Movies", "items": [_marked(), _card()]}]))
    [eye] = tree.having("data-mark-toggle")
    assert (eye["data-mark-toggle"], eye["aria-pressed"]) == ("movie/1", "false")
    assert not tree.having("data-watch-more") and not tree.having("data-card-rate")
    cards = [a for t, a, _ in tree.found if t == "article"]
    assert [c.get("data-mark") for c in cards] == ["movie/1", None]


def test_an_admin_s_card_has_one_button_named_for_its_title_that_opens_a_menu() -> None:
    tree = _Tree(_watch(rows=[{"title": "All", "items": [_marked(admin={"key": 1})]}]))
    [more] = tree.having("data-watch-more")
    said = (more["aria-label"], more["aria-haspopup"], more["aria-expanded"])
    assert said == ("More for Brightwater", "menu", "false")


def _doubles(html: str) -> list[ET.Element]:
    return [
        ET.fromstring(svg) for svg in re.findall(r'<svg class="rate-th rate-th--2.*?</svg>', html)
    ]


def _loved_and_hated(first: int) -> list[dict]:
    return [
        _marked(tmdb_ref=f"tmdb-movie-{first}", level=2),
        _marked(tmdb_ref=f"tmdb-movie-{first + 1}", level=-2),
    ]


def test_a_card_s_double_thumb_cuts_its_back_hand_away_with_a_mask_of_its_own() -> None:
    doubles = _doubles(_watch(rows=[{"title": "Movies", "items": _loved_and_hated(6)}]))
    assert len(doubles) == 2
    ids = []
    for svg in doubles:
        [mask] = svg.iter("mask")
        [held] = [
            g for g in svg.iter("g") if g.get("mask") and g.find(".//g[@class='b']") is not None
        ]
        assert held.get("mask") == f"url(#{mask.get('id')})"
        [cut] = mask.findall(".//g[@class='f']/path")
        [front] = [p for p in svg.findall("g/g[@class='f']/path") if p.get("class") != "ink"]
        assert (cut.get("d"), cut.get("fill"), cut.get("stroke"), cut.get("stroke-width")) == (
            front.get("d"),
            "#000",
            "#000",
            "5",
        )
        ids.append(mask.get("id"))
    assert len(set(ids)) == len(ids)


def _reach(at: str) -> tuple[float, float, float, float]:
    """Where a hand drawn in a 24-unit square, placed *at*, can be, as it springs and tilts."""
    found = re.fullmatch(r"translate\(([-\d.]+) ([-\d.]+)\) scale\(([-\d.]+)\)", at)
    assert found, at
    x, y, scale = map(float, found.groups())
    swing = 8  # the furthest a pop or a tilt takes a hand off its place
    return x - swing, y - swing, x + 24 * scale + swing, y + 24 * scale + swing


def _holds(node: ET.Element, reach: tuple[float, float, float, float]) -> bool:
    x, y, width, height = (float(node.get(k)) for k in ("x", "y", "width", "height"))
    return x <= reach[0] and y <= reach[1] and x + width >= reach[2] and y + height >= reach[3]


def test_a_card_s_double_thumb_mask_shows_all_of_the_back_hand_but_the_front_one_s_shape() -> None:
    for svg in _doubles(_watch(rows=[{"title": "Movies", "items": _loved_and_hated(6)}])):
        [mask] = svg.iter("mask")
        [rect] = mask.findall("rect")
        [placed] = [g for g in svg.iter("g") if g.find("g[@class='b']") is not None]
        reach = _reach(placed.get("transform"))
        assert rect.get("fill") == "#fff"
        assert _holds(mask, reach) and _holds(rect, reach)


def test_a_card_s_double_thumb_has_a_back_hand_without_the_cuff_that_would_show_between_them() -> (
    None
):
    for svg in _doubles(_watch(rows=[{"title": "Movies", "items": _loved_and_hated(6)}])):
        # Its outline and the fill of the person's own level alike.
        backs = [p.get("d") for p in svg.findall(".//g[@class='b']/path")]
        front = svg.find("g/g[@class='f']/path").get("d")
        assert backs and all(b.count("M") == 1 and front.endswith(b) for b in backs)


@pytest.mark.parametrize("cuts", [{}, {"cuts": None}])
def test_a_card_drawn_without_its_page_s_mask_numbers_fails_whatever_its_rating(
    cuts: dict,
) -> None:
    card = _ENV.get_template("_watch_card.html").module.card  # type: ignore[attr-defined]
    with pytest.raises(jinja2.TemplateRuntimeError):
        card(_card(tmdb_ref="tmdb-movie-6", level=1), **cuts)


def _cuts(html: str) -> list[str]:
    return [svg.find("mask").get("id") for svg in _doubles(html)]


def test_each_page_numbers_its_thumb_masks_from_the_start_whatever_was_drawn_before() -> None:
    rows = [{"title": "Movies", "items": _loved_and_hated(6)}]
    assert _cuts(_watch(rows=rows)) == _cuts(_watch(rows=rows)) == ["th-cut-s1", "th-cut-s2"]


def test_the_rows_and_the_grid_of_one_page_share_its_thumb_masks_numbers() -> None:
    grid = {"id": "library", "title": "All titles", "items": _loved_and_hated(8), "total": 2}
    ids = _cuts(_watch(rows=[{"title": "Movies", "items": _loved_and_hated(6)}], grid=grid))
    assert len(ids) == 4 and len(set(ids)) == 4


def test_a_card_is_drawn_with_the_person_s_rating_and_mark_and_one_tab_stop() -> None:
    items = [
        _marked(tmdb_ref="tmdb-movie-6", level=-2, watched=True),
        _card(mark_kind=None, mark_key=None, tmdb_ref="tmdb-tv-7", level=None),
    ]
    html = _watch(rows=[{"title": "Movies", "items": items}])
    tree = _Tree(html)
    thumbs = tree.having("data-card-rate")
    assert [t["aria-label"] for t in thumbs] == ["Rate Brightwater: Strong no", "Rate Brightwater"]
    assert "is-down" in thumbs[0]["class"] and "rate-th--down is-on" in html
    eyes = tree.having("data-mark-toggle")
    assert [(e["data-mark-toggle"], e["aria-pressed"], e["aria-label"]) for e in eyes] == [
        ("movie/1", "true", "Mark as watched"),
        ("tmdb-tv-7", "false", "Mark show as watched"),
    ]
    assert [c.get("data-level") for c in tree.having("data-tmdb-ref")] == ["-2", None]
    assert [b.get("tabindex") for b in (*thumbs, *eyes)] == ["-1", "-1", None, None]


@pytest.mark.parametrize(
    ("over", "drawn"),
    [
        (
            {"tmdb_ref": "tmdb-movie-7", "dismiss_ref": "show-2", "admin": {"key": 1}},
            ["x", "more", "eye", "thumb"],
        ),
        ({"mark_kind": "movie", "mark_key": 1, "admin": {"key": 1}}, ["more", "eye"]),
        ({"dismiss_ref": "show-2", "admin": {"key": 1}}, ["x", "more"]),
    ],
)
def test_a_card_s_buttons_come_in_the_page_in_the_order_they_stand_on_screen(
    over: dict, drawn: list[str]
) -> None:
    html = _watch(rows=[{"title": "Rows", "items": [_card(**over)]}])
    tools = re.findall(r'<button type="button" class="card-tool card-tool--(\w+)[^>]*>', html)
    row = re.search(r"\n\.card-tools \{([^}]*)\}", (CSS / "_watch_cards.css").read_text())
    assert row and "row-reverse" not in row[1]
    assert tools == drawn
    # One Tab stop: the first drawn, at the left (a touch screen's script moves it to the thumb,
    # which it draws alone).
    buttons = re.findall(r'<button type="button" class="card-tool card-tool--[^>]*>', html)
    assert ["tabindex" in b for b in buttons] == [False] + [True] * (len(drawn) - 1)


def test_a_card_s_thumb_is_the_one_the_script_draws() -> None:
    script = (TEMPLATES.parent / "static" / "js" / "ratings.js").read_text(encoding="utf-8")
    hand = "".join(re.findall(r"'(M3 11[^']*|M8\.4[^']*|l-1\.1[^']*)'", script))
    html = _watch(rows=[{"title": "Movies", "items": [_marked(tmdb_ref="tmdb-movie-6", level=1)]}])
    assert f'<path d="{hand}"/><path class="ink" d="{hand}"/>' in html


def test_a_watched_poster_says_so_in_words_and_not_with_the_tick_of_in_library() -> None:
    html = _watch(rows=[{"title": "Movies", "items": [_marked(watched=True)]}])
    badge = re.search(r'<span class="watch-badge watch-badge--watched">(.*?)</span></span>', html)
    assert badge
    assert '<span class="watch-badge__word">Watched' in badge.group(1)
    assert "#i-eye" in badge.group(1) and "#i-check" not in badge.group(1)


def test_dismiss_is_offered_by_a_continue_watching_card_and_its_banner_alone() -> None:
    item = {**_marked(), "dismiss_ref": "movie-1"}
    rows = [{"title": "Continue watching", "items": [item]}]
    tree = _Tree(_watch(banner=_BANNER, rows=rows))
    assert [a["data-dismiss-ref"] for a in tree.having("data-dismiss-ref")] == ["movie-1"] * 2
    labels = [b["aria-label"] for b in tree.having("data-watch-dismiss")]
    assert labels == [f"Dismiss {t} from Up next" for t in ("Salt & Iron", "Brightwater")]

    other = _Tree(
        _watch(
            banner={**_BANNER, "dismiss_ref": None},
            rows=[{"title": "Movies", "items": [_marked()]}],
        )
    )
    assert not other.having("data-dismiss-ref") and not other.having("data-watch-dismiss")


def test_no_button_stands_in_a_link() -> None:
    pages = [
        _watch(
            banner=_BANNER,
            rows=[{"title": "Leaving soon", "items": [_marked(leaving_days=2, keep_id="m1")]}],
        ),
    ]
    for html in pages:
        tree = _Tree(html)
        assert any(tag == "button" for tag, _a, _in in tree.found)
        assert not [a for tag, a, around in tree.found if tag == "button" and "a" in around]


def test_a_long_library_row_draws_its_first_page_and_where_to_go_on() -> None:
    row = {
        "title": "Movies",
        "items": [_marked(title=f"Film {n}") for n in range(5)],
        "library": True,
        "kind": "movies",
        "page_size": 3,
        "next": "c1",
    }
    tree = _Tree(_watch(rows=[row]))
    assert len(tree.having("data-mark")) == 3
    [viewport] = tree.having("data-row-next")
    assert (viewport["data-row-kind"], viewport["data-row-next"]) == ("movies", "c1")

    whole = _Tree(_watch(rows=[{**row, "next": None}]))
    assert len(whole.having("data-mark")) == 5 and not whole.having("data-row-next")


def test_a_row_says_how_many_titles_it_has_beyond_those_it_draws() -> None:
    row = {"title": "Movies", "items": [_marked(title=f"Film {n}") for n in range(5)], "total": 40}
    [section] = _Tree(_watch(rows=[row])).having("data-row-total")
    assert section["data-row-total"] == "40"


def test_a_filter_of_no_titles_is_drawn_hidden_unless_it_is_the_one_shown() -> None:
    def offered(type_: str) -> list[str]:
        counts = {"": 5, "movies": 5, "tv": 0, "anime": 0, "unseen": 2, "evicted": 1, "kept": 0}
        grid = {"id": "library", "title": "All titles", "items": [], "total": 5}
        html = _watch(grid={**grid, "type": type_, "counts": counts}, library_types=TYPES)
        filters = _Tree(html).having("data-grid-filter")
        return [f["data-grid-filter"] for f in filters if "hidden" not in f]

    assert offered("") == ["", "movies", "unseen", "evicted"]
    assert offered("anime") == ["", "movies", "anime", "unseen", "evicted"]


def test_a_library_with_no_titles_has_no_filters_or_disk_line_over_its_empty_state() -> None:
    counts = {"": 0, "movies": 0, "tv": 0, "anime": 0, "unseen": 0, "evicted": 0, "kept": 0}
    grid = {
        "id": "library",
        "title": "All titles",
        "items": [],
        "total": 0,
        "type": "",
        "counts": counts,
        "fact": "0 B on disk",
        "empty": {"title": "Your library is empty", "link": "Open Settings", "href": "/settings"},
    }
    html = _watch(grid=grid, library_types=TYPES)

    assert "Your library is empty" in html
    assert 'data-grid-filter=""' not in html
    assert "0 B on disk" not in html


def test_a_card_with_no_poster_asks_for_no_picture_and_is_tinted_by_its_title_and_kind() -> None:
    items = [
        _card(title="Har Har Gange", poster_url=None),
        _card(kind="show", title="Harry", poster_url=None, href="/watch/show/15722"),
        _card(title="Brightwater"),
    ]
    html = _watch(rows=[{"title": "Trending", "items": items}])
    posters = re.findall(r'<span class="watch-card__poster"([^>]*)>\s*(<img)?', html)

    assert posters == [
        (' data-tint="1" data-noart', ""),
        (' data-tint="1" data-tv data-noart', ""),
        (' data-tint="2"', "<img"),
    ]


def test_a_banner_with_no_picture_draws_its_stand_in_tinted_by_its_title_and_kind() -> None:
    banner = {
        "title": "Harimogu Harry",
        "ref": "show-26963",
        "line": "TV",
        "progress_pct": None,
        "primary": {"label": "Play", "href": "/watch/play/1"},
        "episodes_href": None,
    }
    html = _watch(banner=banner)

    assert '<span class="watch-banner__blank" data-tint="3" data-tv aria-hidden="true">' in html
    assert '<img class="watch-banner__' not in html


def test_a_season_or_episode_card_stands_in_with_the_tv_glyph_and_a_film_with_the_film_one() -> (
    None
):
    items = [
        _card(kind="season", poster_url=None),
        _card(kind="episode", poster_url=None, href=None),
        _card(kind=None, media_type="tv_season", poster_url=None, href=None),
        _card(poster_url=None),
    ]
    html = _watch(rows=[{"title": "Trending", "items": items}])
    posters = re.findall(r'<span class="watch-card__poster"([^>]*)>', html)

    assert ["data-tv" in p for p in posters] == [True, True, True, False]


@pytest.mark.parametrize(
    ("poster", "src"),
    [
        (
            "/api/poster/1",
            '/api/poster/1?w=200" srcset="/api/poster/1?w=200 1x, /api/poster/1?w=480 2x"',
        ),
        ("/api/poster/1?w=200", '/api/poster/1?w=200" alt'),
        ("/api/watch/img/tmdb/w342/a.jpg", '/api/watch/img/tmdb/w342/a.jpg" alt'),
    ],
)
def test_a_library_poster_is_asked_for_at_card_size_for_the_screen_and_a_sized_one_is_left_alone(
    poster: str, src: str
) -> None:
    html = _watch(rows=[{"title": "Movies", "items": [_card(poster_url=poster)]}])

    assert f'<img src="{src}' in html and 'decoding="async"' in html


def test_an_evicted_card_writes_no_style_the_page_s_policy_would_refuse() -> None:
    for step, pct in (("evicted", None), ("downloading", 42), ("ready", None)):
        assert " style=" not in _grid(_evicted(step, pct))


@pytest.mark.parametrize(
    ("state", "pct", "said"),
    [
        ("waiting_for_space", None, "Waiting for space"),
        ("needs_attention", None, "Needs attention"),
        ("searching", None, "Still looking"),
        ("downloading", 100, "Almost ready"),
    ],
)
def test_a_card_the_server_draws_words_a_download_as_the_script_s_does(state, pct, said) -> None:
    badge = _grid(_evicted(state, pct)).split("watch-badge--state", 1)[1].split("</span>", 1)[0]

    assert badge.endswith(f"</svg>{said}")


def test_a_card_the_server_draws_says_that_a_download_stands_still() -> None:
    held = {**_evicted("downloading", 34), "download_says": {"text": "On hold", "icon": "i-clock"}}
    badge = _grid(held).split("watch-badge--state", 1)[1].split("</span>", 1)[0]

    assert badge.endswith("</svg>34% · On hold")
