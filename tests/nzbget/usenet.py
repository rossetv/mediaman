"""A small Usenet for one NZBGet and one mediaman on this machine: a news server, a Newznab
indexer and TMDB, all of them holding only what a test puts there.
"""

from __future__ import annotations

import json
import random
import socketserver
import subprocess
import tempfile
import threading
import time
import zlib
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from functools import cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from xml.sax.saxutils import quoteattr

ARTICLE_BYTES = 20_000
#: What the indexer says each post holds beside its files. Those are small, to be quick, and mediaman
#: takes no release that is too small for how long it runs.
STATED_BYTES = 2 * 1024**3
API_KEY = "made-up-indexer-key"

_YENC = bytes((n + 42) % 256 for n in range(256))


@cache
def video(minutes: int, colour: str = "navy") -> bytes:
    """A Matroska video of that length: one small picture a second, so it weighs little."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder, "video.mkv")
        subprocess.run(
            [
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color={colour}:size=64x36:rate=1",
                "-t", str(minutes * 60), "-c:v", "libx264", "-preset", "ultrafast", str(path),
            ],
            check=True,
        )  # fmt: skip
        return path.read_bytes()


def larger(film: bytes, by: int) -> bytes:
    """*film* with that many bytes after it, which a reader of Matroska passes over."""
    return film + b"\xec" + (by | 1 << 56).to_bytes(8, "big") + random.Random(by).randbytes(by)


def packed(files: dict[str, bytes]) -> bytes:
    """*files* in one 7z archive, for NZBGet to unpack."""
    with tempfile.TemporaryDirectory() as folder:
        for name, content in files.items():
            Path(folder, name).write_bytes(content)
        subprocess.run(
            ["7z", "a", "-mx0", "-bso0", "-bsp0", "release.7z", *files], cwd=folder, check=True
        )
        return Path(folder, "release.7z").read_bytes()


def with_repair_files(name: str, content: bytes) -> dict[str, bytes]:
    """The file and its par2 files, of which NZBGet fetches the larger ones only at need."""
    with tempfile.TemporaryDirectory() as folder:
        Path(folder, name).write_bytes(content)
        subprocess.run(
            ["par2", "create", "-q", "-q", "-r30", "-n3", "-s20000", f"{name}.par2", name],
            cwd=folder, check=True, stdout=subprocess.DEVNULL,
        )  # fmt: skip
        return {p.name: p.read_bytes() for p in sorted(Path(folder).iterdir())}


@dataclass
class Post:
    """One release on the news server and at the indexer."""

    name: str
    #: What it is found by: ``imdbid`` or ``tvdbid``, and for a show its ``season``.
    ids: dict[str, str]
    files: dict[str, bytes]
    #: Seconds the news server takes over each article; changed while it downloads, it counts
    #: from the next one.
    slow: float = 0.0
    #: Every so many articles, one is not there: 1 for none at all.
    missing_every: int = 0
    posted: datetime = field(default_factory=lambda: datetime.now(UTC) - timedelta(days=2))

    def bytes(self) -> int:
        """The size the indexer gives."""
        return STATED_BYTES + sum(map(len, self.files.values()))


class Usenet:
    """What is posted, and the servers that serve it."""

    def __init__(self) -> None:
        self.posts: dict[int, Post] = {}
        self.titles: dict[str, dict[str, object]] = {}
        #: How often the indexer was asked for the NZB of each release.
        self.fetched: Counter[str] = Counter()
        self._news = _NewsServer(("127.0.0.1", 0), _News)
        self._web = ThreadingHTTPServer(("127.0.0.1", 0), _Web)
        for server in (self._news, self._web):
            server.usenet = self  # type: ignore[union-attr]
            threading.Thread(target=server.serve_forever, daemon=True).start()
        self.news_port: int = self._news.server_address[1]
        self.url = f"http://127.0.0.1:{self._web.server_address[1]}"

    def close(self) -> None:
        for server in (self._news, self._web):
            server.shutdown()
            server.server_close()

    def post(self, post: Post) -> Post:
        self.posts[len(self.posts) + 1] = post
        return post

    def take_down(self, post: Post) -> None:
        """Have the indexer list it no more; what is on its way still downloads."""
        self.posts = {(-n if p is post and n > 0 else n): p for n, p in self.posts.items()}

    def film(self, tmdb_id: int, title: str, year: int, minutes: int) -> dict[str, str]:
        """Have TMDB hold a film; what its releases are found by."""
        imdb = f"tt{tmdb_id:07d}"
        out = {"type": 4, "release_date": f"{year}-06-01T00:00:00.000Z"}
        self.titles[f"/3/movie/{tmdb_id}"] = {
            "id": tmdb_id, "title": title, "original_title": title, "original_language": "en",
            "release_date": f"{year}-01-01", "runtime": minutes, "imdb_id": imdb,
            "release_dates": {"results": [{"iso_3166_1": "GB", "release_dates": [out]}]},
            "alternative_titles": {"titles": []},
        }  # fmt: skip
        return {"imdbid": imdb}

    def show(
        self, tmdb_id: int, title: str, year: int, minutes: int, seasons: dict[int, int]
    ) -> dict[str, str]:
        """Have TMDB hold a show with so many episodes in each season; what it is found by."""
        self.titles[f"/3/tv/{tmdb_id}"] = {
            "id": tmdb_id, "name": title, "original_name": title, "original_language": "en",
            "first_air_date": f"{year}-01-01", "episode_run_time": [minutes], "status": "Ended",
            "external_ids": {"tvdb_id": tmdb_id, "imdb_id": None},
            "alternative_titles": {"results": []},
            "seasons": [{"season_number": s, "episode_count": n} for s, n in seasons.items()],
            **{
                f"season/{s}": {
                    "season_number": s,
                    "episodes": [
                        {
                            "id": tmdb_id * 10_000 + s * 100 + e, "episode_number": e,
                            "season_number": s, "name": f"Part {e}", "runtime": minutes,
                            "air_date": f"{year}-{s:02d}-{e:02d}",
                        }
                        for e in range(1, n + 1)
                    ],
                }
                for s, n in seasons.items()
            },
        }  # fmt: skip
        return {"tvdbid": str(tmdb_id)}


def _parts(content: bytes) -> int:
    return -(-len(content) // ARTICLE_BYTES)


def nzb(number: int, post: Post) -> bytes:
    files = "".join(
        f'<file poster="nobody" date="{int(post.posted.timestamp())}" subject='
        + quoteattr(f'[{f}/{len(post.files)}] - "{name}" yEnc (1/{_parts(content)})')
        + "><groups><group>alt.test</group></groups><segments>"
        + "".join(
            f'<segment bytes="{ARTICLE_BYTES}" number="{part}">{part}.{f}.{number}@made-up</segment>'
            for part in range(1, _parts(content) + 1)
        )
        + "</segments></file>"
        for f, (name, content) in enumerate(post.files.items(), start=1)
    )
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<nzb xmlns="http://www.newzbin.com/DTD/2003/nzb">{files}</nzb>'
    ).encode()


def _article(post: Post, f: int, part: int) -> bytes:
    """The body of an article: one part of the post's *f*-th file, yEnc encoded."""
    name, content = list(post.files.items())[f - 1]
    begin = (part - 1) * ARTICLE_BYTES
    piece = content[begin : begin + ARTICLE_BYTES]
    encoded = piece.translate(_YENC)
    for raw, escaped in ((b"=", b"=}"), (b"\0", b"=@"), (b"\n", b"=J"), (b"\r", b"=M")):
        encoded = encoded.replace(raw, escaped)
    lines, at = [], 0
    while at < len(encoded):
        end = at + 128
        end += encoded[end - 1 : end] == b"="  # an escaped byte stays on one line
        line = encoded[at:end]
        lines.append(b"." + line if line.startswith(b".") else line)
        at = end
    head = b"=ybegin part=%d total=%d line=128 size=%d name=%s\r\n=ypart begin=%d end=%d" % (
        part, _parts(content), len(content), name.encode(), begin + 1, begin + len(piece),
    )  # fmt: skip
    tail = b"=yend size=%d part=%d pcrc32=%08x" % (len(piece), part, zlib.crc32(piece))
    return b"\r\n".join((head, *lines, tail))


class _NewsServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


class _News(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        self.wfile.write(b"200 ready\r\n")
        for raw in self.rfile:
            command, _, rest = raw.strip().partition(b" ")
            command = command.upper()
            if command == b"AUTHINFO":
                more = rest.upper().startswith(b"USER")
                self.wfile.write(b"381 more\r\n" if more else b"281 in\r\n")
            elif command == b"GROUP":
                self.wfile.write(b"211 1 1 1 alt.test\r\n")
            elif command in (b"BODY", b"ARTICLE"):
                self.wfile.write(self._answer(command, rest))
            elif command == b"QUIT":
                self.wfile.write(b"205 bye\r\n")
                return
            else:
                self.wfile.write(b"500 unknown\r\n")

    def _answer(self, command: bytes, message_id: bytes) -> bytes:
        numbers = message_id.strip(b"<>").split(b"@")[0].split(b".")
        posts = self.server.usenet.posts  # type: ignore[attr-defined]
        part, f, number = map(int, numbers)
        post = posts.get(number) or posts[-number]
        time.sleep(post.slow)
        if post.missing_every and part % post.missing_every == 0:
            return b"430 no such article\r\n"
        head = b"222 0 %s\r\n" % message_id
        if command == b"ARTICLE":
            head = b"220 0 %s\r\nMessage-ID: %s\r\n\r\n" % (message_id, message_id)
        return head + _article(post, f, part) + b"\r\n.\r\n"


class _Web(BaseHTTPRequestHandler):
    """The indexer at /api and TMDB at /3."""

    def do_GET(self) -> None:
        usenet: Usenet = self.server.usenet  # type: ignore[attr-defined]
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path != "/api":
            found = usenet.titles.get(url.path)
            self._send(200 if found else 404, json.dumps(found or {}).encode(), "application/json")
        elif query["t"] == "caps":
            self._send(200, _CAPS)
        elif query["t"] == "get":
            number = int(query["id"])
            if number not in usenet.posts:
                self._send(200, b'<error code="300" description="No such item"/>')
                return
            usenet.fetched[usenet.posts[number].name] += 1
            self._send(200, nzb(number, usenet.posts[number]))
        else:
            self._send(200, _feed(usenet, query))

    def _send(self, status: int, body: bytes, kind: str = "application/xml") -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        pass


_CAPS = b"""<caps><searching><search available="yes" supportedParams="q"/>
<tv-search available="yes" supportedParams="q,season,ep,tvdbid"/>
<movie-search available="yes" supportedParams="q,imdbid"/></searching>
<categories><category id="2000" name="Movies"/><category id="5000" name="TV"/></categories></caps>"""


def _feed(usenet: Usenet, query: dict[str, str]) -> bytes:
    """What was posted for the ids or with the words of *query*, or, asked for nothing, all of it."""
    items = []
    asked = {k: query[k].removeprefix("tt").lstrip("0") for k in ("imdbid", "tvdbid") if k in query}
    for number, post in sorted(usenet.posts.items(), reverse=True):
        own = {k: v.removeprefix("tt").lstrip("0") for k, v in post.ids.items()}
        by_season = "season" in query and post.ids.get("season", query["season"]) != query["season"]
        words = set(query.get("q", "").lower().split()) <= set(post.name.lower().split("."))
        if number < 0 or not words or not asked.items() <= own.items() or by_season:
            continue
        category = 5040 if "tvdbid" in post.ids else 2040
        attrs = {"category": category, "size": post.bytes(), **post.ids}
        link = quoteattr(f"{usenet.url}/api?t=get&id={number}&apikey={API_KEY}")
        items.append(
            f"<item><title>{post.name}</title><guid>made-up-{number}</guid>"
            f"<link>{link[1:-1]}</link><pubDate>{format_datetime(post.posted)}</pubDate>"
            f'<enclosure url={link} length="{post.bytes()}" type="application/x-nzb"/>'
            + "".join(f'<newznab:attr name="{k}" value="{v}"/>' for k, v in attrs.items())
            + "</item>"
        )
    if int(query.get("offset", 0)):
        items = []
    return (
        '<rss version="2.0" xmlns:newznab="http://www.newznab.com/DTD/2010/feeds/attributes/">'
        f'<channel><newznab:response offset="0" total="{len(items)}"/>{"".join(items)}'
        "</channel></rss>"
    ).encode()
