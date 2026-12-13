"""What every mail must hold, whichever it is: text that reads at the AA contrast in a light and a
dark mail, colours Outlook can draw, no broken picture box, and buttons that name their own font."""

from __future__ import annotations

import re
import struct
import zlib
from collections.abc import Callable, Iterator

import pytest
from jinja2 import Environment, FileSystemLoader

from mediaman.app_factory import _STATIC_DIR
from mediaman.services.mail.newsletter.render import _TEMPLATE_DIR
from tests.unit.services.mail.test_download_ready_email import _render as _ready

_HEX = r"#[0-9a-f]{6}"
_PAGE = ("#ffffff", "#f2f2f4")  # the card, and the page around it
_ENV = Environment(loader=FileSystemLoader(str(_TEMPLATE_DIR)), autoescape=True)


def _luminance(hex_colour: str) -> float:
    def channel(i: int) -> float:
        c = int(hex_colour[i : i + 2], 16) / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(1) + 0.7152 * channel(3) + 0.0722 * channel(5)


def _contrast(one: str, other: str) -> float:
    light, dark = sorted([_luminance(one), _luminance(other)], reverse=True)
    return (light + 0.05) / (dark + 0.05)


def _pick(title: str, category: str, **more: object) -> dict:
    return {
        "id": 1,
        "title": title,
        "media_type": "movie",
        "category": category,
        "reason": "A reason.",
        "poster_url": "https://example/p.jpg",
        "rating": 7.5,
        **more,
    }


def _newsletter(pictures: bool = True) -> str:
    ctx: dict = {
        "report_date": "12 December",
        "preheader": "Preview.",
        "base_url": "https://example",
        "dashboard_url": "https://example",
        "unsubscribe_url": "https://example/unsubscribe",
        "trial": True,
        "new_items": [
            {
                "title": "Fresh",
                "media_type": "movie",
                "poster_url": "https://example/n.jpg",
                "watch_url": "https://example/movie/fresh",
            }
        ],
        "more_new": 2,
        "this_week_items": [
            _pick("Mine", "personal", download_state="queued"),
            _pick("Theirs", "trending", download_url="https://example/download/t"),
        ],
        "unlisted_picks": 1,
        "coming_items": [
            {"title": "Soon", "line": "Movie", "when": "18 Dec", "poster_url": "https://e/c.jpg"}
        ],
        "evicted_items": [
            {
                "title": "Gone",
                "kind": "TV · Season 2",
                "evicted_on": "today",
                "poster_url": "https://example/e.jpg",
                "redownload_url": "https://example/download/r",
            }
        ],
        "unlisted_evicted": 1,
        "storage": {
            "free": "45 GB",
            "reclaimable": "1.16 TB",
            "total": "1.6 TB",
            "rword": "would be reclaimable",
            "note": [],
            "parts": [
                ("Stays", 25.0, "#0071e3", "sty"),
                ("Reclaimable", 72.0, "#a8cbf3", "rec"),
                ("Free", 3.0, "#ffffff", "fre"),
            ],
        },
    }
    if not pictures:
        for group in ("new_items", "coming_items", "evicted_items", "this_week_items"):
            for item in ctx[group]:
                item["poster_url"] = ""
    return _ENV.get_template("newsletter.html").render(**ctx)


def _ready_mail(pictures: bool = True) -> str:
    return _ready(
        title="The Salt Road",
        season_label="Season 2",
        poster_src="https://mm.example/p.jpg" if pictures else "",
        backdrop_src="https://mm.example/b.jpg" if pictures else "",
        meta={"year": "2025", "media_label": "Movie", "runtime": "134", "director": "Li Ma"},
        ratings={"rating": "7.9", "imdb_rating": "7.8", "rt_rating": "91%"},
        description="A map-maker leaves the coast.",
        watch_url="https://mm.example/watch",
        site="https://mm.example",
    )


MAILS: dict[str, Callable[..., str]] = {"newsletter": _newsletter, "ready": _ready_mail}
every_mail = pytest.mark.parametrize("mail", MAILS.values(), ids=MAILS.keys())


def _found(pattern: str, text: str) -> str | None:
    match = re.search(pattern, text)
    return match.group(1) if match else None


def _texts(html: str) -> Iterator[tuple[list[str], str, str | None]]:
    """Each tag of the body that colours its text: its classes, its colour, and the plate under
    it (its own background, or its cell's, as a button's link has), or None on the page."""
    body = html.split("<body", 1)[1]
    for tag in re.finditer(r"<[a-z]+\b[^>]*>", body):
        style = _found(r'style="([^"]*)"', tag.group(0)) or ""
        text = _found(rf"(?<![\w-])color:({_HEX})", style)
        if not text or "display:none" in style:
            continue
        cell = body[body.rfind("<", 0, tag.start()) : tag.start()]
        plate = next(
            (
                _found(pattern, where)
                for where in (tag.group(0), cell if cell.startswith("<td") else "")
                for pattern in (rf"(?<![\w-])background:({_HEX})", rf'bgcolor="({_HEX})"')
                if _found(pattern, where)
            ),
            None,
        )
        yield (_found(r'class="([^"]*)"', tag.group(0)) or "").split(), text, plate


def _dark_rules(html: str) -> dict[str, str]:
    dark = re.search(r"@media \(prefers-color-scheme:dark\)\{(.*?)\n\}", html, re.S).group(1)
    return dict(re.findall(r"\.([\w-]+)\{([^}]*)\}", dark))


def _dark(rule: str, prop: str) -> str | None:
    return _found(rf"(?<![\w-]){prop}:({_HEX}) !important", rule)


@every_mail
def test_every_text_colour_is_solid_as_outlook_ignores_any_other(mail: Callable[..., str]) -> None:
    colours = re.findall(r"(?<![\w-])color:\s*([^;\"}!]+)", mail())

    assert colours
    assert [c for c in colours if not re.fullmatch(_HEX, c.strip())] == []


@every_mail
def test_all_text_reads_at_the_aa_contrast_without_the_styles(mail: Callable[..., str]) -> None:
    texts = list(_texts(mail()))

    assert any(plate for *_, plate in texts) and any(not plate for *_, plate in texts)
    for classes, text, plate in texts:
        if "man" in classes:
            continue  # the name, a logo, which no contrast rule covers
        for under in [plate] if plate else _PAGE:
            assert _contrast(text, under) >= 4.5, (classes, text, under)


@every_mail
def test_all_text_reads_at_the_aa_contrast_in_the_reader_s_dark_mail(
    mail: Callable[..., str],
) -> None:
    rules = _dark_rules(mail())

    for name, rule in rules.items():
        text = _dark(rule, "color")
        plates = [_dark(rule, "background")] if _dark(rule, "background") else ["card", "bg"]
        for plate in plates if text else []:
            under = plate if plate.startswith("#") else _dark(rules[plate], "background")
            assert _contrast(text, under) >= 4.5, (name, under)


@every_mail
def test_text_on_the_page_turns_light_in_the_reader_s_dark_mail(mail: Callable[..., str]) -> None:
    html = mail()
    rules = _dark_rules(html)

    for classes, text, plate in _texts(html):
        if plate is None or any(_dark(rules.get(c, ""), "background") for c in classes):
            assert any(_dark(rules.get(c, ""), "color") for c in classes), (classes, text)


@every_mail
def test_no_picture_leaves_no_image_tag(mail: Callable[..., str]) -> None:
    assert '<img class="pic"' in mail()
    assert '<img class="pic"' not in mail(pictures=False)


def test_a_poster_that_fails_to_load_keeps_its_full_height_tile() -> None:
    """WebKit drops the height attributes' ratio from an image that failed, leaving a strip."""
    posters = re.findall(
        r'<img class="pic"[^>]*width="(\d+)" height="(\d+)" style="([^"]*)"', _newsletter()
    )
    assert posters
    for width, height, style in posters:
        assert f"aspect-ratio:{width}/{height}" in style


@every_mail
def test_each_button_names_its_own_font(mail: Callable[..., str]) -> None:
    buttons = re.findall(r'<td[^>]*>(?=<a[^>]* style="display:block)', mail())

    assert buttons
    assert [b for b in buttons if "font-family:" not in b] == []


def _name_picture(html: str) -> str | None:
    """The tag of the picture of the name in the mail's head, if it has one."""
    return _found(r'(<img [^>]*alt="mediaman"[^>]*>)', html)


@every_mail
def test_the_head_draws_the_apps_name_as_a_picture_from_the_site(mail: Callable[..., str]) -> None:
    html = mail()
    tag = _name_picture(html) or ""

    assert re.fullmatch(
        r"https://[\w.]+/static/mail/[\w-]+\.png", _found(r'src="([^"]+)"', tag) or ""
    )
    assert "media<span" not in html
    assert "data:" not in html and "<svg" not in html


@every_mail
def test_the_picture_of_the_name_is_there_at_twice_the_size_it_is_shown(
    mail: Callable[..., str],
) -> None:
    tag = _name_picture(mail()) or ""
    shown = [int(_found(rf'{side}="(\d+)"', tag) or 0) for side in ("width", "height")]
    src = _found(r'src="[^"]*/static/([^"]+)"', tag) or "missing.png"
    png = (_STATIC_DIR / src).read_bytes() if (_STATIC_DIR / src).is_file() else b""

    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert list(struct.unpack(">II", png[16:24])) == [2 * n for n in shown]


def _letters_lightness(png: bytes) -> float:
    """The mean lightness, 0 to 1, of the solid pixels of an 8-bit RGBA PNG."""
    width, height = struct.unpack(">II", png[16:24])
    data, at = b"", 8
    while at < len(png):
        size, kind = struct.unpack(">I4s", png[at : at + 8])
        data += png[at + 8 : at + 8 + size] if kind == b"IDAT" else b""
        at += 12 + size
    raw, stride, rows, prev = zlib.decompress(data), width * 4, [], bytearray(width * 4)
    for y in range(height):
        kind, line = (
            raw[y * (stride + 1)],
            bytearray(raw[y * (stride + 1) + 1 : (y + 1) * (stride + 1)]),
        )
        for x in range(stride):
            a, b, c = line[x - 4] if x >= 4 else 0, prev[x], prev[x - 4] if x >= 4 else 0
            p = a + b - c
            near = min((abs(p - a), a), (abs(p - b), b), (abs(p - c), c), key=lambda t: t[0])[1]
            line[x] = (line[x] + (0, a, b, (a + b) // 2, near)[kind]) & 255
        rows.append(line)
        prev = line
    solid = [px for row in rows for px in zip(*[iter(row)] * 4, strict=True) if px[3] > 250]
    return sum(sum(px[:3]) / 765 for px in solid) / len(solid)


@every_mail
def test_a_dark_mail_draws_the_name_in_light_letters(mail: Callable[..., str]) -> None:
    html = mail()
    source = _found(r"<picture>(<source [^>]*>)<img [^>]*alt=\"mediaman\"", html) or ""
    dark = _found(r'srcset="[^"]*/static/([^"]+)"', source) or "missing.png"
    light = _found(r'src="[^"]*/static/([^"]+)"', _name_picture(html) or "") or "missing.png"

    assert 'media="(prefers-color-scheme:dark)"' in source
    assert (_STATIC_DIR / dark).is_file()
    png = (_STATIC_DIR / dark).read_bytes()
    assert png[16:24] == (_STATIC_DIR / light).read_bytes()[16:24]
    assert _letters_lightness(png) > 0.6 > _letters_lightness((_STATIC_DIR / light).read_bytes())


@every_mail
def test_the_name_is_drawn_small_beside_the_date_and_in_the_app_s_proportions(
    mail: Callable[..., str],
) -> None:
    tag = _name_picture(mail()) or ""
    width, height = (int(_found(rf'{side}="(\d+)"', tag) or 0) for side in ("width", "height"))

    assert 0 < width <= 110
    assert width / height == pytest.approx(4210 / 970, rel=0.01)  # the app's wordmark box


def test_each_more_link_opens_the_list_it_counts_in_the_app() -> None:
    from urllib.parse import parse_qs, urlsplit

    from mediaman.web.routes.watch.all_titles import known_type

    html = _newsletter()
    links = {
        text.split(" in mediaman")[0].split()[-1]: href
        for href, text in re.findall(r'<a class="link" href="([^"]+)"[^>]*>(and [^<]+)</a>', html)
    }

    assert links["titles"] == "https://example/all/recent"
    assert links["pick"] == "https://example/all/recommended"
    evicted = urlsplit(links["title"])
    assert evicted.path == "/all/library"
    # A viewer, too, is shown the Evicted filter of All titles.
    assert known_type(parse_qs(evicted.query)["type"][0], admin=False) == "evicted"
