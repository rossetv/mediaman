"""What the mails about a request hold: the titles each is about, their words, pictures and
links, and its subject.

One mail holds every title of its kind a person hears of in one check. The templates draw what
is made here and decide nothing; every text goes through Jinja's autoescape, so a hostile value
from TMDB cannot put HTML in a mail.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from urllib.parse import quote

from mediaman.domain.downloads._notification_claims import ClaimedNotificationRow
from mediaman.domain.library.pictures import PLAIN_BAND, tmdb_band
from mediaman.domain.mail.choices import user_choices
from mediaman.domain.mail.links import settings_url, site_of, stop_url
from mediaman.domain.mail.sending import one_line
from mediaman.platform.crypto import mail_tmdb_image_url
from mediaman.shared.format import length_text
from mediaman.shared.title_path import title_path

if TYPE_CHECKING:
    from jinja2 import Template

logger = logging.getLogger(__name__)

MailKind = Literal["ready", "looking"]

#: The most titles one mail draws; the rest are counted. Gmail cuts a mail at 102 KB.
TITLES_MOST = 24
#: A longer name is not said twice, nor are the smaller facts beside it.
LONG_TITLE = 34
_DESCRIPTION_MOST = 320
_SUBJECT_TITLE_MOST = 200
# The size a mail's poster is fetched at: the band's colour is worked out from the same copy.
_POSTER_SIZE = "w500"


@dataclass(frozen=True, slots=True)
class SuggestionsMeta:
    """Metadata from the suggestions table for one TMDB entry, so callers do not depend on
    its column order. Numbers are text already."""

    tmdb_id: int
    year: str
    runtime: str
    description: str
    rating: str
    imdb_rating: str
    rt_rating: str
    poster_url: str


@dataclass(frozen=True, slots=True)
class News:
    """What one request row has to say: the row, and of a show which seasons."""

    row: ClaimedNotificationRow
    #: The seasons it is about; none for a film or a whole show.
    seasons: tuple[int, ...] = ()
    #: Of a show only some of which is there: how many of its episodes, of how many.
    part: tuple[int, int] | None = None
    #: How many episodes of the season are there; 0 when that is not said.
    episodes: int = 0
    #: Whether it is out and was searched for, so that "not found" can be said of it.
    searched: bool = True


@dataclass(frozen=True, slots=True)
class MailTitle:
    """One title as a mail draws it. An address is "" where there is none."""

    title: str
    kind: str  # "movie" or "tv"
    season_label: str
    note: str  # of a part that is ready: how much of it; "" where that is all of it
    facts: str
    score: str
    description: str
    poster_url: str
    grey_url: str
    band: str
    play_url: str
    title_url: str


# Module-cached Jinja templates: a tick with many mails walks the folder and compiles once.
# The lock keeps two ticks of the scheduler's thread pool from building the environment at once.
_NOTIFICATION_TEMPLATES: dict[str, Template] = {}
_NOTIFICATION_LOCK = threading.Lock()


def get_notification_template(name: str = "download_ready.html") -> Template:
    """The cached template *name* of the downloads mails, built on the first call."""
    with _NOTIFICATION_LOCK:
        if name not in _NOTIFICATION_TEMPLATES:
            from jinja2 import Environment, FileSystemLoader

            downloads = Path(__file__).parent
            # The second folder holds what the mails share.
            folders = [
                downloads / "templates",
                downloads.parent / "mail" / "newsletter" / "templates",
            ]
            env = Environment(loader=FileSystemLoader(folders), autoescape=True)
            _NOTIFICATION_TEMPLATES[name] = env.get_template(name)
        return _NOTIFICATION_TEMPLATES[name]


#: A mail waits this long for TMDB at most; a slow answer leaves its blocks out.
_TMDB_TIMEOUT_S = 3.0

_TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p"


def _tmdb_image(proxied: object) -> str:
    """The image.tmdb.org address of a Watch image-proxy address ("/api/watch/img/tmdb/w500/x.jpg"),
    which a mail cannot load; "" for none."""
    if not isinstance(proxied, str) or not proxied:
        return ""
    *_, size, name = proxied.split("/")
    return f"{_TMDB_IMAGE_BASE}/{size}/{name}"


def _tmdb_meta(
    conn: sqlite3.Connection, secret_key: str, kind: str, tmdb_id: int
) -> SuggestionsMeta | None:
    """The title's details as Watch shows them, from its TMDB cache or TMDB, with the ratings
    held; None when TMDB is not set up or gives no answer."""
    from mediaman.domain.library import catalog
    from mediaman.domain.library.metadata.tmdb import TmdbClient

    try:
        client = TmdbClient.from_db(conn, secret_key, timeout=_TMDB_TIMEOUT_S, retry=False)
        if client is None:
            return None
        fields = catalog.details(client, kind, tmdb_id, brief=True)
        held = conn.execute(
            "SELECT imdb_rating, rt_rating FROM ratings_cache WHERE tmdb_id = ? AND media_type = ?",
            (tmdb_id, kind),
        ).fetchone()
        runtime = fields.get("runtime_min")
        return SuggestionsMeta(
            tmdb_id=tmdb_id,
            year=str(fields.get("year") or ""),
            runtime=str(runtime) if isinstance(runtime, int) and runtime > 0 else "",
            description=str(fields.get("overview") or ""),
            rating=str(fields.get("tmdb_rating") or ""),
            imdb_rating=str(held[0] or "") if held else "",
            rt_rating=str(held[1] or "") if held else "",
            poster_url=_tmdb_image(fields.get("poster_url")),
        )
    # rationale: the details only dress the mail; whatever TMDB or its cache fails with, the
    # mail still goes out with the blocks it has.
    except Exception:
        logger.warning("TMDB details for a request mail failed (tmdb=%s)", tmdb_id, exc_info=True)
        return None


def _watch_url(row: ClaimedNotificationRow, site: str, year: str = "") -> str:
    """The address of the title's page, or "" with no *site*. A title with no TMDB id is
    searched for by name."""
    if not site:
        return ""
    if not row.tmdb_id:
        return f"{site}/search?q={quote(row.title, safe='')}"
    kind = "movie" if row.media_type == "movie" else "tv"
    path = title_path(
        f"tmdb-{kind}-{row.tmdb_id}",
        row.title,
        year=int(year) if year.isdigit() else None,
    )
    return site + path


def play_key(conn: sqlite3.Connection, news: News, username: str | None) -> str | None:
    """The Plex key that plays the title: the film's, or that of the first episode *username*
    has not seen in the seasons *news* is about, Specials only where it is about them. None
    when the library does not list it yet, or they have seen it all."""
    row = news.row
    if row.media_type == "movie":
        found = conn.execute(
            "SELECT plex_rating_key FROM media_items WHERE unlisted = 0 AND media_type = 'movie'"
            " AND tmdb_id = ? ORDER BY added_at DESC LIMIT 1",
            (row.tmdb_id,),
        ).fetchone()
        return str(found[0]) if found else None
    found = conn.execute(
        "SELECT json_extract(e.value, '$.key') FROM media_items m, json_each(m.episode_keys) e"
        " WHERE m.unlisted = 0 AND m.show_rating_key IS NOT NULL"
        " AND (m.tmdb_id = :tmdb OR m.tvdb_id = :tvdb)"
        " AND CASE WHEN :seasons = '[]' THEN m.season_number > 0"
        " ELSE m.season_number IN (SELECT value FROM json_each(:seasons)) END"
        " AND NOT EXISTS (SELECT 1 FROM watch_progress w WHERE w.username = :name"
        " AND w.rating_key = json_extract(e.value, '$.key') AND (w.watched = 1 OR w.seen_at IS NOT NULL))"
        " AND NOT EXISTS (SELECT 1 FROM plex_plays p WHERE p.username = :name"
        " AND p.rating_key = json_extract(e.value, '$.key'))"
        " ORDER BY m.season_number, json_extract(e.value, '$.number') LIMIT 1",
        {
            "tmdb": row.tmdb_id,
            "tvdb": row.tvdb_id,
            "seasons": str(list(news.seasons)),
            "name": username,
        },
    ).fetchone()
    return str(found[0]) if found and found[0] else None


def season_label(season_number: int | None) -> str:
    """How a mail names one season: "Season 2", "Specials" for season 0, "" for none."""
    if season_number is None:
        return ""
    return "Specials" if season_number == 0 else f"Season {season_number}"


def seasons_label(seasons: Iterable[int]) -> str:
    """How a mail names several seasons: "Season 1", "Seasons 1 and 2", "Seasons 1, 2 and 3",
    "Season 1 and Specials"."""
    numbers = sorted(set(seasons))
    regular = [str(n) for n in numbers if n != 0]
    specials = ["Specials"] if 0 in numbers else []
    if not regular:
        return "".join(specials)
    said = [f"Season{'s' if len(regular) > 1 else ''} {regular[0]}", *regular[1:], *specials]
    return said[0] if len(said) == 1 else f"{', '.join(said[:-1])} and {said[-1]}"


def cut_text(text: str, most: int) -> str:
    return text if len(text) <= most else text[: most - 1].rstrip() + "…"


def _score(meta: SuggestionsMeta) -> str:
    star = f"IMDb {meta.imdb_rating}" if meta.imdb_rating else ""
    if not star and meta.rating:
        star = f"TMDB {meta.rating}"
    tomatoes = meta.rt_rating.strip().removesuffix("%")
    return " · ".join(filter(None, (star, f"Rotten Tomatoes {tomatoes}%" if tomatoes else "")))


def _same_title(a: ClaimedNotificationRow, b: ClaimedNotificationRow) -> bool:
    return a.service == b.service and (
        (a.tmdb_id is not None and a.tmdb_id == b.tmdb_id)
        or (a.tvdb_id is not None and a.tvdb_id == b.tvdb_id)
    )


def by_title(news: Iterable[News]) -> list[News]:
    """*news* with each title once, in the order asked: a person may wait on two seasons of a
    show, or on one twice. One partly there is joined only by its like, as the count is of its
    seasons alone."""
    found: list[News] = []
    for one in news:
        at = next(
            (
                i
                for i, other in enumerate(found)
                if _same_title(one.row, other.row)
                and one.part == other.part
                and (one.part is None or one.seasons == other.seasons)
            ),
            None,
        )
        if at is None:
            found.append(one)
            continue
        other = found[at]
        whole = not (one.seasons and other.seasons)
        episodes = 0 if whole else one.episodes + other.episodes
        if one.seasons == other.seasons:
            episodes = other.episodes
        found[at] = replace(
            other,
            # A row with no season is of the whole title, which covers any season beside it.
            seasons=() if whole else tuple(sorted({*one.seasons, *other.seasons})),
            episodes=episodes,
        )
    return found


@dataclass(frozen=True, slots=True)
class Desk:
    """What every mail of one pass is made with."""

    conn: sqlite3.Connection
    base_url: str
    secret_key: str
    suggestions: Mapping[int, SuggestionsMeta] = field(default_factory=dict)


def _mail_title(
    news: News, mail: MailKind, desk: Desk, username: str | None, alone: bool
) -> MailTitle:
    """*news* as its mail draws it; *alone* when the mail is about it only."""
    row, site = news.row, site_of(desk.base_url)
    movie = row.media_type == "movie"
    meta = desk.suggestions.get(row.tmdb_id) if row.tmdb_id else None
    if meta is None and row.tmdb_id:
        meta = _tmdb_meta(desk.conn, desk.secret_key, "movie" if movie else "tv", row.tmdb_id)
    if meta is None:
        meta = SuggestionsMeta(row.tmdb_id or 0, "", "", "", "", "", "", "")
    label = seasons_label(news.seasons)
    brief = news.part is not None or len(row.title) > LONG_TITLE
    facts = (
        label or ("" if brief else "Film" if movie else "Show"),
        f"{news.episodes} episode{'' if news.episodes == 1 else 's'}"
        if news.episodes and label and not brief
        else "",
        "" if brief else meta.year,
        # A show's is of one episode, which says little of what is ready.
        length_text(int(meta.runtime)) if movie and meta.runtime.isdigit() else "",
    )
    # With no site it is TMDB's own address, which names its size.
    at_size = re.sub(rf"^({_TMDB_IMAGE_BASE})/[^/]+/", rf"\1/{_POSTER_SIZE}/", meta.poster_url)
    poster_url = mail_tmdb_image_url(at_size, _POSTER_SIZE, desk.secret_key, desk.base_url)
    # Only this site makes grey copies, for the address it signed.
    ours = bool(poster_url and site and poster_url.startswith(site))
    key = play_key(desk.conn, news, username) if mail == "ready" and site else None
    return MailTitle(
        title=row.title,
        kind="movie" if movie else "tv",
        season_label=label,
        note=_part_text(news.part),
        facts=" · ".join(filter(None, facts)),
        score=_score(meta),
        description=cut_text(meta.description, _DESCRIPTION_MOST),
        poster_url=poster_url or "",
        grey_url=f"{poster_url}&grey=1" if ours else "",
        band=tmdb_band(_POSTER_SIZE, meta.poster_url.rpartition("/")[2])
        if mail == "ready" and alone and poster_url
        else PLAIN_BAND,
        play_url=f"{site}/watch/play/{key}" if key else "",
        title_url=_watch_url(row, site, meta.year),
    )


_TEMPLATES: dict[MailKind, str] = {
    "ready": "download_ready.html",
    "looking": "still_looking.html",
}
_NEWS: dict[MailKind, str] = {
    "ready": "Ready",
    "looking": "Still looking",
}


def _part_text(part: tuple[int, int] | None) -> str:
    if part is None:
        return ""
    return f"{part[0]} of {part[1]} episodes {'is' if part[0] == 1 else 'are'} ready"


def subject_of(mail: MailKind, titles: Sequence[News]) -> str:
    """The news, then what it is about: "Ready: Salt Road, season 2", "Still looking: Salt Road
    and 4 more"."""
    first = titles[0]
    # A line break or other control character in a title would make the header unsendable.
    name = one_line(cut_text(first.row.title, _SUBJECT_TITLE_MOST))
    if len(titles) > 1:
        return f"{_NEWS[mail]}: {name} and {len(titles) - 1} more"
    label = seasons_label(first.seasons)
    what = f"{name}, {label[0].lower()}{label[1:]}" if label else name
    if mail == "ready" and first.part is not None:
        return f"{first.part[0]} of {first.part[1]} episodes ready: {what}"
    return f"{_NEWS[mail]}: {what}"


_COUNTS = ("three", "four", "five", "six", "seven", "eight", "nine", "ten")


def _preview(
    mail: MailKind, drawn: Sequence[MailTitle], count: int, ready_mail: bool, searched: bool
) -> str:
    if mail == "ready":
        if count == 1:
            play = "Play it any time." if drawn[0].play_url else ""
            return ". ".join(filter(None, (drawn[0].facts, play)))
        said = "Both" if count == 2 else f"All {_COUNTS[count - 3] if count <= 10 else count}"
        return f"{said} you asked for are here."
    return looking_line([title.note for title in drawn], ready_mail, searched)


def looking_line(notes: Sequence[str], ready_mail: bool, searched: bool = True) -> str:
    """What is told of the titles still looked for, *notes* being how much of each is ready, ""
    of one nothing of which is; *searched* where all are out and were searched for in vain."""
    tell = " and tell you." if ready_mail else "."
    if len(notes) == 1 and notes[0]:
        return f"{notes[0]}. We’ll keep looking for the rest{tell}"
    none = "No copy found yet. " if searched else "Not available yet. "
    return f"{'' if any(notes) else none}We’ll keep looking{tell}"


def build_request_mail(
    mail: MailKind, news: Sequence[News], desk: Desk, *, email: str, username: str | None
) -> tuple[str, str, str]:
    """The subject, the HTML and the stop address of one person's mail about *news*, at least
    one. *username* is None for an address that is no account's, which has no settings and
    nothing to stop."""
    titles = by_title(news)
    count = len(titles)
    drawn = [
        _mail_title(one, mail, desk, username, alone=count == 1) for one in titles[:TITLES_MOST]
    ]
    subject = subject_of(mail, titles)
    site = site_of(desk.base_url)
    choices = user_choices(desk.conn, username) if username else None
    ready_mail = choices is None or choices["ready"]
    searched = all(one.searched for one in news)
    stop = stop_url(email, "asked", desk.base_url, desk.secret_key) if username else ""
    html = get_notification_template(_TEMPLATES[mail]).render(
        subject=subject,
        preview=_preview(mail, drawn, count, ready_mail, searched),
        site=site,
        titles=drawn,
        count=count,
        more=count - len(drawn),
        looking=looking_line([title.note for title in drawn], ready_mail, searched),
        home_url=f"{site}/" if site else "",
        settings_url=settings_url(desk.base_url) if username else "",
        stop_url=stop,
    )
    return subject, html, stop
