"""What every mail must hold, whichever it is: text that reads at the AA contrast in a light and a
dark mail, colours Outlook can draw, no broken picture box, and buttons that name their own font."""

from __future__ import annotations

import re
import struct
import zlib
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import date

import pytest
from jinja2 import Environment, FileSystemLoader

from mediaman.app_factory import _STATIC_DIR
from mediaman.services.mail.newsletter._types import (
    Arrived,
    Links,
    Pick,
    Trending,
    UpNext,
    Week,
)
from mediaman.services.mail.newsletter.render import _TEMPLATE_DIR, render_week
from tests.unit.services.mail.test_download_ready_email import _render as _ready

_HEX = r"#[0-9a-f]{6}"
_ENV = Environment(loader=FileSystemLoader(str(_TEMPLATE_DIR)), autoescape=True)


def _luminance(hex_colour: str) -> float:
    def channel(i: int) -> float:
        c = int(hex_colour[i : i + 2], 16) / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(1) + 0.7152 * channel(3) + 0.0722 * channel(5)


def _contrast(one: str, other: str) -> float:
    light, dark = sorted([_luminance(one), _luminance(other)], reverse=True)
    return (light + 0.05) / (dark + 0.05)


def _week(pictures: bool = True, **more: object) -> Week:
    """A full week: a new episode and another show, picks past those drawn in full, what was
    asked for, the library and trending."""
    poster = "https://example/p.jpg" if pictures else ""
    show = UpNext(
        title="Harbour Lights",
        url="https://example/show/harbour-lights",
        play_url="https://example/watch/play/1",
        poster_url=poster,
        season=2,
        number=4,
        episode_title="The Lamp",
        new_on=date(2026, 12, 20),
        seen_season=2,
        seen_number=3,
        seen_on=date(2026, 12, 15),
    )
    picks = tuple(
        Pick(
            title=f"Pick {n}",
            year=2024,
            media_type="movie",
            url=f"https://example/movie/pick-{n}",
            poster_url=poster,
            reason="A reason.",
            download_url=f"https://example/download/{n}",
            download_state="queued" if n == 1 else None,
        )
        for n in range(8)
    )
    arrived = Arrived(
        title="Fresh",
        year=2025,
        media_type="movie",
        url="https://example/movie/fresh",
        play_url="https://example/watch/play/2",
        poster_url=poster,
        arrived_on=date(2026, 12, 16),
        trending=True,
    )
    return Week(
        **{
            "sent_on": date(2026, 12, 21),
            "since": date(2026, 12, 14),
            "invite": False,
            "up_next": (show, replace(show, title="Other Shore", new_on=None)),
            "picks": picks,
            "asked": (arrived,),
            "asked_earlier": 3,
            "asked_since": date(2026, 11, 25),
            "library": (replace(arrived, title="Also Fresh"),),
            "trending": (
                Trending("Loud", 2026, "tv", "https://example/show/loud", poster_url=poster),
            ),
            "links": Links(
                home="https://example/",
                picks="https://example/all/recommended",
                asked="https://example/all/asked",
                taste="https://example/profile/taste",
                settings="https://example/login?next=settings",
                unsubscribe="https://example/unsubscribe?token=t",
            ),
            **more,
        }
    )


def _newsletter(pictures: bool = True) -> str:
    return render_week(
        _ENV.get_template("newsletter.html"), _week(pictures), site="https://example"
    )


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
# The ready mail is light, with rules for a reader's dark mail; the weekly one is dark everywhere.
light_mail = pytest.mark.parametrize("mail", [_ready_mail], ids=["ready"])
# Where text sits on no plate of its own: the card, and the page around it.
_PAGES = {_newsletter: ("#000000", "#1d1d1f"), _ready_mail: ("#ffffff", "#f2f2f4")}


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
        for under in [plate] if plate else _PAGES[mail]:
            assert _contrast(text, under) >= 4.5, (classes, text, under)


@light_mail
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


@light_mail
def test_text_on_the_page_turns_light_in_the_reader_s_dark_mail(mail: Callable[..., str]) -> None:
    html = mail()
    rules = _dark_rules(html)

    for classes, text, plate in _texts(html):
        if plate is None or any(_dark(rules.get(c, ""), "background") for c in classes):
            assert any(_dark(rules.get(c, ""), "color") for c in classes), (classes, text)


@every_mail
def test_no_picture_leaves_no_image_tag(mail: Callable[..., str]) -> None:
    assert '<img class="pic' in mail()
    assert '<img class="pic' not in mail(pictures=False)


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
    buttons = re.findall(r'<td[^>]*>(?=<a[^>]* style="display:block;padding)', mail())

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


@light_mail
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


def test_the_weekly_mail_is_dark_in_every_inbox() -> None:
    """Its colours are all inline: none waits on the reader's scheme, which Gmail never says."""
    html = _newsletter()
    body = html.split("<body", 1)[1]

    assert "prefers-color-scheme" not in html
    assert re.match(r'[^>]*style="[^"]*background:#000000', body)
    assert 'bgcolor="#000000"' in body


def test_the_weekly_mail_draws_the_name_in_light_letters() -> None:
    src = _found(r'src="[^"]*/static/([^"]+)"', _name_picture(_newsletter()) or "") or "missing.png"

    assert _letters_lightness((_STATIC_DIR / src).read_bytes()) > 0.6


def test_each_more_line_opens_the_list_it_counts_in_the_app() -> None:
    html = _newsletter()

    assert re.search(r'href="https://example/all/recommended"[^>]*>See all your picks<', html)
    assert re.search(r'href="https://example/all/asked"[^>]*>See them all<', html)


def _render(week: Week) -> str:
    return render_week(_ENV.get_template("newsletter.html"), week, site="https://example")


def test_six_picks_are_drawn_in_full_and_the_rest_named_in_one_line() -> None:
    html = _newsletter()

    assert html.count('href="https://example/download/') == 5  # Pick 1 is queued: no button
    assert ">Pick 5</a>" in html and "Queued" in html
    assert re.search(r"Two more for you:\s+<a[^>]*>Pick 6</a> and <a[^>]*>Pick 7</a>\.", html)
    assert 'href="https://example/download/6"' not in html


def test_one_pick_on_the_overflow_line_is_singular() -> None:
    week = _week()
    huge = "https://example/" + "p" * 200_000 + ".jpg"
    html = _render(
        replace(
            week,
            picks=week.picks[:1],
            asked=(replace(week.asked[0], poster_url=huge),),
        )
    )

    assert re.search(r"One pick for you:\s+<a[^>]*>Pick 0</a>\.", html)
    assert "One picks for you" not in html


def test_a_new_episode_leads_with_when_it_came_and_when_it_was_last_watched() -> None:
    html = _newsletter()

    assert "New episode · arrived yesterday" in html
    assert "You watched episode 3 on Tuesday." in html
    assert "Play episode 4" in html


def _hero(html: str) -> str:
    return html.split("Also waiting for you")[0]


def test_the_hero_says_when_the_episode_arrived_once() -> None:
    hero = _hero(_newsletter())

    assert hero.count("arrived yesterday") == 1
    assert not re.search(r"New (on|today|yesterday)", hero)
    assert "You watched episode 3 on Tuesday." in hero


def test_a_hero_with_nothing_left_to_say_after_the_arrival_draws_no_empty_line() -> None:
    week = _week()
    first = replace(week.up_next[0], seen_number=None, seen_on=None, seen_season=None)
    hero = _hero(_render(replace(week, up_next=(first,))))

    assert not re.search(r"<div[^>]*>\s*</div>", hero)
    assert "You watched" not in hero and "New yesterday" not in hero


def test_a_row_below_the_hero_still_says_when_its_episode_came() -> None:
    week = _week()
    other = replace(week.up_next[1], new_on=date(2026, 12, 20))
    html = _render(replace(week, up_next=(week.up_next[0], other)))

    assert (
        "New yesterday. You watched episode 3 on Tuesday." in html.split("Also waiting for you")[1]
    )


def test_someone_mediaman_does_not_know_is_asked_to_the_check_in_in_the_hero_s_place() -> None:
    html = _render(_week(invite=True, up_next=(), picks=()))

    assert re.search(r'href="https://example/profile/taste"[^>]*>Start the check-in<', html)
    assert "Up next" not in html and "Recommended for you" not in html


def _pills(html: str) -> list[tuple[str, str]]:
    """Each button's cell colour and its link's text colour."""
    return re.findall(
        r'<td bgcolor="(#[0-9a-f]{6})"[^>]*border-radius:980px[^>]*><a [^>]*?color:(#[0-9a-f]{6})',
        html,
    )


@pytest.mark.parametrize("invite", [False, True])
def test_no_button_is_a_white_pill_with_black_text_that_a_dark_mail_app_would_blank(
    invite: bool,
) -> None:
    html = _render(_week(invite=invite, up_next=() if invite else _week().up_next))

    pills = _pills(html)
    assert pills
    assert ("#ffffff", "#000000") not in pills
    assert ("#0071e3", "#ffffff") in pills


def test_a_week_too_big_for_gmail_is_cut_to_fit_and_keeps_its_unsubscribe_link() -> None:
    long = "word " * 200
    poster = "https://example/" + "p" * 4000 + ".jpg"
    week = _week()
    week = replace(
        week,
        picks=tuple(replace(week.picks[0], title=f"{n} {long}", reason=long) for n in range(60)),
        library=tuple(replace(week.library[0], poster_url=poster) for _ in range(40)),
        trending=tuple(replace(week.trending[0], poster_url=poster) for _ in range(40)),
    )

    html = _render(week)

    assert len(html.encode()) + html.count("<a ") * 300 <= 102_000
    assert 'href="https://example/unsubscribe?token=t"' in html
    assert "Trending this week" not in html  # the least personal goes first
    assert "Recommended for you" in html and "word word" in html


def test_the_weekly_mail_lists_nothing_evicted_and_no_storage() -> None:
    text = re.sub(r"<[^>]+>", " ", _newsletter()).lower()

    assert "evicted" not in text and "storage" not in text


def test_an_address_with_no_account_gets_no_settings_link_and_no_empty_link() -> None:
    week = _week()
    html = _render(replace(week, links=replace(week.links, settings="", taste="")))

    assert 'href=""' not in html
    assert "Notification settings" not in html
    assert 'href="https://example/unsubscribe?token=t"' in html


def test_sixty_titles_asked_for_are_cut_to_fit_and_counted_in_one_line() -> None:
    from mediaman.crypto import sign_poster_url

    week = _week()
    asked = tuple(
        replace(
            week.asked[0],
            title=f"Asked {n}",
            url=f"https://mediaman.example.com/movie/asked-{n}-{100000 + n}",
            play_url=f"https://mediaman.example.com/watch/play/{100000 + n}",
            poster_url="https://mediaman.example.com" + sign_poster_url(str(100000 + n), "k" * 64),
        )
        for n in range(60)
    )

    html = _render(replace(week, asked=asked))

    assert len(html.encode()) + html.count("<a ") * 300 <= 102_000
    assert 'href="https://example/unsubscribe?token=t"' in html
    drawn = len(re.findall(r'aria-label="Play Asked \d+"', html))
    (more,) = re.findall(r"(\d+) more you asked for arrived this week", html)
    assert 0 < drawn < 60 and drawn + int(more) == 60


def test_a_mail_that_covers_two_weeks_does_not_call_them_this_week() -> None:
    html = _render(_week(since=date(2026, 12, 7)))

    assert "this week" not in re.sub(r"Trending this week|New this week", "", html)
    assert "One arrived since 7\xa0December." in html
    assert "Arrived since 7\xa0December, for everyone at\xa0home." in html


def test_each_poster_caption_keeps_to_one_line_and_each_title_to_two() -> None:
    html = _newsletter()
    captions = re.findall(r'<div style="(width:100%;[^"]*)">(?:Arrived |Trending ·|Movie|TV)', html)

    assert captions
    for style in captions:
        for rule in ("white-space:nowrap", "overflow:hidden", "text-overflow:ellipsis", "width:"):
            assert rule in style
        assert "124px" not in style
    assert "table-layout:fixed" in html
    titles = re.findall(
        r'<div style="([^"]*)"><a href="[^"]*" target="_blank" style="[^"]*">', html
    )
    strip_titles = [s for s in titles if "font-size:14px;line-height:19px" in s and "height:" in s]
    assert strip_titles
    assert all("height:38px" in s and "overflow:hidden" in s for s in strip_titles)
    assert all(
        "-webkit-line-clamp:2" in s and "-webkit-box-orient:vertical" in s for s in strip_titles
    )


def test_a_section_s_line_never_leaves_its_last_word_alone() -> None:
    html = _newsletter()

    assert "the best first" in html
    assert "yet. " not in html
    assert "watched it\xa0yet.</div>" in html
    assert "from TMDB." in html


def test_a_trending_library_poster_leads_its_caption_with_the_mark() -> None:
    html = _newsletter()

    assert re.search(r">Trending · (?:today|yesterday|[A-Z][a-z]{2}|\d+ [A-Z][a-z]{2})</div>", html)
    assert "· trending</div>" not in html and "Trending · arrived" not in html


@pytest.mark.parametrize(
    ("arrived_on", "arrived", "trending"),
    [
        (date(2026, 12, 21), "Arrived today", "Trending · today"),
        (date(2026, 12, 20), "Arrived yesterday", "Trending · Sun"),
        (date(2026, 12, 16), "Arrived Wed", "Trending · Wed"),
        (date(2026, 9, 28), "Arrived 28 Sep", "Trending · 28 Sep"),
        (date(2026, 11, 27), "Arrived 27 Nov", "Trending · 27 Nov"),
        (date(2026, 12, 22), "Arrived today", "Trending · today"),
        (date(2027, 9, 19), "Arrived today", "Trending · today"),
    ],
)
def test_a_poster_caption_is_short_enough_to_stay_on_one_line_in_its_tile(
    arrived_on: date, arrived: str, trending: str
) -> None:
    week = _week()
    title = replace(week.library[0], arrived_on=arrived_on)
    html = _render(
        replace(
            week,
            asked=(replace(title, trending=False),),
            library=(replace(title, trending=True),),
        )
    )

    captions = re.findall(r"(?:Arrived|Trending) ?[^<]*?(?=</div>)", html.replace("\xa0", " "))
    assert arrived in captions
    assert trending in captions


@pytest.mark.parametrize(
    ("new_on", "line"),
    [
        (date(2026, 12, 21), "New episode · arrived today"),
        (date(2026, 12, 20), "New episode · arrived yesterday"),
        (date(2026, 12, 16), "New episode · arrived Wed"),
        (date(2026, 9, 28), "New episode · arrived 28\xa0Sep"),
        (date(2027, 9, 19), "New episode · arrived today"),
    ],
)
def test_the_hero_line_names_the_arrival_as_briefly_as_the_posters_do(
    new_on: date, line: str
) -> None:
    week = _week()
    html = _render(replace(week, up_next=(replace(week.up_next[0], new_on=new_on),)))

    assert f">{line}</div>" in html
