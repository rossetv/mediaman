"""What plays on Plex now. Read with GET alone."""

from __future__ import annotations

from dataclasses import dataclass
from xml.etree.ElementTree import Element

from mediaman.domain.library.metadata.plex_watch import PlexWatch

_TEXT_MAX = 120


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
