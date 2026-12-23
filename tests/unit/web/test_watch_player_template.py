"""The Watch player page: CSP-safe markup and the context handed to player.js."""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

import jinja2
import pytest

from mediaman.domain.library.metadata.plex_quality import quality_rows
from mediaman.domain.library.metadata.plex_watch import PlexItem
from tests.helpers.assets import loaded_files

TEMPLATES = Path(__file__).resolve().parents[3] / "src/mediaman/web/templates"
_ENV = jinja2.Environment(loader=jinja2.FileSystemLoader(TEMPLATES), autoescape=True)

EPISODE = {
    "item": {
        "rating_key": "501",
        "title": "The Long Coast",
        "subtitle": "S2 · E4 · Low Water",
        "duration_s": 3000.0,
        "show_key": "77",
    },
    "start_s": 1152.5,
    "back_href": "/watch/show/77?season=2",
    "next": {"href": "/watch/play/502", "label": "S2 · E5 · High Tide", "show_key": "77"},
    "show_href": "/show/the-long-coast-77/season-2",
    "leaving": {"days": 2, "keep_id": "88"},
}
LAST_EPISODE = {**EPISODE, "next": None, "leaving": None}
MOVIE = {
    "item": {
        "rating_key": "900",
        "title": "Harbour Lights",
        "subtitle": "2019",
        "duration_s": 6120.0,
    },
    "start_s": 0,
    "back_href": "/watch/movie/900",
    "next": None,
    "show_href": None,
    "leaving": None,
}
CONTEXTS = {"episode": EPISODE, "last_episode": LAST_EPISODE, "movie": MOVIE}


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.elements: list[tuple[str, dict[str, str | None]]] = []
        self.text: dict[int, str] = {}
        self._open: list[int] = []

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))
        if tag in ("button", "a"):
            self._open.append(len(self.elements) - 1)

    def handle_endtag(self, tag):
        if tag in ("button", "a") and self._open:
            self._open.pop()

    def handle_data(self, data):
        for i in self._open:
            self.text[i] = self.text.get(i, "") + data

    def player(self) -> dict[str, str | None]:
        return next(a for t, a in self.elements if a.get("id") == "player")

    def controls(self) -> list[str]:
        """Every button and link, as its label and text."""
        return [
            " ".join(f"{a.get('aria-label') or ''} {self.text.get(i, '')}".split())
            for i, (t, a) in enumerate(self.elements)
            if t in ("button", "a")
        ]


def _render(ctx: dict) -> tuple[str, _Page]:
    html = _ENV.get_template("watch_player.html").render(**ctx)
    page = _Page()
    page.feed(html)
    return html, page


@pytest.mark.parametrize("name", CONTEXTS)
def test_page_has_no_inline_script_or_style(name):
    _, page = _render(CONTEXTS[name])
    inline = [a for t, a in page.elements if t == "script" and not a.get("src")]
    assert inline == []
    assert [t for t, a in page.elements if "style" in a] == []


@pytest.mark.parametrize(("role", "told"), [("admin", True), ("viewer", False)])
def test_a_page_tells_its_scripts_when_an_admin_reads_it(role, told):
    request = SimpleNamespace(
        state=SimpleNamespace(username="maren", user_role=role, google_cast=False)
    )
    _, page = _render({**EPISODE, "request": request})
    body = next(a for t, a in page.elements if t == "body")
    assert ("data-admin" in body) is told


def test_hls_loads_before_the_player_script():
    _, page = _render(EPISODE)
    srcs = [a["src"] for t, a in page.elements if t == "script" and a.get("src")]
    assert srcs.index("/static/vendor/hls/hls.min.js?v=") < srcs.index("/static/js/player.js?v=")


def test_the_hls_worker_the_player_names_is_one_of_its_static_files():
    _, page = _render(EPISODE)
    worker = page.player()["data-hls-worker"] or ""
    assert worker.startswith("/static/") and worker.endswith("?v=")
    assert (TEMPLATES.parent / worker.removesuffix("?v=").removeprefix("/")).is_file()


def test_the_hls_worker_the_player_names_is_of_the_same_hls_js_as_the_page_loads():
    _, page = _render(EPISODE)
    hls = next(
        a["src"] for t, a in page.elements if t == "script" and "/hls" in (a.get("src") or "")
    )
    worker = page.player()["data-hls-worker"] or ""

    def version(url: str) -> str:
        text = (TEMPLATES.parent / url.removesuffix("?v=").removeprefix("/")).read_text()
        found = re.findall(r"hls\.js version (\d+\.\d+\.\d+)", text)
        assert len(set(found)) == 1, url
        return found[0]

    assert version(worker) == version(hls)


def test_the_ways_to_a_tv_load_before_the_player_and_googles_only_where_allowed():
    def scripts(**state):
        request = SimpleNamespace(state=SimpleNamespace(username="maren", **state))
        html, _ = _render({**EPISODE, "request": request})
        files = loaded_files(html)
        return [
            f.split("/")[-1]
            for f in files
            if f.endswith(".js") and ("/watch/" in f or "player" in f)
        ]

    ours = ["another-copy.js", "play-on.js", "tracks.js", "languages.js", "airplay.js"]
    assert scripts() == [*ours, "player.js"]
    assert scripts(google_cast=False) == [*ours, "player.js"]
    assert scripts(google_cast=True) == [*ours, "cast-sender.js", "player.js"]


def test_nothing_says_there_is_a_tv_before_one_is_known():
    _, page = _render(EPISODE)
    buttons = [a for t, a in page.elements if t == "button" and "data-play-on" in a]
    assert [("hidden" in a) for a in buttons] == [True, True]
    away = [a for t, a in page.elements if "data-away" in a or "data-away-end" in a]
    assert [("hidden" in a) for a in away] == [True, True]


def test_what_rates_a_title_loads_before_the_player_script():
    _, page = _render(MOVIE)
    srcs = [a["src"] for t, a in page.elements if t == "script" and a.get("src")]
    assert srcs.index("/static/js/ratings.js?v=") < srcs.index("/static/js/player.js?v=")
    assert "/static/css/_ratings.css?v=" in [a.get("href") for t, a in page.elements if t == "link"]


@pytest.mark.parametrize("name", CONTEXTS)
def test_data_attributes_carry_the_context(name):
    ctx = CONTEXTS[name]
    _, page = _render(ctx)
    root = page.player()
    assert json.loads(root["data-item"]) == ctx["item"]
    assert float(root["data-start-s"]) == ctx["start_s"]
    assert root["data-back-href"] == ctx["back_href"]
    assert json.loads(root["data-next"]) == ctx["next"]
    assert root["data-show-href"] == (ctx["show_href"] or "")


@pytest.mark.parametrize(("place_s", "attribute"), [(0.0, "0.0"), (12.5, "12.5"), (None, "")])
def test_the_place_saved_is_told_apart_from_none(place_s, attribute):
    _, page = _render({**EPISODE, "start_s": 0, "place_s": place_s})
    assert page.player()["data-place-s"] == attribute


@pytest.mark.parametrize("state", ["next", "end", "unknown"])
def test_the_page_says_whether_the_next_episode_is_known(state):
    _, page = _render({**EPISODE, "next_state": state})
    assert page.player()["data-next-state"] == state


def test_hostile_title_stays_data():
    title = """It's "<script>alert(1)</script>" & more"""
    ctx = {**MOVIE, "item": {**MOVIE["item"], "title": title}}
    _, page = _render(ctx)
    assert json.loads(page.player()["data-item"])["title"] == title
    assert [t for t, a in page.elements if t == "script" and not a.get("src")] == []


def test_the_player_says_nothing_of_leaving_and_offers_no_keep_even_when_told_a_title_leaves():
    _, page = _render(EPISODE)
    controls = page.controls()
    assert any("Next episode" in c for c in controls)
    assert not any("Leaving" in c or "Keep" in c for c in controls)
    assert not [a for t, a in page.elements if "data-keep-days" in a or "data-leaving" in a]


@pytest.mark.parametrize("name", ["last_episode", "movie"])
def test_without_a_next_episode_none_is_offered(name):
    _, page = _render(CONTEXTS[name])
    assert not any("Next episode" in c for c in page.controls())


def test_an_item_without_media_details_offers_original_and_the_three_basic_qualities():
    item = PlexItem("episode", "501", "Low Water", "", None, 3000, "2", None, False)
    _, page = _render({**EPISODE, "qualities": quality_rows(item)})
    offered = json.loads(page.player()["data-qualities"])
    assert [r["id"] for r in offered] == ["original", "best", "medium", "low"]


@pytest.mark.parametrize("name", CONTEXTS)
def test_icon_controls_show_no_words_but_carry_a_name_and_a_tooltip(name):
    _, page = _render(CONTEXTS[name])
    icons = [
        (i, a)
        for i, (t, a) in enumerate(page.elements)
        if t in ("button", "a") and {"player-btn", "player-back"} & set(a["class"].split())
    ]
    assert any("data-fullscreen" in a for _, a in icons)
    for i, a in icons:
        assert page.text.get(i, "").strip() == ""
        assert a["title"].startswith(a["aria-label"])


def test_the_next_episode_carries_its_still_and_the_show_s_backdrop_in_its_place():
    next_episode = {"href": "/watch/play/502?from=%2Fwatch", "label": "S2 · E5", "show_key": "77"}
    _, page = _render({**EPISODE, "next": next_episode})
    still = next(a for t, a in page.elements if t == "img" and "data-still" in a and "src" in a)
    # As wide as a backdrop: the card is drawn up to 440 px wide.
    assert still["src"] == "/api/watch/thumb/502?w=1280"
    assert still["data-fallback"] == "/api/poster/77?kind=art"
    # Nothing of it shows until it is there.
    assert "hidden" in still


def test_a_next_episode_still_to_come_keeps_its_place_and_offers_nothing():
    _, page = _render({**LAST_EPISODE, "next_state": "pending"})
    slot = [a for _, a in page.elements if "data-next-wait" in a]
    assert [(a["class"], a["aria-hidden"]) for a in slot] == [("player-btn", "true")]
    assert not any("Next episode" in c for c in page.controls())
    assert not any("data-upnext" in a for _, a in page.elements)


def test_what_follows_asked_for_alone_carries_what_the_player_fills_in():
    html = _ENV.get_template("_watch_player_next.html").render(
        next=EPISODE["next"], next_state="next", show_href=EPISODE["show_href"]
    )
    page = _Page()
    page.feed(html)
    root = page.player()
    assert (json.loads(root["data-next"]), root["data-next-state"]) == (EPISODE["next"], "next")
    slots = [a["data-slot"] for _, a in page.elements if "data-slot" in a]
    assert slots == ["next", "upnext"]
    assert any("Next episode: S2 · E5" in c for c in page.controls())
    assert any("data-upnext" in a for _, a in page.elements)


def test_the_list_of_shortcuts_names_every_key_the_player_answers():
    html, _ = _render(EPISODE)
    card = html.split("data-keys ", 1)[1].split("</dl>", 1)[0]
    keys = {part.split(">", 1)[1].split("</kbd>")[0] for part in card.split("<kbd")[1:]}
    assert {"Space", "K", "C", "M", "F", "S", "?", "Home", "End", "PgUp", "PgDn"} <= keys


def test_the_shortcuts_say_what_the_arrows_and_pages_do_on_the_bar():
    html, _ = _render(EPISODE)
    card = html.split("data-keys ", 1)[1].split("</dl>", 1)[0]
    rows = [
        (
            " ".join(k.split("</kbd>")[0].split(">")[-1] for k in row.split("<kbd")[1:]),
            row.split("<dd>")[1].split("</dd>")[0],
        )
        for row in card.split("<div>")[1:]
    ]
    # Up and Page Up go on, as on the bar they do.
    assert ("↑ ↓", "Volume") in rows
    assert ("↑ ↓", "On the bar: skip 10 seconds") in rows
    assert ("PgUp PgDn", "On the bar: a minute on or back") in rows
