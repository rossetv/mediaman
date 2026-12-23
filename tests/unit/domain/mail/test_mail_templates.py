"""What every mail must hold, whichever it is, since mail programs keep little and change the rest:
words that read in a light mail, a dark one and one with no pictures, buttons that can be pressed,
nothing from outside read as markup, and no link that leads nowhere."""

from __future__ import annotations

import re
import struct
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader, StrictUndefined

import mediaman.domain
from mediaman.app import _STATIC_DIR
from mediaman.domain.mail.plaintext import html_to_text

SITE = "https://media.example"
_DOMAIN = Path(mediaman.domain.__file__).parent
_ENV = Environment(
    loader=FileSystemLoader(
        [
            _DOMAIN / "downloads/templates",
            _DOMAIN / "mail/templates",
            _DOMAIN / "mail/newsletter/templates",
        ]
    ),
    autoescape=True,
    undefined=StrictUndefined,
)
_HEX = r"#[0-9a-f]{6}"


def _title(name: str = "Paper Lanterns", site: str = SITE, **more: object) -> dict[str, object]:
    slug = name.split()[0].lower()
    return {
        "title": name,
        "kind": "movie",
        "season_label": "",
        "note": "",
        "waits": "",
        "facts": "Film · 2024 · 1 h 48 min",
        "score": "IMDb 7.4 · Rotten Tomatoes 91%",
        "description": "A lamp maker’s daughter sets out to light the valley.",
        "poster_url": f"{site}/{slug}.jpg" if site else "",
        "grey_url": f"{site}/{slug}.jpg?grey=1" if site else "",
        "band": "#35251d",
        "play_url": f"{site}/play/{slug}" if site else "",
        "title_url": f"{site}/title/{slug}" if site else "",
        "others_carry_on": False,
        **more,
    }


def _request(
    name: str,
    *titles: dict[str, object],
    site: str = SITE,
    more: int = 0,
    ready_mail: bool = True,
) -> str:
    return _ENV.get_template(name).render(
        subject="Ready: Paper Lanterns",
        preview="Play it any time.",
        site=site,
        titles=titles or [_title(site=site)],
        count=(len(titles) or 1) + more,
        more=more,
        ready_mail=ready_mail,
        home_url=f"{site}/" if site else "",
        settings_url=f"{site}/settings" if site else "",
        stop_url=f"{site}/stop" if site else "",
    )


def _arrival(name: str, mark: str = "Film") -> dict[str, object]:
    t = _title(name)
    return {
        "title": name,
        "mark": mark,
        "url": t["title_url"],
        "play_url": "",
        "poster_url": t["poster_url"],
    }


def _weekly(**more: object) -> str:
    lead = {
        "kind": "next",
        "title": "North Window",
        "line": "Season 3, episode 4: The Ferry",
        "note": "New on Friday",
        "play_url": f"{SITE}/play/north",
        "url": f"{SITE}/title/north",
        "poster_url": f"{SITE}/north.jpg",
        "band": "#212b31",
    }
    pick = {
        "title": "Quiet Engines",
        "facts": "Film · 2023",
        "reason": "A slow film about a ship.",
        "url": f"{SITE}/title/quiet",
        "poster_url": f"{SITE}/quiet.jpg",
        "action": "get",
        "action_url": f"{SITE}/get/quiet",
    }
    show = {**_arrival("Small Hours"), "caption": "S1 E6", "play_url": f"{SITE}/play/small"}
    show.pop("mark")
    return _ENV.get_template("newsletter.html").render(
        **{
            "subject": "North Window has a new episode",
            "preview": "Also: 1 you asked for is here.",
            "site": SITE,
            "dates": "Your week, 2 to 9 March",
            "lead": lead,
            "up_next": [show],
            "new_title": "New this week",
            "new": [_arrival("Last Boat Out", "You asked"), _arrival("Low Tide")],
            "new_more": 8,
            "waiting": 2,
            "waiting_since": "12 January",
            "picks": [pick, {**pick, "title": "Deep Signal", "action": "way", "action_url": ""}],
            "picks_more": 9,
            "picks_url": f"{SITE}/picks",
            "trending": [{"title": "Copper Hill", "url": f"{SITE}/title/copper"}],
            "home_url": f"{SITE}/",
            "settings_url": f"{SITE}/settings",
            "stop_url": f"{SITE}/stop",
            **more,
        }
    )


def _admin(name: str, site: str = SITE, **more: object) -> str:
    indexer = {
        "name": "Example Index",
        "date": "14 March 2027",
        "when": "in 7 days",
        "days": "7 days",
    }
    return _ENV.get_template(name).render(
        **{
            "subject": "Subject",
            "preview": "Preview.",
            "site": site,
            "url": f"{site}/do" if site else "",
            "level": "warn",
            "spent": "$4.02",
            "cap": "$5.00",
            "until": "1 April",
            "percent": 80,
            "indexers": [indexer, {**indexer, "name": "Second Source", "when": "in 30 days"}],
            "email": "new.address@example.com",
            **more,
        }
    )


_NAMES = [f"Title {n}" for n in range(5)]
MAILS = {
    "ready": lambda site=SITE: _request("download_ready.html", site=site),
    "ready-many": lambda site=SITE: _request(
        "download_ready.html", *(_title(n, site) for n in _NAMES), site=site, more=2
    ),
    "looking": lambda site=SITE: _request("still_looking.html", site=site),
    "looking-many": lambda site=SITE: _request(
        "still_looking.html", *(_title(n, site) for n in _NAMES), site=site
    ),
    "lost": lambda site=SITE: _request("not_found.html", site=site),
    "lost-many": lambda site=SITE: _request(
        "not_found.html", *(_title(n, site) for n in _NAMES), site=site
    ),
    "ai-near": lambda site=SITE: _admin("ai_budget.html", site),
    "ai-full": lambda site=SITE: _admin("ai_budget.html", site, level="cap", percent=100),
    "indexers": lambda site=SITE: _admin("indexer_expiry.html", site),
    "changed": lambda site=SITE: _admin("email_changed.html", site),
    # These two are made only with a web address: one holds a link, the other is made of them.
    "confirm": lambda: _admin("email_confirm.html"),
    "weekly": _weekly,
}
every_mail = pytest.mark.parametrize("name", MAILS)
no_address = pytest.mark.parametrize("name", [n for n in MAILS if n not in ("confirm", "weekly")])


def _found(pattern: str, text: str) -> str | None:
    match = re.search(pattern, text)
    return match.group(1) if match else None


def _luminance(colour: str) -> float:
    def channel(i: int) -> float:
        c = int(colour[i : i + 2], 16) / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(1) + 0.7152 * channel(3) + 0.0722 * channel(5)


def _contrast(one: str, other: str) -> float:
    light, dark = sorted([_luminance(one), _luminance(other)], reverse=True)
    return (light + 0.05) / (dark + 0.05)


_VOID = {"img", "br", "meta"}


def _drawn(html: str, dark: bool) -> Iterator[tuple[str, str, str]]:
    """Each piece of visible text with its colour and what it stands on, as a program draws them
    that keeps the inline styles and, for *dark*, the rules for a dark mail."""
    head, body = html.split("<body", 1)
    media = _found(r"prefers-color-scheme:dark\)\{(.*?)\}\}</style>", head) or ""
    rules: dict[tuple[str, str], str] = {}
    for cls, prop, colour in re.findall(rf"\.(\w+)\{{([\w-]+):({_HEX})!important", media + "}"):
        rules[(cls, prop)] = colour
    assert rules
    stack: list[tuple[str, str, str, bool]] = [("body", "#000000", "#ffffff", False)]
    body = re.sub(r"<!--.*?-->", "", "<body" + body.split("</body>")[0], flags=re.S)
    for tag, text in re.findall(r"(<[^>]+>)([^<]*)", body):
        name = _found(r"^</?(\w+)", tag) or ""
        if tag.startswith("</"):
            while stack[-1][0] != name:
                stack.pop()
            stack.pop()
        elif name not in _VOID:
            _, colour, under, hidden = stack[-1]
            style = _found(r'style="([^"]*)"', tag) or ""
            colour = _found(rf"(?:^|;)color:({_HEX})", style) or colour
            under = _found(rf"background-color:({_HEX})", style) or under
            for cls in (_found(r'class="([^"]*)"', tag) or "").split() if dark else ():
                colour = rules.get((cls, "color"), colour)
                under = rules.get((cls, "background-color"), under)
            stack.append((name, colour, under, hidden or "display:none" in style))
        if text.replace("&nbsp;", "").strip() and stack and not stack[-1][3]:
            yield text.strip(), stack[-1][1], stack[-1][2]


@every_mail
def test_every_colour_is_solid_hex_as_outlook_draws_no_other(name: str) -> None:
    html = MAILS[name]()
    colours = re.findall(r"(?:background-color|(?<![\w-])color|border-color):([^;\"}!]+)", html)
    colours += re.findall(r'bgcolor="([^"]*)"', html)

    assert colours
    assert [c for c in colours if not re.fullmatch(_HEX, c)] == []


@every_mail
@pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
def test_all_words_read_on_what_they_stand_on(name: str, dark: bool) -> None:
    drawn = list(_drawn(MAILS[name](), dark))

    assert len(drawn) >= 3
    assert [(t, c, u) for t, c, u in drawn if _contrast(c, u) < 4.5] == []


@every_mail
def test_nothing_from_outside_is_read_as_markup(name: str) -> None:
    hostile = """<b class="x">'"&"""
    kinds = {
        "weekly": lambda: _weekly(
            trending=[{"title": hostile, "url": SITE}], new=[_arrival("Low Tide", hostile)]
        ),
        "indexers": lambda: _admin(
            "indexer_expiry.html",
            indexers=[{"name": hostile, "date": hostile, "when": hostile, "days": hostile}],
        ),
        "ai-near": lambda: _admin("ai_budget.html", spent=hostile, subject=hostile),
        "ai-full": lambda: _admin("ai_budget.html", until=hostile, level="cap"),
        "confirm": lambda: _admin("email_confirm.html", email=hostile),
        "changed": lambda: _admin("email_changed.html", email=hostile),
    }
    file = {"ready": "download_ready", "looking": "still_looking", "lost": "not_found"}
    given = _title(
        hostile, poster_url="", season_label=hostile, facts=hostile, description=hostile, note=""
    )
    many = [given, given] if name.endswith("many") else [given]
    render = kinds.get(name) or (lambda: _request(f"{file[name.split('-')[0]]}.html", *many))

    html = render()

    assert "<b" not in html.replace("<body", "")
    assert 'class="x"' not in html and "&lt;b class=" in html
    assert hostile in html_to_text(html)  # and the plain text says it as it is


@no_address
def test_with_no_web_address_there_is_no_link_and_no_picture(name: str) -> None:
    html = MAILS[name]("")

    assert "<a " not in html and "<img" not in html
    assert "mediaman" in html_to_text(html).splitlines()[-1]


@every_mail
def test_a_picture_that_does_not_load_keeps_its_place_and_says_what_it_was(name: str) -> None:
    for tag in re.findall(r"<img [^>]*>", MAILS[name]()):
        assert _found(r'alt="([^"]+)"', tag), tag
        if 'alt="mediaman"' not in tag:
            assert "background-color:#3a3a3e" in tag
            assert re.search(r"height:\d+px|aspect-ratio:2/3", tag), tag


@every_mail
def test_every_button_is_a_thumb_tall_and_all_of_it_is_the_link(name: str) -> None:
    """Outlook for Windows drops a link's padding but draws its border."""
    for tag in re.findall(r'<a [^>]*class="(?:bt|sf sb)"[^>]*>', MAILS[name]()):
        border = int(_found(r"border-width:(\d+)px", tag) or 0)
        line = int(_found(r"line-height:(\d+)px", tag) or 0)
        assert "display:block" in tag and "padding" not in tag
        assert 2 * border + line >= (38 if "sb" in tag else 44), tag


def test_the_name_s_picture_is_there_at_twice_the_size_it_is_shown() -> None:
    tag = _found(r'(<img [^>]*alt="mediaman"[^>]*>)', MAILS["ready"]()) or ""
    png = (_STATIC_DIR / "mail/mark.png").read_bytes()

    assert f'src="{SITE}/static/mail/mark.png"' in tag
    shown = [int(_found(rf'{side}="(\d+)"', tag) or 0) for side in ("width", "height")]
    assert list(struct.unpack(">II", png[16:24])) == [2 * n for n in shown]


def _lines(html: str) -> list[str]:
    return [line for line in html_to_text(html).splitlines() if line]


def test_the_ready_mail_s_text_reads_in_order_and_names_what_each_link_does() -> None:
    assert _lines(MAILS["ready"]()) == [
        "Paper Lanterns is ready",
        "Film · 2024 · 1 h 48 min",
        "IMDb 7.4 · Rotten Tomatoes 91%",
        f"Play Paper Lanterns ({SITE}/play/paper)",
        "A lamp maker’s daughter sets out to light the valley.",
        "You get this because you asked for it.",
        f"Notification settings ({SITE}/settings)",
        f"Stop these mails ({SITE}/stop)",
    ]


def test_the_weekly_s_text_reads_in_order() -> None:
    said = _lines(_weekly())

    order = [
        "Your week, 2 to 9 March",
        "North Window",
        f"Play North Window ({SITE}/play/north)",
        f"Small Hours ({SITE}/play/small)",
        "New this week",
        "You asked",
        f"See 8 more ({SITE}/)",
        "2 more you asked for are waiting, the first since 12 January.",
        "Picked for you",
        f"Get Quiet Engines ({SITE}/get/quiet)",
        "On its way",
        f"See 9 more ({SITE}/picks)",
        "Trending, not in the library",
        f"Copper Hill ({SITE}/title/copper)",
        f"Stop the weekly mail ({SITE}/stop)",
    ]
    assert [line for line in said if line in order] == order


@pytest.mark.parametrize(
    ("template", "news"),
    [
        ("download_ready.html", "Ready to watch"),
        ("still_looking.html", "Still looking"),
        ("not_found.html", "Couldn’t find this one"),
    ],
)
def test_a_long_name_steps_down_under_the_news(template: str, news: str) -> None:
    name = "The Long Chronicle of the Lighthouse Keepers of Nowhere"

    assert _lines(_request(template, _title(name)))[:2] == [news, name]


def test_a_part_of_a_season_leads_with_how_much_of_it_is_here() -> None:
    part = _title("Salt Road", note="6 of 8 episodes are ready", facts="Season 2")

    assert _lines(_request("download_ready.html", part))[:3] == [
        "6 of 8 episodes are ready",
        "Salt Road",
        "Season 2",
    ]


def test_what_waits_beside_the_ready_part_is_in_the_small_line() -> None:
    wait = "1 episode is still missing and waits for a check"
    part = _title("Salt Road", note="6 of 8 episodes are ready", waits=wait, facts="Season 2")

    assert _lines(_request("download_ready.html", part))[:3] == [
        "6 of 8 episodes are ready",
        "Salt Road",
        f"Season 2 · {wait}",
    ]
    wall = _request("download_ready.html", {**part, "season_label": "Season 2"}, _title("B"))
    assert f"Season 2 · 6 of 8 episodes are ready · {wait}" in _lines(wall)


@pytest.mark.parametrize("titles", [("A",), ("A", "B")])
def test_a_mail_when_it_is_here_is_promised_only_to_who_gets_one(titles: tuple[str, ...]) -> None:
    told, untold = (
        html_to_text(_request("still_looking.html", *(_title(t) for t in titles), ready_mail=gets))
        for gets in (True, False)
    )

    assert "you get a mail when" in told
    assert "mail when" not in untold and "mediaman keeps looking by itself." in untold


def test_what_cannot_start_straight_away_is_opened_not_played() -> None:
    html = _request("download_ready.html", _title(play_url=""))

    assert f"Open Paper Lanterns ({SITE}/title/paper)" in _lines(html)
    assert ">Open</a>" in html and ">Play</a>" not in html


@pytest.mark.parametrize("template", ["still_looking.html", "not_found.html"])
def test_a_title_that_is_not_here_has_its_grey_poster(template: str) -> None:
    assert f'src="{SITE}/paper.jpg?grey=1"' in _request(template)
    assert f'src="{SITE}/paper.jpg"' in _request(template, _title(grey_url=""))
    assert _request(template, _title("A"), _title("B")).count("grey=1") == 2
    assert "grey=1" not in _request("download_ready.html")
    assert "grey=1" not in _request("download_ready.html", _title("A"), _title("B"))


def test_a_poster_stands_on_its_own_colour_only_when_it_is_here() -> None:
    assert "#35251d" in _request("download_ready.html")
    assert "#35251d" not in _request("still_looking.html")


def test_couldn_t_find_leads_back_to_asking_and_says_what_carries_on() -> None:
    said = _lines(_request("not_found.html", _title(others_carry_on=True)))

    assert f"Ask again for Paper Lanterns ({SITE}/title/paper)" in said
    assert any("The other seasons carry on." in line for line in said)
    assert "carry on" not in html_to_text(_request("not_found.html"))


def test_many_at_once_are_a_wall_of_three_to_a_row_with_the_last_one_in_the_middle() -> None:
    html = _request("download_ready.html", *(_title(f"T{n}") for n in range(7)), more=3)
    rows = [
        re.findall(r'<td width="33%"[^>]*>(?:</td>|.*?>(T\d)</a>)', row)
        for row in re.findall(
            r"<tr>(<td width=\"33%\".*?)</tr>(?=<tr><td width=\"33%\"|</table>)", html
        )
    ]

    assert rows == [["T0", "T1", "T2"], ["T3", "T4", "T5"], ["", "T6", ""]]
    assert _lines(html)[0] == "10 titles are ready" and "and 3 more" in _lines(html)


def _wall(html: str) -> tuple[str, list[str]]:
    """The tag of the table of posters, and the widths of its first row's cells."""
    table, row = re.findall(r'(<table [^>]*>)<tr>(<td width="\d+%".*?)</tr>', html, re.S)[0]
    return table, re.findall(r'<td width="(\d+)%"', row)


@pytest.mark.parametrize(
    "html",
    [
        lambda: _request("download_ready.html", _title("A"), _title("B")),
        lambda: _weekly(up_next=[], new=[_arrival("A"), _arrival("B")]),
        lambda: _weekly(
            new=[],
            new_more=0,
            waiting=0,
            up_next=[{**_arrival(n), "caption": "S1 E6"} for n in "AB"],
        ),
    ],
    ids=["ready", "weekly", "up next"],
)
def test_two_posters_stand_in_the_middle_as_wide_as_in_a_row_of_three(
    html: Callable[[], str],
) -> None:
    table, cells = _wall(html())

    # Outlook goes by the attributes alone, a program that drops the head by the inline style.
    assert 'width="67%"' in table and 'align="center"' in table
    assert "width:67%" in table and "margin:0 auto" in table
    assert cells == ["50", "50"]


def test_one_poster_alone_under_its_heading_stands_in_the_middle() -> None:
    table, cells = _wall(_weekly(up_next=[], new=[_arrival("A")]))

    assert 'width="34%"' in table and 'align="center"' in table
    assert cells == ["100"]


def test_the_most_titles_one_mail_draws_stay_under_the_size_gmail_cuts_at() -> None:
    long = "x" * 260
    titles = [
        _title("Name " * 40, poster_url=f"{SITE}/{long}", play_url=f"{SITE}/play/{long}")
        for _ in range(24)
    ]

    html = _request("download_ready.html", *titles)

    assert len(html.encode()) + html.count("<a ") * 300 < 102_000


@pytest.mark.parametrize(
    ("action", "said"), [("get", "Get"), ("play", "Play"), ("open", "Open"), ("way", None)]
)
def test_a_pick_offers_what_can_be_done_with_it(action: str, said: str | None) -> None:
    pick = {
        "title": "Quiet Engines",
        "facts": "",
        "reason": "",
        "url": f"{SITE}/title/quiet",
        "poster_url": "",
        "action": action,
        "action_url": f"{SITE}/act" if said else "",
    }
    lines = _lines(_weekly(picks=[pick]))

    assert (f"{said} Quiet Engines ({SITE}/act)" in lines) is bool(said)
    assert ("On its way" in lines) is (said is None)


def test_a_week_with_nothing_but_what_waits_says_that_alone() -> None:
    said = _lines(
        _weekly(lead=None, up_next=[], new=[], new_more=0, picks=[], picks_more=0, trending=[])
    )

    assert said[:3] == [
        "Your week, 2 to 9 March",
        "Waiting for you",
        "2 titles you asked for are waiting, the first since 12 January.",
    ]
    assert said[3].startswith("Open mediaman")


def test_someone_new_is_asked_what_they_like_where_the_cover_would_be() -> None:
    lead = {"kind": "checkin", "url": f"{SITE}/check-in"}

    said = _lines(_weekly(lead=lead, up_next=[]))

    assert said[1] == "What do you like to watch?" and f"Start ({SITE}/check-in)" in said


def test_a_quiet_week_names_the_one_other_new_title_under_its_cover() -> None:
    lead = {
        "kind": "new",
        "title": "Low Tide",
        "facts": "Film · 2021",
        "play_url": "",
        "url": f"{SITE}/title/low",
        "poster_url": "",
        "band": "#1d1d1f",
        "also": {"title": "Nine Hives", "url": f"{SITE}/title/nine"},
    }

    said = _lines(_weekly(lead=lead, up_next=[], new=[], new_more=0, waiting=0))

    assert said[1:5] == [
        "Low Tide",
        "Film · 2021",
        f"Open Low Tide ({SITE}/title/low)",
        f"Also new: Nine Hives ({SITE}/title/nine)",
    ]
    assert "New this week" not in said


def test_an_address_that_is_no_account_s_gets_no_settings_and_no_stop_link() -> None:
    said = _weekly(settings_url="", stop_url="")

    assert "Notification settings" not in said and "Stop the weekly mail" not in said
    assert 'href=""' not in said


def test_the_spending_bar_is_as_long_as_what_is_spent() -> None:
    near, full = MAILS["ai-near"](), MAILS["ai-full"]()

    assert '<td width="80%" height="6" bgcolor="#ffd60a"' in near
    assert "#ff453a" in full and "#ffd60a" not in full


def test_an_indexer_that_ends_today_is_not_said_to_run_until_then() -> None:
    today = {"name": "Example Index", "date": "14 March 2027", "when": "today", "days": "Today"}

    said = _lines(_admin("indexer_expiry.html", indexers=[today]))

    assert said[:3] == ["Today", "14 March 2027", "Example Index is ending"]
