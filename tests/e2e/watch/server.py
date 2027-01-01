"""The real mediaman app on 127.0.0.1 with the made-up library, Plex, the download engine and TMDB
answered by fakes in-process (TMDB's in ``tmdb.py``), its disks and clock set by the state it is in.

Run as ``python -m tests.e2e.watch.server <data dir> <port> [state]``. Before it serves it writes
``people.json`` (amy, an admin, and bob, a viewer: each one's password and session token) to the
data dir. Any attempt to reach a host other than this machine is refused and written to
``escaped.log`` there.

Seams, all in this process and none in the app:

- clock: ``mediaman.shared.time.now_utc`` is replaced before the app is imported, so every
  module reads the state's time (Sat 12 Dec 2026, running on). Code that calls
  ``datetime.now`` or SQLite's ``now`` itself still reads the machine's clock.
- Plex: plexapi's session, as well as mediaman's own HTTP client, is answered by the fake
  Plex, so Settings' check of it and its list of libraries stay on this machine.
- disks: ``domain.eviction.disks._read`` answers each library folder's total and free bytes
  from the state, so /media/movies and /media/tv need not exist; and as nothing is ever
  removed, a title's path is checked against the delete folders by name alone, and what would
  go counts each title for its recorded size.
- downloads: the app runs with the engine on. The real one is never started:
  ``tests.helpers.fake_engine.FakeEngine``, filled by the state, is published in its place.
- several disks: in the ``disks_*`` states and ``title_away`` (``states_disks.py``) the library
  folders are real, under a folder of the server's own that is removed as it stops; the app
  reads a mount table made up for them, ``shutil.disk_usage`` answers their made-up sizes, Plex's
  libraries and folder browser are ``FakeMediaPlex`` over those folders, NZBGet is the client
  tests' stand-in, and while a state adds a disk its setup is run as the app's tick would.
- setup: in the ``fresh`` states there is no account, and the setup code is fixed
  (``states.SETUP_CODE``); plex.tv, the Sonarr and Radarr a library is brought in from,
  NZBGet at nzbget.test:6789 and an SMTP server at smtp.test are fakes too.
  ``/_watch/plex_tv?mode=no_server`` makes plex.tv's account own no server, and
  ``two_servers`` gives it a second one that does not answer.
- TVs: a state's answering TVs are heard from every two seconds (``_hear_tvs``).
- mail: Mailgun answers every send, and each mail sent is written to ``mail.jsonl`` in the
  data dir (to, subject, html), so a test can open the link it holds.
- AI: a taste portrait asked of the model is answered, after a second and a half, with
  ``states.NEW_PORTRAIT``, its styles' anchors then found in the fake TMDB. A message about
  taste is answered after a second with a reply, the note with the message added, and More of
  (or Less of, when it says "less") each listed style it names. Nothing else is asked of it.
  A state is put in only once a portrait still being made is kept, so it cannot be written
  over the new state.
- own picks: the check-in's answers of someone who has played too little are answered by one
  own pick, a film of the made-up TMDB the library lacks, said to come from the first kind they
  put on, without the model (``_install_own_picks_answer``).
- search: a question asked of the AI in search is answered at once with made-up titles in
  rows, and the person's own phrases are made-up ones, without the model
  (``_install_search_answer``).
- streams: Plex's transcoder answers any start with the one film segment over and over
  (``tests.e2e.fake_transcode``). ``GET /_watch/hovers`` lists the light streams a card's hover
  started (title key, offset in seconds, whether stopped); after ``/_watch/refuse_streams``
  every start is refused, until the next state.
- control: ``GET /_watch/state/<name>``, ``/_watch/step`` and
  ``/_watch/download?title=&stage=&percent=`` switch state, take a timed step, and move a
  download along; each answers what it did as JSON. ``/_watch/stop_link?site=&email=&what=`` answers
  with the link a mail to that address ends with, ``/_watch/show_link?title=&tmdb_id=`` with the
  path of the one a mail has for a show, and ``/_watch/later?minutes=`` moves the clock on.
- web address: in the ``sign_in_*`` states it is this app's own, ``http://localhost``, where
  passkeys work, and there alone a Claude is let in without https (``_install_local_address``).
"""

from __future__ import annotations

import colorsys
import contextlib
import hashlib
import io
import json
import os
import secrets
import shutil
import signal
import sqlite3
import sys
import tempfile
import threading
import time
import traceback
import zlib
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import parse_qs, urlsplit

import requests

from tests.e2e import fake_transcode
from tests.e2e import server as base
from tests.e2e.watch import library as lib
from tests.e2e.watch import (
    states,
    states_admin,
    states_disks,
    states_household,
    states_setup,
    states_sign_in,
    states_viewer_screens,
    tmdb,
)
from tests.e2e.watch.states_sign_in import PASSWORDS, ROLES
from tests.helpers import fake_plex

if TYPE_CHECKING:
    from fastapi import FastAPI

world = states.World()


class _AdminView:
    """The world as ``states_admin`` reads it: the household states are on its disks."""

    @property
    def state(self) -> str:
        return states_household.as_admin(world.state)


_control = threading.Lock()
# The film is as long as the longest title, so that a stream can start wherever one was left.
_SEGMENTS = 2000
# The light streams a card's hover started: by Plex session, in the order they began.
_hovers: dict[str, dict[str, Any]] = {}
_streams_refused = threading.Event()


def _transcode(url: str, params: dict[str, str]) -> requests.Response | None:
    path = urlsplit(url).path
    if path == f"{fake_transcode.TRANSCODE}/decision" and _streams_refused.is_set():
        return base._answer(500, "", "application/xml")
    # Only a hover asks for segments this short; a full play is not listed.
    if path == f"{fake_transcode.TRANSCODE}/start.m3u8" and params.get("secondsPerSegment") == "2":
        _hovers[params["session"]] = {
            "key": params["path"].rsplit("/", 1)[1],
            "offset": int(params["offset"]),
            "stopped": False,
        }
    if path == f"{fake_transcode.TRANSCODE}/stop" and params["session"] in _hovers:
        _hovers[params["session"]]["stopped"] = True
    return fake_transcode.answer(url, params, _SEGMENTS)


def _install_clock() -> None:
    import mediaman.shared.time as clock

    clock.now_utc = world.now


def _install_local_address(port: int) -> None:
    from mediaman.domain.auth.oauth import provider
    from mediaman.shared.settings_reader import get_string_setting

    real = provider.oauth_base_url
    local = f"http://{states_sign_in.RP_ID}:{port}"

    def base_url(conn: sqlite3.Connection) -> str | None:
        if world.state in states_sign_in.STATES and get_string_setting(conn, "base_url") == local:
            return local
        return real(conn)

    provider.oauth_base_url = base_url


def _install_portrait_answer() -> None:
    import time

    from mediaman.domain.ai.picks import taste_portrait

    def ask(job: str, *_args: object, **_kwargs: object) -> list[dict[str, Any]]:
        if job != "portrait":
            raise AssertionError(f"e2e: no fake answers the AI's {job!r}")
        # Long enough for the page to show the update on its way.
        time.sleep(1.5)
        return [states.NEW_PORTRAIT]

    taste_portrait.ask = ask  # type: ignore[assignment]


def _install_chat_answer() -> None:
    import re
    import time

    from mediaman.domain.ai.picks import taste_chat

    def ask(_job: str, _instructions: str, prompt: str, *_a: object, **_k: object) -> list[Any]:
        time.sleep(1.0)  # long enough for the page to show mediaman typing
        said = re.search(r"^Their message: (.*)$", prompt, re.M)
        note = re.search(r"^Their own note: (.*)$", prompt, re.M)
        message = said.group(1) if said else ""
        before = note.group(1) if note and note.group(1) != "(none yet)" else ""
        choice = -1 if "less" in message.casefold() else 1
        choices = [
            {"key": key, "name": name, "choice": choice}
            for key, name in re.findall(r"^- ([a-z0-9-]+): ([^(\n]+?)(?: \(.*)?$", prompt, re.M)
            if name.casefold() in message.casefold()
        ]
        return [
            {
                "reply": "Got it. I will keep that in mind for your picks from now on.",
                "note": f"{before} {message}".strip()[:600],
                "choices": choices,
            }
        ]

    taste_chat.ask = ask  # type: ignore[assignment]


def _install_own_picks_answer() -> None:
    from mediaman.domain.ai.picks import personal
    from mediaman.domain.ai.picks.styles import read_choices

    def made(conn: sqlite3.Connection, user_id: int, **_kwargs: object) -> bool:
        row = conn.execute("SELECT username FROM admin_users WHERE id = ?", (user_id,)).fetchone()
        liked = [c.name for c in read_choices(conn, user_id) if c.choice > 0]
        if row is None or not liked:
            return False
        held = {m.title for m in lib.MOVIES}
        tmdb_id, title = next(
            (t.tmdb_id, t.title)
            for (kind, _), t in tmdb._titles().items()
            if kind == "movie" and t.title not in held
        )
        day = world.now().date().isoformat()
        with conn:
            conn.execute(
                "INSERT INTO user_picks (username, title, year, media_type, tmdb_id, description,"
                " reason, poster_url, batch_id, created_at) VALUES (?, ?, 2019, 'movie', ?, ?, ?,"
                " ?, ?, ?)",
                (
                    row[0],
                    title,
                    tmdb_id,
                    f"{title}: a story worth your evening.",
                    f"Because you put {liked[0]} on.",
                    f"/poster-movie-{tmdb_id}.jpg",
                    day,
                    world.now().isoformat(),
                ),
            )
        return True

    personal.own_picks_from_answers = made  # type: ignore[assignment]


def _install_search_answer() -> None:
    """A question asked of the AI in search is answered at once, never by the model: films, TV
    and anime of the made-up TMDB, some the library holds, in rows of a style and one of
    something new, with the best five and other ways to ask. A chip keeps every other title."""
    from mediaman.domain.ai import search as search_assist
    from mediaman.domain.ai.search import answers

    titles = {(kind, t.title): t for (kind, _), t in tmdb._titles().items()}
    films = [m.title for m in lib.MOVIES[:4]]
    gone = [e.title for e in lib.EVICTIONS if e.show is None][:2]
    shows = [s.title for s in lib.SHOWS if not s.anime][:4]
    anime = [s.title for s in lib.SHOWS if s.anime][:3]
    rows = [
        ("Quiet character dramas", False, [("movie", n) for n in films]),
        ("Slow-burn mystery series", False, [("tv", n) for n in shows]),
        ("Anime worth the binge", False, [("tv", n) for n in anime]),
        ("Something new: coastal crime stories", True, [("movie", n) for n in gone]),
    ]

    def card(kind: str, name: str) -> answers.AnswerTitle:
        t = titles[kind, name]
        return answers.AnswerTitle(
            media_type=kind,
            tmdb_id=t.tmdb_id,
            title=t.title,
            year=t.year,
            poster_path=f"/poster-{kind}-{t.tmdb_id}.jpg",
            vote_average=7.4,
            minutes=104 if kind == "movie" else 45,
            season_count=len(t.seasons) if t.seasons else None,
            genre="Drama",
            reason="A patient story that rewards a quiet evening.",
            reason_lead=None,
            anime=False,
        )

    def make_answer(
        _conn: object, _client: object, question: Any, taste: Callable[[], Any], **_kw: object
    ) -> answers.AssistAnswer:
        known = taste()
        own = list(dict.fromkeys([*known.liked, *known.played]))
        personal = search_assist.is_personal(question.text)
        kept = [
            (title, fresh, named[:: 2 if question.refine else 1]) for title, fresh, named in rows
        ]
        found = [card(kind, name) for *_, named in kept for kind, name in named]
        return answers.AssistAnswer(
            titles=found,
            chips=["Under two hours", "Funnier", "Darker"],
            instead=[],
            heading="Quiet stories worth your evening",
            rows=[
                answers.AnswerRow(
                    title=title,
                    # Each row follows two of the asker's own titles, while there are any.
                    sub=f"Like {' and '.join(theirs)}"
                    if personal and not fresh and (theirs := own[2 * at : 2 * at + 2])
                    else "",
                    fresh=fresh,
                    titles=[f"tmdb-{kind}-{titles[kind, name].tmdb_id}" for kind, name in named],
                )
                for at, (title, fresh, named) in enumerate(kept)
            ],
            hero=[answers.title_ref(t) for t in found[::3][:5]],
            thin=answers.is_thin(question, known),
            rewordings=["slow dramas set by the sea", "quiet mysteries with a twist"],
        )

    search_assist.make_answer = make_answer  # type: ignore[assignment]
    search_assist.make_phrases = lambda *_a, **_k: [  # type: ignore[assignment]
        "something calm by the sea",
        "a clever caper for tonight",
        "a gentle period comedy",
    ]


def _install_key_checks() -> None:
    """Settings checks a saved Claude key on opening; its SDK dials out, past the fakes of the
    HTTP client, so the check is answered here."""
    from fastapi.responses import JSONResponse

    from mediaman.web.routes.settings.testers import TESTERS

    TESTERS["anthropic"] = lambda _settings: JSONResponse({"ok": True})


def _install_disks() -> None:
    from mediaman.domain.engine.clients import nzbget_setup
    from mediaman.domain.engine.library import presence
    from mediaman.domain.eviction import disks, line, preview
    from mediaman.platform.storage import mounts, speed

    devices: dict[str, int] = {}

    usage, statvfs = shutil.disk_usage, os.statvfs

    def made_up(path: Any) -> tuple[int, int] | None:
        """The size and free room of the stand-in disk *path* lies on."""
        asked = os.fspath(path)
        for disk, sizes in list(world.disk_sizes.items()):
            if asked == disk or asked.startswith(disk + "/"):
                return sizes
        return None

    def disk_usage(path: Any) -> Any:
        found = made_up(path)
        if found is None:
            return usage(path)
        usage(path)  # one that is unplugged answers nothing
        total, free = found
        return type(usage("/"))(total, total - free, free)

    def fake_statvfs(path: Any) -> Any:
        real = statvfs(path)
        found = None if isinstance(path, int) else made_up(path)
        if found is None:
            return real
        block = 4096
        total, free = (size // block for size in found)
        return os.statvfs_result((block, block, total, free, free, *real[5:10]))

    shutil.disk_usage = disk_usage  # type: ignore[assignment]
    os.statvfs = fake_statvfs  # type: ignore[assignment]
    # A real one writes 1.5 GB, for longer on a slow machine than a test waits.
    speed.measure = lambda *_, **__: 212_000_000
    # How long NZBGet is watched after its restart, which no test waits for.
    nzbget_setup._PAUSE_WATCH_SECONDS = 1
    # On Linux a test's folders are under /tmp, which holds no media disk.
    mounts._SYSTEM = ("/proc", "/sys", "/dev")
    world.mountinfo = mounts._MOUNTINFO

    def read(folder: str) -> disks._Reading | str:
        found = world.disks.get(folder, "the folder is missing")
        if isinstance(found, str):
            return found
        # A device each, so stand-in disks that read alike stay apart.
        shared = states_admin.SHARED if _AdminView().state in states_admin.STATES else {}
        key = world.devices.get(folder, shared.get(folder, folder))
        device = devices.setdefault(key, len(devices) + 1)
        return disks._Reading(*found, device, folder, presence.Look(folder, True, False))

    def within(path: str, roots: list[str]) -> bool:
        return any(path.startswith(root.rstrip("/") + "/") for root in roots)

    disks._read = read
    preview._Disk.as_recorded = lambda _disk, _title: True  # type: ignore[method-assign]
    states_admin.stand_in_folders(cast(states.World, _AdminView()))
    line.path_within_delete_roots = within  # type: ignore[attr-defined,assignment]


# More fakes, for an install being set up: where each is looked up, never connected to.
NEW_HOSTS = {
    "nzbget.test": "10.0.0.5",
    "smtp.test": "10.0.0.6",
    "plex.tv": "93.184.215.20",
    "remote.plex.test": "93.184.215.21",
    "lib-sonarr.test": "10.0.0.7",
    "lib-radarr.test": "10.0.0.8",
    "api.mailgun.net": "93.184.215.22",
    "api.eu.mailgun.net": "93.184.215.22",
    "indexer.test": "10.0.0.9",
}
PIN_ID = 4242
PLEX_TOKEN = "plex-tv-e2e"
#: What an indexer says it can do, and a search of it that finds nothing.
_CAPS = (
    '<caps><searching><search available="yes" supportedParams="q"/>'
    '<tv-search available="yes" supportedParams="q"/>'
    '<movie-search available="yes" supportedParams="q"/></searching></caps>'
)
_NOTHING_FOUND = "<rss><channel></channel></rss>"

_BACK_KEYS = 90000


def _back(key: str) -> tuple[str, int | None, int] | None:
    """The title (a film's, or a show's), the season, and the show's index in the library, of an
    evicted film or season that came back: ``states.download`` keys it ``back-<n>``, and the
    download route makes that the number Plex gives, ``_BACK_KEYS`` + n."""
    for e in lib.EVICTIONS:
        if key == _back_key(e):
            j = next((j for j, s in enumerate(lib.SHOWS) if s.title == e.show), -1)
            return (e.show or e.title, e.season, j)
    return None


def _summary(title: str) -> str:
    return _xml(tmdb.overview(title))


def _back_key(e: lib.Eviction) -> str:
    title = e.title if e.show is None else f"{e.show} · {e.title}"
    return str(_BACK_KEYS + 100 + zlib.crc32(title.encode()) % 900)


def _library_show_keys() -> set[str]:
    return {states.show_key(j) for j, _ in enumerate(lib.SHOWS)}


def _plex_node(key: str) -> str | None:
    pics = f'thumb="/library/metadata/{key}/thumb/1" art="/library/metadata/{key}/art/1"'
    back = _back(key)
    if back is not None and back[1] is None:
        return (
            f'<MediaContainer librarySectionID="1"><Video type="movie" ratingKey="{key}"'
            f' title="{_xml(back[0])}" year="2019" duration="6000000"'
            f' summary="{_summary(back[0])}" {pics}><Media><Part id="{key}"><Stream id="1" streamType="1" codec="h264"/>'
            '<Stream id="2" streamType="2" selected="1" displayTitle="English"/></Part>'
            "</Media></Video></MediaContainer>"
        )
    if back is not None:
        j, n = back[2], back[1]
        section = 3 if j >= 0 and lib.SHOWS[j].anime else 2
        return (
            f'<MediaContainer librarySectionID="{section}"><Directory type="season"'
            f' ratingKey="{key}" parentRatingKey="{states.back_show_key(back[0])}" index="{n}"'
            f' title="Season {n}" parentTitle="{_xml(back[0])}" leafCount="{states.EPISODES}"'
            f" {pics}/></MediaContainer>"
        )
    for e in lib.EVICTIONS:
        if e.show and key == states.back_show_key(e.show) and key not in _library_show_keys():
            return (
                f'<MediaContainer librarySectionID="2"><Directory type="show" ratingKey="{key}"'
                f' title="{_xml(e.show)}" year="2019" summary="{_summary(e.show)}"'
                f" {pics}/></MediaContainer>"
            )
    for i, m in enumerate(lib.MOVIES):
        if states.movie_key(i) == key:
            return (
                f'<MediaContainer librarySectionID="1"><Video type="movie" ratingKey="{key}"'
                f' title="{_xml(m.title)}" year="{m.year}" duration="6000000"'
                f' summary="{_summary(m.title)}" {pics}><Media><Part id="{key}"><Stream id="1" streamType="1" codec="h264"/>'
                '<Stream id="2" streamType="2" selected="1" displayTitle="English"/></Part>'
                "</Media></Video></MediaContainer>"
            )
    for j, s in enumerate(lib.SHOWS):
        section = 3 if s.anime else 2
        if states.show_key(j) == key:
            return (
                f'<MediaContainer librarySectionID="{section}"><Directory type="show"'
                f' ratingKey="{key}" title="{_xml(s.title)}" year="{s.year}"'
                f' summary="{_summary(s.title)}" {pics}/></MediaContainer>'
            )
        for n in s.seasons:
            season = states.season_key(j, n)
            if len(key) == len(season) + 2 and key.startswith(season):
                e = int(key[len(season) :])
                return (
                    f'<MediaContainer librarySectionID="{section}"><Video type="episode"'
                    f' ratingKey="{key}" parentRatingKey="{season}"'
                    f' grandparentRatingKey="{states.show_key(j)}" index="{e}" parentIndex="{n}"'
                    f' title="Episode {e}" grandparentTitle="{_xml(s.title)}" duration="2700000"'
                    f' {pics}><Media><Part id="{key}"><Stream id="1" streamType="1" codec="h264"/>'
                    '<Stream id="2" streamType="2" selected="1" displayTitle="English"/></Part>'
                    "</Media></Video></MediaContainer>"
                )
            if season == key:
                return (
                    f'<MediaContainer librarySectionID="{section}"><Directory type="season"'
                    f' ratingKey="{key}" parentRatingKey="{states.show_key(j)}" index="{n}"'
                    f' title="{f"Season {n}" if n else "Specials"}" parentTitle="{_xml(s.title)}"'
                    f' leafCount="{s.episodes_here(n)}" {pics}/></MediaContainer>'
                )
    return None


def _episodes(season: str) -> str | None:
    """Plex's episodes of the season whose key is *season*, or None for no season's key."""
    back = _back(season)
    if back is not None and back[1] is not None:
        show, n, _ = back
        nodes = "".join(
            f'<Video type="episode" ratingKey="{season}{e:02d}" parentRatingKey="{season}"'
            f' grandparentRatingKey="{states.back_show_key(show)}" index="{e}" parentIndex="{n}"'
            f' title="Episode {e}" summary="Episode {e} of {_xml(show)}." duration="2700000"'
            f' originallyAvailableAt="2019-03-{e * 3:02d}"'
            f' thumb="/library/metadata/{season}{e:02d}/thumb/1"/>'
            for e in range(1, states.EPISODES + 1)
        )
        return f'<MediaContainer parentIndex="{n}">{nodes}</MediaContainer>'
    for j, s in enumerate(lib.SHOWS):
        for n in s.seasons:
            if states.season_key(j, n) != season:
                continue
            nodes = "".join(
                f'<Video type="episode" ratingKey="{season}{e:02d}" parentRatingKey="{season}"'
                f' grandparentRatingKey="{states.show_key(j)}" index="{e}" parentIndex="{n}"'
                f' title="Episode {e}" summary="Episode {e} of {_xml(s.title)}." duration="2700000"'
                f' originallyAvailableAt="{aired.isoformat()}"'
                f' thumb="/library/metadata/{season}{e:02d}/thumb/1"/>'
                for e, aired in enumerate(s.air_dates(n)[: s.episodes_here(n)], start=1)
            )
            return f'<MediaContainer parentIndex="{n}">{nodes}</MediaContainer>'
    return None


@cache
def _picture(source: str, width: int, height: int) -> bytes:
    """A calm two-tone gradient, its hue fixed by the title's key, so each title has a picture
    of its own that reads on screen as a poster does."""
    from PIL import Image, ImageOps

    key = next((p for p in source.split("/") if p.isdigit()), source)
    hue = zlib.crc32(key.encode()) % 360
    dark = tuple(int(c * 255) for c in colorsys.hls_to_rgb(hue / 360, 0.16, 0.45))
    light = tuple(int(c * 255) for c in colorsys.hls_to_rgb(((hue + 40) % 360) / 360, 0.55, 0.5))
    ramp = Image.linear_gradient("L").resize((width, height))
    out = io.BytesIO()
    ImageOps.colorize(ramp, dark, light).save(out, "JPEG", quality=85)
    return out.getvalue()


def _seed_posters(conn: sqlite3.Connection, db_path: str) -> None:
    """Put a poster in the poster cache for each title the library has let go: the app serves
    those from the cache alone, as Plex no longer lists them."""
    from mediaman.web.routes.poster.cache import get_cache_dir, write_poster_cache

    cache_dir = get_cache_dir(str(Path(db_path).parent))
    keys = conn.execute(
        "SELECT DISTINCT media_item_id FROM audit_log WHERE action IN ('evicted', 'deleted')"
        " AND media_item_id IS NOT NULL"
    ).fetchall()
    for (key,) in keys:
        path = cache_dir / f"{hashlib.sha256(f'{key}:original'.encode()).hexdigest()}.jpg"
        if not path.exists():
            picture = _picture(f"/library/metadata/{key}/thumb/1", *base.ORIGINAL_POSTER)
            write_poster_cache(cache_dir, path, key, picture, "image/jpeg")


def _poster(key: str, width: int, height: int) -> requests.Response:
    style = world.posters[key]
    if style == "none":
        return base._answer(404, "", "application/xml")
    return base._answer(200, states_viewer_screens.poster(style, width, height), "image/jpeg")


def _sessions() -> str:
    """Plex's sessions: each title the state has playing, on a living-room TV."""
    keys = states.keys()
    nodes = []
    for n, (title, person) in enumerate(world.playing):
        key = keys[title]
        show, _, season = title.partition(" · Season ")
        about = (
            f'type="episode" ratingKey="9{key}" parentRatingKey="{key}"'
            f' grandparentRatingKey="{keys[show]}" grandparentTitle="{_xml(show)}"'
            f' parentIndex="{season}" index="1" title="Episode 1"'
            if season
            else f'type="movie" ratingKey="{key}" title="{_xml(title)}"'
        )
        nodes.append(
            f'<Video {about}><User title="{_xml(person)}"/>'
            f'<Player title="Living Room TV" product="Plex for LG" local="1"/>'
            f'<Session id="s{n}" bandwidth="20000" location="lan"/></Video>'
        )
    return f'<MediaContainer size="{len(nodes)}">{"".join(nodes)}</MediaContainer>'


def _xml(text: str) -> str:
    return text.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")


def _movie_listing() -> str:
    """The Films library as Plex lists it: each film with its file, in a folder of its own under
    ``states.PLEX_FILMS`` in the app's data folder, and its TMDB id."""
    root = f"{os.environ['MEDIAMAN_DATA_DIR']}/{states.PLEX_FILMS}"
    videos = "".join(
        f'<Video type="movie" ratingKey="{states.movie_key(i)}" title="{_xml(m.title)}"'
        f' guid="plex://movie/e2e{i}" year="{m.year}" addedAt="1700000000" updatedAt="1700000000"'
        f' thumb="/library/metadata/{states.movie_key(i)}/thumb/1">'
        f'<Media><Part id="{states.movie_key(i)}" file="{root}/{_xml(m.title)} ({m.year})/'
        f'{_xml(m.title)}.mkv" size="{int(m.gb * 1_000_000_000)}"/></Media>'
        f'<Guid id="tmdb://{5000 + i}"/></Video>'
        for i, m in enumerate(lib.MOVIES)
    )
    return f'<MediaContainer librarySectionID="1">{videos}</MediaContainer>'


def _plex(path: str, query: dict[str, list[str]]) -> requests.Response:
    xml = "application/xml"
    if world.bare and path.startswith("/library/sections/"):
        return base._answer(200, '<MediaContainer size="0" totalSize="0"/>', xml)
    if path == "/identity":
        return base._answer(200, '<MediaContainer machineIdentifier="e2e"/>', xml)
    if path == "/":
        server = 'friendlyName="Plex" machineIdentifier="e2e" version="1.41.0.0"'
        return base._answer(200, f"<MediaContainer {server}/>", xml)
    if path == "/library":
        return base._answer(200, '<MediaContainer title1="Plex Library"/>', xml)
    if path == "/library/sections":
        sections = "".join(
            f'<Directory key="{key}" type="{kind}" title="{title}"/>'
            for key, kind, title in ((1, "movie", "Films"), (2, "show", "TV"), (3, "show", "Anime"))
        )
        return base._answer(200, f"<MediaContainer>{sections}</MediaContainer>", xml)
    counting = query.get("X-Plex-Container-Size") == ["0"]
    if counting and path in (
        "/library/sections/1/all",
        "/library/sections/2/all",
        "/library/sections/3/all",
    ):
        # Asked with a page size of 0, for how many titles a library holds.
        total = {"1": len(lib.MOVIES), "2": len(lib.SHOWS), "3": 0}[path.split("/")[3]]
        return base._answer(200, f'<MediaContainer size="0" totalSize="{total}"/>', xml)
    if path == "/library/sections/1/all":
        return base._answer(200, _movie_listing(), xml)
    if path == "/status/sessions":
        return base._answer(200, _sessions(), xml)
    if path == "/statistics/resources":
        figures = (
            'at="1" hostCpuUtilization="12" hostMemoryUtilization="40"'
            ' processCpuUtilization="4" processMemoryUtilization="6"'
        )
        return base._answer(
            200, f"<MediaContainer><StatisticsResources {figures}/></MediaContainer>", xml
        )
    if path == "/photo/:/transcode":
        source = query["url"][0]
        width = int(query["width"][0])
        height = width * 9 // 16 if "/art/" in source else int(query["height"][0])
        key = next((p for p in source.split("/") if p.isdigit()), "")
        if "/thumb" in source and key in world.posters:
            return _poster(key, width, height)
        return base._answer(200, _picture(source, width, height), "image/jpeg")
    parts = path.strip("/").split("/")
    if parts[:2] != ["library", "metadata"] or len(parts) < 3:
        return base._answer(404, "", xml)
    key = parts[2]
    if len(parts) > 3 and parts[3] == "thumb" and key in world.posters:
        return _poster(key, *base.ORIGINAL_POSTER)
    if len(parts) > 3 and parts[3] in ("thumb", "art"):
        size = base.ORIGINAL_ART if parts[3] == "art" else base.ORIGINAL_POSTER
        return base._answer(200, _picture(path, *size), "image/jpeg")
    if parts[3:] == ["children"]:
        j = next((j for j, _ in enumerate(lib.SHOWS) if states.show_key(j) == key), None)
        gone = [e for e in lib.EVICTIONS if e.show and states.back_show_key(e.show) == key]
        if j is None and gone and key not in _library_show_keys():
            seasons = "".join(
                (_plex_node(_back_key(e)) or "")
                .removeprefix("<MediaContainer")
                .split(">", 1)[1]
                .removesuffix("</MediaContainer>")
                for e in gone
                if _back_key(e) in world.returned
            )
            return base._answer(200, f"<MediaContainer>{seasons}</MediaContainer>", xml)
        if j is None:
            episodes = _episodes(key)
            return base._answer(200, episodes, xml) if episodes else base._answer(404, "", xml)
        kept = (_plex_node(states.season_key(j, n)) or "" for n in lib.SHOWS[j].seasons)
        back = (
            _plex_node(_back_key(e)) or ""
            for e in lib.EVICTIONS
            if e.show == lib.SHOWS[j].title and _back_key(e) in world.returned
        )
        seasons = "".join(
            node.removeprefix("<MediaContainer").split(">", 1)[1].removesuffix("</MediaContainer>")
            for node in (*kept, *back)
        )
        return base._answer(200, f"<MediaContainer>{seasons}</MediaContainer>", xml)
    node = _plex_node(key)
    return base._answer(200, node, xml) if node else base._answer(404, "", xml)


def _nzbget(method: object) -> requests.Response:
    """NZBGet set up as the engine needs it, with nothing queued."""
    config = {"KeepHistory": "30", "Category1.Name": "movies", "Category2.Name": "tv"}
    config |= states_admin.nzbget_config(_AdminView().state)
    results: dict[object, object] = {
        "version": "24.5",
        "config": [{"Name": name, "Value": value} for name, value in config.items()],
        "history": [],
        "listgroups": [],
        # Asked to delete a job it does not have.
        "editqueue": False,
    }
    body = {"result": results.get(method, {"ServerTime": 0})}
    return base._answer(200, json.dumps(body), "application/json")


def _import_arr(app: str, path: str, query: dict[str, list[str]]) -> requests.Response:
    """The Sonarr or Radarr a first run brings a library in from, narrowed as the apps narrow
    a list: a show's episodes and files by ``seriesId``, a film's file by ``movieFileIds``."""
    js = "application/json"
    name = path.removeprefix("/api/v3/")
    found = states.import_arr(app, os.environ["MEDIAMAN_DATA_DIR"], name)
    if found is None:
        return base._answer(404, "{}", js)
    if isinstance(found, list) and "seriesId" in query:
        found = [r for r in found if str(r.get("seriesId")) in query["seriesId"]]
    if name == "moviefile":
        found = [r for r in found if str(r["id"]) in query.get("movieFileIds", [])]
    return base._answer(200, json.dumps(found), js)


def _plex_tv(method: str, path: str) -> requests.Response:
    """plex.tv as a person signing in sees it: the PIN is approved on its second poll, and the
    account owns one server, reachable on this network and, in vain, from outside it."""
    js = "application/json"
    if method == "POST" and path == "/api/v2/pins":
        world.pin_polls = 0
        body = {"id": PIN_ID, "code": "ABCD1234", "expiresIn": 900}
        return base._answer(201, json.dumps(body), js)
    if method == "GET" and path == f"/api/v2/pins/{PIN_ID}":
        world.pin_polls += 1
        body = {"id": PIN_ID, "authToken": PLEX_TOKEN if world.pin_polls >= 2 else None}
        return base._answer(200, json.dumps(body), js)
    if method == "GET" and path == "/api/v2/resources":
        if world.plex_tv == "no_server":
            return base._answer(200, "[]", js)
        server = {
            "name": "Plex",
            "clientIdentifier": "e2e",
            "provides": "server",
            "productVersion": "1.41.0.0",
            "owned": True,
            "accessToken": PLEX_TOKEN,
            "connections": [
                {"uri": "https://remote.plex.test:32400", "local": False, "relay": False},
                {"uri": "http://plex.test:32400", "local": True, "relay": False},
            ],
        }
        found = states_setup.two_servers(server) if world.plex_tv == "two_servers" else [server]
        return base._answer(200, json.dumps(found), js)
    return base._answer(404, "{}", js)


def _json_line(value: object) -> str:
    return json.dumps(value) + "\n"


def _install_fakes(log: Path) -> None:
    from mediaman.domain.engine.migrate import arr_read
    from mediaman.domain.library.metadata import _plex_session, plex_stream
    from mediaman.platform.http.client import _core

    imports = {"lib-sonarr.test:8989": "sonarr", "lib-radarr.test:7878": "radarr"}

    def dispatch(
        _caller: object,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json: object = None,
        **_kwargs: object,
    ) -> requests.Response:
        parts = urlsplit(url)
        query = parse_qs(parts.query)
        for key, value in (params or {}).items():
            query[key] = [str(value)]
        if (parts.netloc == "plex.test:32400" and "plex" in world.down) or (
            parts.netloc == "nzbget.test:6789" and "nzbget" in world.down
        ):
            raise requests.ConnectionError(f"e2e: {parts.netloc} does not answer")
        if parts.netloc == "plex.test:32400" and world.plex_disks is not None:
            # Its libraries' listings stay the stand-in's own.
            ours = parts.path.startswith(("/services/browse", "/library/sections", "/:/prefs"))
            if method != "GET" or (ours and not parts.path.endswith("/all")):
                return world.plex_disks.dispatch(  # type: ignore[no-any-return]
                    None,
                    method,
                    url.replace(f"{parts.scheme}://{parts.netloc}", fake_plex.SERVER, 1),
                    headers=_kwargs.get("headers"),
                    params=params,
                )
        if parts.netloc == "plex.test:32400" and method == "GET":
            if parts.path == "/transcode/sessions":
                body = '{"MediaContainer": {"size": 0}}'
                return base._answer(200, body, "application/json")
            return _plex(parts.path, query)
        if parts.netloc == "plex.tv":
            return _plex_tv(method, parts.path)
        if parts.hostname == "remote.plex.test":
            raise requests.ConnectionError("e2e: the remote address does not answer")
        if parts.netloc == "nzbget.test:6789" and world.nzbget_disks is not None:
            return world.nzbget_disks.answer(  # type: ignore[no-any-return]
                method, url, json=json, **_kwargs
            )
        if parts.netloc == "nzbget.test:6789" and parts.path == "/jsonrpc":
            return _nzbget(json.get("method") if isinstance(json, dict) else None)
        if parts.hostname == "indexer.test":
            body = _CAPS if query.get("t") == ["caps"] else _NOTHING_FOUND
            return base._answer(200, body, "application/xml")
        if parts.netloc in imports and method == "GET":
            return _import_arr(imports[parts.netloc], parts.path, query)
        if parts.hostname == "image.tmdb.org" and world.state in states_household.STATES:
            # Drawn as the library's posters are, not the noise of the other states.
            name = parts.path.rsplit("/", 1)[1]
            return base._answer(200, _picture(f"/{name}", 342, 513), "image/jpeg")
        if parts.hostname == "image.tmdb.org":
            return base._answer(200, base._jpeg(342, 513), "image/jpeg")
        if parts.hostname == "api.themoviedb.org":
            return base._answer(*tmdb.answer(parts.path, query), "application/json")
        if parts.hostname in ("api.mailgun.net", "api.eu.mailgun.net") and method == "POST":
            sent = {k: _kwargs["data"][k] for k in ("to", "subject", "html")}  # type: ignore[index]
            with base._escaped_lock, (log.parent / "mail.jsonl").open("a") as out:
                # The parameter ``json`` hides the module here.
                out.write(_json_line(sent))
            return base._answer(200, '{"id": "<e2e>"}', "application/json")
        if parts.hostname in ("api.mailgun.net", "api.eu.mailgun.net"):
            # Settings' check that mail can be sent.
            return base._answer(200, "{}", "application/json")
        line = base._escape_line(f"{method} {url}", log)
        with base._escaped_lock, log.open("a") as out:
            out.write(f"{line}\n")
        raise requests.ConnectionError(f"e2e: no fake answers {url}")

    class StreamSession:
        def request(
            self, method: str, url: str, *, params: dict[str, Any] | None = None, **_kwargs: object
        ) -> requests.Response:
            return _transcode(url, params or {}) or dispatch(None, method, url, params=params)

        def close(self) -> None:
            pass

    make_manager = plex_stream.init_stream_manager

    def init_stream_manager(credentials: Any, **kwargs: Any) -> Any:
        manager = make_manager(credentials, **kwargs)
        manager._session = StreamSession()  # type: ignore[assignment]
        return manager

    def plex_request(_session: object, method: str, url: str, **kwargs: Any) -> requests.Response:
        return dispatch(None, method, url, params=kwargs.get("params"))

    class ArrSession:
        """What the migration's reader uses in place of a ``requests`` session."""

        def __init__(self) -> None:
            self.headers: dict[str, str] = {}

        def get(self, url: str, *, params: Any = None, **_kwargs: object) -> requests.Response:
            prepared = requests.Request("GET", url, params=params).prepare()
            return dispatch(None, "GET", str(prepared.url))

    make_reader = arr_read.ArrReader.__init__

    def init_reader(self: Any, label: str, base_url: str, api_key: str, **kwargs: Any) -> None:
        kwargs.setdefault("session", ArrSession())
        make_reader(self, label, base_url, api_key, **kwargs)

    arr_read.ArrReader.__init__ = init_reader  # type: ignore[method-assign]
    _core._dispatch = dispatch  # type: ignore[attr-defined,assignment]
    plex_stream.init_stream_manager = init_stream_manager
    # plexapi, behind Settings' Plex check and its list of libraries, has a session of its own.
    _plex_session._SafePlexSession.request = plex_request  # type: ignore[method-assign,assignment]


def _people(conn: sqlite3.Connection) -> dict[str, dict[str, str]]:
    from mediaman.domain.auth.password_hash import create_user
    from mediaman.domain.auth.session_store import create_session

    people = {}
    for name, role in ROLES.items():
        create_user(conn, name, PASSWORDS[name], role=role)
        people[name] = {
            "role": role,
            "password": PASSWORDS[name],
            "token": create_session(conn, name),
        }
    conn.commit()
    return people


def _routes(app: FastAPI, db_path: str, secret_key: str) -> None:
    from fastapi import HTTPException
    from fastapi.responses import JSONResponse, PlainTextResponse, Response

    from mediaman.domain.mail.links import stop_url
    from mediaman.platform.crypto import generate_download_token
    from mediaman.platform.db import open_thread_connection
    from mediaman.web.routes import downloads_strip

    def run(do: Callable[[sqlite3.Connection], dict[str, Any]]) -> Response:
        with _control:
            try:
                with contextlib.closing(open_thread_connection(db_path)) as conn:
                    did = do(conn)
                    _forget(app)
                    # Made now, so the first page after a switch does not wait while it is made.
                    downloads_strip.current(conn, secret_key)
                    return JSONResponse({"state": world.state, **did})
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            except Exception:
                # The test that asked shows this; CI does not keep the app's log.
                return PlainTextResponse(traceback.format_exc(), status_code=500)

    def state(name: str, play: bool = False) -> Response:
        from mediaman.domain.library.catalog import clear_library_index
        from mediaman.domain.library.metadata.plex_stream import get_stream_manager

        def go(conn: sqlite3.Connection) -> dict[str, Any]:
            if name in states.FRESH:
                raise ValueError(f"{name} is set only at start")
            _finish_requests()
            _finish_portraits()
            _finish_setup()
            # A film a page was closed on counts as playing for minutes, so it could not be evicted.
            get_stream_manager().stop_all()
            states.apply(conn, world, name, secret_key)
            _hovers.clear()
            _streams_refused.clear()
            _seed_posters(conn, db_path)
            clear_library_index()
            return {}

        answer = run(go)
        if play:
            threading.Thread(target=_play, args=(app, db_path), daemon=True).start()
        return answer

    def step() -> Response:
        return run(lambda conn: {"did": states.step(conn, world), "left": len(world.steps)})

    def download(title: str, stage: str, percent: int = 0, seasons: str = "") -> Response:
        from mediaman.domain.downloads import titles
        from mediaman.domain.library.catalog import clear_library_index

        def go(conn: sqlite3.Connection) -> dict[str, Any]:
            asked = [int(n) for n in seasons.split(",")] if seasons else None
            states.download(conn, world, title, stage, percent, asked)
            # Watch opens a title only by a number, as Plex's keys are.
            for (key,) in conn.execute(
                "SELECT id FROM media_items WHERE id LIKE 'back-%'"
            ).fetchall():
                number = str(_BACK_KEYS + int(key.removeprefix("back-")))
                with conn:
                    conn.execute(
                        "UPDATE media_items SET id = ?, plex_rating_key = ? WHERE id = ?",
                        (number, number, key),
                    )
            # The library is read from the database directly here, as no scan has run.
            clear_library_index()
            # A title's `now` goes by the queue as built a moment ago, which this has moved.
            titles.forget_built()
            return {}

        return run(go)

    def hovers() -> JSONResponse:
        return JSONResponse(list(_hovers.values()))  # not through run(), which forgets caches

    def refuse_streams() -> JSONResponse:
        _streams_refused.set()
        return JSONResponse({})

    app.add_api_route("/_watch/hovers", hovers, methods=["GET"])
    app.add_api_route("/_watch/refuse_streams", refuse_streams, methods=["GET"])
    app.add_api_route("/_watch/state/{name}", state, methods=["GET"])
    app.add_api_route("/_watch/step", step, methods=["GET"])

    def stop_link(site: str, email: str, what: str) -> JSONResponse:
        return JSONResponse(stop_url(email, cast(Any, what), site, secret_key))

    app.add_api_route("/_watch/stop_link", stop_link, methods=["GET"])

    def show_link(title: str, tmdb_id: int) -> JSONResponse:
        token = generate_download_token(
            action="download",
            title=title,
            media_type="tv",
            tmdb_id=tmdb_id,
            recommendation_id=None,
            secret_key=secret_key,
        )
        return JSONResponse(f"/download/{token}")

    app.add_api_route("/_watch/show_link", show_link, methods=["GET"])

    def play(title: str = "", user: str = "bob") -> Response:
        def go(conn: sqlite3.Connection) -> dict[str, Any]:
            states.play(world, title, user)
            return {"playing": world.playing}

        return run(go)

    def plex_tv(mode: str) -> Response:
        def go(conn: sqlite3.Connection) -> dict[str, Any]:
            if mode not in ("approve", "no_server", "two_servers"):
                raise ValueError(f"no plex.tv mode {mode!r}")
            world.plex_tv = mode
            return {"plex_tv": mode}

        return run(go)

    def season(show: str) -> Response:
        """One more season of *show* in the library, as a scan would find it."""

        def go(conn: sqlite3.Connection) -> dict[str, Any]:
            found = conn.execute(
                "SELECT * FROM media_items WHERE show_title = ? ORDER BY season_number DESC",
                (show,),
            ).fetchone()
            row = dict(found)
            number = row["season_number"] + 1
            key = str(_BACK_KEYS + number)
            row.update(id=key, plex_rating_key=key, season_number=number, title=f"Season {number}")
            marks = ",".join("?" * len(row))
            with conn:
                conn.execute(
                    f"INSERT INTO media_items ({','.join(row)}) VALUES ({marks})",
                    list(row.values()),
                )
            return {"season": number}

        return run(go)

    held = threading.Event()

    def hold_reading() -> Response:
        """Hold the next reading of the disks until released, as a slow server's first one lasts."""
        from mediaman.web.routes.dashboard import _data as dashboard_data

        def go(conn: sqlite3.Connection) -> dict[str, Any]:
            real = dashboard_data.available
            held.clear()

            def late(*args: Any, **kwargs: Any) -> Any:
                dashboard_data.available = real
                held.wait(60)
                return real(*args, **kwargs)

            dashboard_data.available = late
            return {}

        return run(go)

    def release_reading() -> JSONResponse:
        held.set()  # not through run(), which would forget the reading under way
        return JSONResponse({})

    def later(minutes: int = 0) -> JSONResponse:
        world.later(minutes)
        return JSONResponse({"now": world.now().isoformat()})

    app.add_api_route("/_watch/later", later, methods=["GET"])
    app.add_api_route("/_watch/season", season, methods=["GET"])
    app.add_api_route("/_watch/hold_reading", hold_reading, methods=["GET"])
    app.add_api_route("/_watch/release_reading", release_reading, methods=["GET"])
    app.add_api_route("/_watch/plex_tv", plex_tv, methods=["GET"])
    app.add_api_route("/_watch/download", download, methods=["GET"])
    app.add_api_route("/_watch/play", play, methods=["GET"])


def _finish_requests() -> None:
    """Wait for each request the app is still answering, so one made of the state before, by a
    page since closed, cannot write into the next."""

    def answering() -> set[tuple[int, str]]:
        with base._escaped_lock:
            return {(key, what) for key, what in base._serving.items() if " /_watch/" not in what}

    earlier = answering()
    deadline = time.monotonic() + 30
    while left := earlier & answering():
        if time.monotonic() > deadline:
            named = ", ".join(sorted(what for _, what in left))
            raise RuntimeError(f"still being answered after 30 seconds: {named}")
        time.sleep(0.01)


_setting_up = threading.Lock()


def _finish_setup() -> None:
    """Stop running the disks' setup, and wait for the step under way."""
    world.ticking = False
    world.release.set()
    with _setting_up:
        pass


def _run_setup(db_path: str) -> None:
    """In the states that add a disk, take its setup on as the app's tick would, only often."""
    from mediaman.domain.disks import adding
    from mediaman.domain.engine.live.config import build_download_setup
    from mediaman.platform.db import open_thread_connection

    while True:
        time.sleep(0.3)
        with _setting_up:
            if not world.ticking:
                continue
            try:
                with contextlib.closing(open_thread_connection(db_path)) as conn:
                    setup = build_download_setup(conn, os.environ["MEDIAMAN_SECRET_KEY"])
                    client = None if setup is None else setup.client
                    adding.carry_on(conn, adding._plex(conn), client)
            except Exception:
                traceback.print_exc()


def _finish_portraits() -> None:
    """Wait for each taste portrait still being made, so one begun before a state is put in
    cannot be written over it."""
    for thread in threading.enumerate():
        if thread.name == "taste-portrait":
            thread.join(timeout=30)
            if thread.is_alive():
                raise RuntimeError("a taste portrait is still being made after 30 seconds")


def _forget(app: FastAPI) -> None:
    """Drop what the app holds of the state before, so the next page reads it as it now is."""
    from mediaman.domain.downloads import coming_up, strip, titles
    from mediaman.domain.engine import read_cache
    from mediaman.domain.media_actions.requests import _reset_download_dedup_for_tests
    from mediaman.platform.rate_limit import reset_all_limiters
    from mediaman.web.routes.dashboard import _data as dashboard_data
    from mediaman.web.routes.download.status import _reset_status_cache_for_tests

    _reset_status_cache_for_tests()
    _reset_download_dedup_for_tests()
    # What one test used up, sign-ins refused or a mail link's presses, is not the next one's.
    reset_all_limiters()
    strip.shared.clear()
    titles.forget_built()
    coming_up.forget()
    # What NZBGet said of itself in the state before.
    read_cache.forget_all()
    # Its last reading of Plex's sessions is kept for a while; the state's is read afresh.
    dashboard_data._sessions_read = None
    app.state.downloads_built = None
    app.state.storage_answer = None


def _play(app: FastAPI, db_path: str) -> None:
    """Take the state's timed steps one after another, as the real pass would."""
    import time

    from mediaman.platform.db import open_thread_connection

    playing = world.state
    while True:
        time.sleep(states.MAKING_ROOM_EVERY)
        with _control:
            if world.state != playing or not world.steps:
                return
            conn = open_thread_connection(db_path)
            try:
                states.step(conn, world)
            finally:
                conn.close()
            _forget(app)


def _hear_tvs() -> None:
    """Stand in for the TVs a state has answering: one not heard from for seconds is off."""
    from mediaman.domain.tv.players import get_players

    while True:
        for token in world.tvs_on:
            get_players().heard(token)
        time.sleep(2)


def _start_engine(app: FastAPI, _config: object) -> Callable[[], None]:
    """In place of the app's start of its engine: the state's stand-in is the one it runs."""
    from mediaman.domain.engine import current

    app.state.engine = world.engine
    current.publish(world.engine)
    return lambda: None


def _install_smtp() -> None:
    """The mail server at smtp.test answers; any other is checked as usual."""
    from mediaman.domain.mail.smtp import SmtpClient

    check = SmtpClient.check_reachable

    def check_reachable(self: SmtpClient) -> None:
        if self._host != "smtp.test":
            check(self)

    SmtpClient.check_reachable = check_reachable  # type: ignore[method-assign]


def _fix_setup_window(first: str) -> None:
    """Have the app open its setup window with a fixed code, then age or spend it as *first* says;
    the app opens the window as it starts, with no account."""
    from mediaman.domain.setup import code, guard

    code._new_code = lambda: states.SETUP_CODE
    open_window = guard.open_window

    def opened(port: int) -> None:
        open_window(port)
        if first == "fresh_closed":
            guard._opened_at -= guard.WINDOW_SECONDS + 60  # type: ignore[operator]
        elif first == "fresh_spent":
            for n in range(code.MAX_WRONG):
                code.check("00000000", f"10.0.{n // 250}.{n % 250 + 1}")

    guard.open_window = opened


def main() -> None:
    data_dir, port = Path(sys.argv[1]), int(sys.argv[2])
    first = sys.argv[3] if len(sys.argv) > 3 else "usual"
    _install_clock()
    secret_key = secrets.token_hex(32)
    os.environ.update(
        {
            "MEDIAMAN_SECRET_KEY": secret_key,
            "MEDIAMAN_DATA_DIR": str(data_dir),
            "MEDIAMAN_PORT": str(port),
            "MEDIAMAN_BIND_HOST": "127.0.0.1",
            "MEDIAMAN_ENGINE": "on",
            "MEDIAMAN_ALLOWED_HOSTS": "127.0.0.1,localhost",
            "MEDIAMAN_TRUSTED_PROXIES": base.TRUSTED_PEER,
            "MEDIAMAN_DELETE_ROOTS": f"{lib.MOVIES_DISK}:{lib.TV_DISK}:{states_admin.ANIME_DISK}",
            # Plain http: WebKit keeps no Secure cookie from it.
            "MEDIAMAN_FORCE_SECURE_COOKIES": "false",
        }
    )
    world.delete_roots = os.environ["MEDIAMAN_DELETE_ROOTS"]
    # Outside the data folder, which holds no media disk, and short to read on the page.
    keep = os.path.realpath(tempfile.mkdtemp(prefix="mm-", dir="/tmp"))
    world.disk_base = f"{keep}/disks"
    # uvicorn hands a SIGTERM on once it has shut down; left to itself it skips the clearing.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    escaped = data_dir / "escaped.log"
    escaped.touch()
    base.FAKE_HOSTS.update(NEW_HOSTS)
    base._guard_sockets(escaped)
    _install_fakes(escaped)
    _install_disks()
    _install_smtp()
    _install_portrait_answer()
    _install_chat_answer()
    _install_own_picks_answer()
    _install_key_checks()
    _install_search_answer()
    _install_local_address(port)

    from mediaman.platform.crypto import is_canary_valid
    from mediaman.platform.db import init_db

    db_path = str(data_dir / "mediaman.db")
    conn = init_db(db_path)
    assert is_canary_valid(conn, secret_key)
    people = {} if first in states.FRESH else _people(conn)
    states.apply(conn, world, first, secret_key)
    _seed_posters(conn, db_path)
    conn.close()
    (data_dir / "people.json").write_text(json.dumps(people))

    import uvicorn

    from mediaman import app as mediaman_app
    from mediaman.main import behind_proxies

    # No scans or jobs: the state is the library, and a scan would rewrite it.
    if first in states.FRESH:
        _fix_setup_window(first)
    mediaman_app.bootstrap_scheduling = lambda _app, _config: False  # type: ignore[attr-defined,assignment]
    mediaman_app.start_engine = _start_engine  # type: ignore[attr-defined,assignment]
    app = mediaman_app.create_app()
    app.add_middleware(base.ServingMarker)
    _routes(app, db_path, secret_key)
    threading.Thread(target=_hear_tvs, daemon=True).start()
    threading.Thread(target=_run_setup, args=(db_path,), daemon=True).start()
    try:
        uvicorn.run(
            behind_proxies(app, base.TRUSTED_PEER),
            host="127.0.0.1",
            port=port,
            log_level="warning",
            proxy_headers=False,
        )
    finally:
        states_disks.clear(keep)


if __name__ == "__main__":
    main()
