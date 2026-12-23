"""What plays on Plex now, and whether a Docker socket proxy answers. Read with GET alone."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element

import requests

from mediaman.domain.library.metadata.plex_watch import PlexWatch
from mediaman.platform.http import SafeHTTPClient, SafeHTTPError

_DOCKER_TIMEOUT: tuple[float, float] = (1.5, 2.5)
_DOCKER_MAX_BYTES = 1024 * 1024
_TEXT_MAX = 120


class DockerUnavailable(Exception):
    """The Docker proxy cannot be reached or sent something unreadable."""


def _text(value: str | None) -> str:
    return (value or "").strip()[:_TEXT_MAX]


@dataclass(frozen=True, slots=True)
class PlexSession:
    # Plex's keys of what plays: a movie or episode, its season and its show; "" where not given.
    rating_key: str = ""
    season_key: str = ""
    show_key: str = ""
    # What it is, "movie", "episode" or another of Plex's types, and what tells it from others:
    # its name, or its show's, the year it came out, where the episode is, and the path of the
    # file as Plex has it; empty or None where not given.
    media: str = ""
    name: str = ""
    year: int | None = None
    season: int | None = None
    number: int | None = None
    path: str = ""
    paused: bool = False


def _whole(node: Element, name: str) -> int | None:
    value = node.get(name) or ""
    return int(value) if value.isdecimal() else None


def _file_of(node: Element) -> str:
    """The path of the file a session plays: of several copies the one Plex marks."""
    copies = node.findall("Media")
    media = next((m for m in copies if m.get("selected") == "1"), copies[0] if copies else None)
    part = media.find("Part") if media is not None else None
    return (part.get("file") or "") if part is not None else ""


class PlexActivity(PlexWatch):
    """Raises PlexUnavailable when Plex does not answer."""

    def sessions(self) -> list[PlexSession]:
        """What is played now, on any player."""
        out: list[PlexSession] = []
        for node in self._xml("/status/sessions"):
            if node.tag not in ("Video", "Track"):
                continue
            player = node.find("Player")
            out.append(
                PlexSession(
                    rating_key=_text(node.get("ratingKey")),
                    season_key=_text(node.get("parentRatingKey")),
                    show_key=_text(node.get("grandparentRatingKey")),
                    media=_text(node.get("type")),
                    name=_text(node.get("grandparentTitle") or node.get("title")),
                    year=_whole(node, "year"),
                    season=_whole(node, "parentIndex"),
                    number=_whole(node, "index"),
                    path=_file_of(node),
                    paused=player is not None and player.get("state") == "paused",
                )
            )
        return out


def _base(url: str) -> str:
    """The proxy's address from its scheme, host, port and path alone, so nothing typed after
    them can move a request off the paths asked for."""
    parts = urlsplit(url.strip())
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    port = f":{parts.port}" if parts.port is not None else ""
    return f"{parts.scheme}://{host}{port}{parts.path.rstrip('/')}"


class DockerProxy:
    """A socket proxy that allows GET /containers/json."""

    def __init__(self, url: str) -> None:
        self._http = SafeHTTPClient(
            _base(url), default_timeout=_DOCKER_TIMEOUT, default_max_bytes=_DOCKER_MAX_BYTES
        )

    def check_reachable(self) -> None:
        """Raise DockerUnavailable unless the proxy lists the containers."""
        try:
            listed = self._http.get("/containers/json", retry=False).json()
        except (SafeHTTPError, requests.RequestException) as exc:
            raise DockerUnavailable("The Docker proxy could not be reached") from exc
        except (ValueError, RecursionError) as exc:
            raise DockerUnavailable("The Docker proxy sent something unreadable") from exc
        if not isinstance(listed, list):
            raise DockerUnavailable("The Docker proxy sent no list of containers")
