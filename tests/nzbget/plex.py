"""A Plex that remembers only the folders of its libraries: what is in them is the videos on disk
at each request."""

from __future__ import annotations

import base64
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import NamedTuple
from urllib.parse import parse_qs, unquote, urlsplit
from xml.sax.saxutils import quoteattr

from tests.nzbget.usenet import Usenet


class _File(NamedTuple):
    path: Path
    #: The title's id at TMDB, by which Plex keeps it here too.
    tmdb_id: int
    title: str
    year: int
    minutes: int
    #: Of an episode.
    season: int = 0
    number: int = 0


class Plex:
    def __init__(self, films: Path, tv: Path, usenet: Usenet) -> None:
        self.usenet = usenet
        #: The folders of each library, which mediaman may add to.
        self.folders: dict[int, list[Path]] = {1: [films], 2: [tv]}
        #: The ids at TMDB of the films someone is playing.
        self.watching: set[int] = set()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Answers)
        self._server.plex = self  # type: ignore[attr-defined]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def files(self, shows: bool) -> Iterator[_File]:
        kind, name, date = (
            ("tv", "name", "first_air_date") if shows else ("movie", "title", "release_date")
        )
        known = [t for at, t in self.usenet.titles.items() if at.startswith(f"/3/{kind}/")]
        held = [
            (path.relative_to(top).parts[0], path)
            for top in self.folders[2 if shows else 1]
            for path in top.glob("*/**/*.mkv")
        ]
        for folder, path in sorted(held, key=lambda found: found[1]):
            title = next((t for t in known if folder.startswith(f"{t[name]} (")), None)
            if title is None or ".mediaman-incoming" in path.parts:
                continue
            season = number = 0
            if shows:
                place = path.name.upper().partition("S0")[2]
                season, number = int(place[0]), int(place[2:4])
            minutes = title["episode_run_time"][0] if shows else title["runtime"]  # type: ignore[index]
            yield _File(
                path, title["id"], title[name], int(str(title[date])[:4]), minutes, season, number
            )  # type: ignore[arg-type]


def _node(tag: str, inside: str = "", **attributes: object) -> str:
    given = "".join(f" {name}={quoteattr(str(value))}" for name, value in attributes.items())
    return f"<{tag}{given}>{inside}</{tag}>"


def _video(file: _File, key: int, **more: object) -> str:
    try:
        held = file.path.stat()
    except FileNotFoundError:
        return ""
    stream = _node("Stream", id=1, streamType=1, codec="h264")
    part = _node("Part", stream, id=held.st_ino, file=file.path, size=held.st_size)
    inside = _node("Media", part, id=held.st_ino, videoResolution="1080", container="mkv")
    return _node(
        "Video", inside + _node("Guid", id=f"tmdb://{file.tmdb_id}"), ratingKey=key,
        duration=file.minutes * 60_000, addedAt=int(held.st_mtime), updatedAt=int(held.st_mtime),
        **more,
    )  # fmt: skip


def _show_key(file: _File) -> int:
    return file.tmdb_id


def _season_key(file: _File) -> int:
    return file.tmdb_id * 100 + file.season


def _episode_key(file: _File) -> int:
    return file.tmdb_id * 10_000 + file.season * 100 + file.number


class _Answers(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        url = urlsplit(self.path)
        found = self._found(url.path, parse_qs(url.query))
        body = (found or "").encode()
        self.send_response(404 if found is None else 200)
        self.send_header("Content-Type", "application/xml")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_PUT = do_POST = do_GET

    def log_message(self, *_args: object) -> None:
        pass

    def _found(self, path: str, query: dict[str, list[str]]) -> str | None:
        plex: Plex = self.server.plex  # type: ignore[attr-defined]
        parts = unquote(path).strip("/").split("/")
        if path.startswith("/services/browse/"):
            return self._browsed(base64.b64decode(unquote(path.partition("/browse/")[2])).decode())
        if path == "/:/prefs":
            return _node("MediaContainer", _node("Setting", id="autoEmptyTrash", value="0"))
        if path in ("/", "/identity", "/library"):
            return _node("MediaContainer", machineIdentifier="made-up", version="1.41.0.0")
        if parts[0] == "status":
            playing = [
                node for key, node in self._films(plex).items()
                if parts[1:] == ["sessions"] and key in plex.watching
            ]  # fmt: skip
            return _node(
                "MediaContainer", "".join(playing), size=len(playing), totalSize=len(playing)
            )
        if parts == ["library", "sections"]:
            return _node("MediaContainer", "".join(
                _node(
                    "Directory",
                    "".join(_node("Location", id=key * 100 + n, path=at) for n, at in enumerate(plex.folders[key])),
                    key=key, type=kind, title=name, agent="tv.plex.agents.made-up",
                )
                for key, kind, name in ((1, "movie", "Films"), (2, "show", "TV"))
            ))  # fmt: skip
        if self.command == "PUT" and parts[:2] == ["library", "sections"] and len(parts) == 3:
            plex.folders[int(parts[2])] = [Path(at) for at in query["location"]]
            return _node("MediaContainer")
        if parts[:2] == ["library", "sections"] and parts[3:] == ["all"]:
            nodes = self._listed(plex, parts[2], query.get("type", [""])[0])
            start = int(self.headers.get("X-Plex-Container-Start", 0))
            size = int(self.headers.get("X-Plex-Container-Size", len(nodes)))
            shown = "".join(nodes[start : start + size])
            return _node("MediaContainer", shown, totalSize=len(nodes), librarySectionID=parts[2])
        if parts[:2] == ["library", "sections"]:
            return _node("MediaContainer")
        if parts[:2] == ["library", "metadata"] and len(parts) in (3, 4):
            return self._kept(plex, parts[2].split(","), below=parts[3:])
        return None

    @staticmethod
    def _browsed(above: str) -> str | None:
        if not Path(above).is_dir():
            return None
        inside = (at for at in Path(above).iterdir() if at.is_dir())
        return _node("MediaContainer", "".join(_node("Path", path=at) for at in inside))

    @staticmethod
    def _films(plex: Plex) -> dict[int, str]:
        return {
            f.tmdb_id: _video(
                f, f.tmdb_id, type="movie", title=f.title, year=f.year, librarySectionID=1
            )
            for f in plex.files(shows=False)
        }

    @staticmethod
    def _shows(
        plex: Plex,
    ) -> tuple[dict[int, str], dict[int, tuple[int, str]], dict[int, tuple[int, int, str]]]:
        """The shows, the seasons with their show, and the episodes with their season and show."""
        shows, seasons, episodes = {}, {}, {}
        for f in plex.files(shows=True):
            show, season, own = _show_key(f), _season_key(f), _episode_key(f)
            guid = _node("Guid", id=f"tmdb://{f.tmdb_id}") + _node("Guid", id=f"tvdb://{f.tmdb_id}")
            shows[show] = _node(
                "Directory", guid, type="show", ratingKey=show, title=f.title, year=f.year,
                key=f"/library/metadata/{show}/children", librarySectionID=2, updatedAt=1700000000,
            )  # fmt: skip
            seasons[season] = show, _node(
                "Directory", type="season", ratingKey=season, parentRatingKey=show, index=f.season,
                title=f"Season {f.season}", parentTitle=f.title, librarySectionID=2,
                key=f"/library/metadata/{season}/children",
            )  # fmt: skip
            episodes[own] = season, show, _video(
                f, own, type="episode", title=f"Part {f.number}", index=f.number,
                parentIndex=f.season, parentRatingKey=season, grandparentRatingKey=show,
                grandparentTitle=f.title, librarySectionID=2,
            )  # fmt: skip
        return shows, seasons, episodes

    def _listed(self, plex: Plex, section: str, kind: str) -> list[str]:
        if section == "1":
            return list(self._films(plex).values())
        shows, seasons, episodes = self._shows(plex)
        if kind == "3":
            return [node for _, node in seasons.values()]
        return [node for *_, node in episodes.values()] if kind == "4" else list(shows.values())

    def _kept(self, plex: Plex, keys: list[str], below: list[str]) -> str | None:
        shows, seasons, episodes = self._shows(plex)
        wanted = {int(k) for k in keys if k.isdecimal()}
        if below == ["children"]:
            nodes = [node for show, node in seasons.values() if show in wanted]
            nodes += [node for season, _, node in episodes.values() if season in wanted]
        elif below == ["allLeaves"]:
            nodes = [node for _, show, node in episodes.values() if show in wanted]
        elif below:
            return None
        else:
            every = self._films(plex) | shows
            every |= {k: node for k, (_, node) in seasons.items()}
            every |= {k: node for k, (*_, node) in episodes.items()}
            nodes = [every[k] for k in wanted if every.get(k)]
        return _node("MediaContainer", "".join(nodes), size=len(nodes)) if nodes else None
