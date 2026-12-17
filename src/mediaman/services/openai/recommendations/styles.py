"""The styles of a person's taste portrait as they can steer them: each found by a key that
holds across portraits, shown by anchor titles as TMDB knows them, and the More of or Less of
the person chose for it.

A choice is kept with the style's name and anchors, so it outlives a portrait that drops the
style. Every read and write names the one person it is for.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

import requests

from mediaman.services.infra import SafeHTTPError
from mediaman.services.openai.recommendations.enrich import _exact_result
from mediaman.services.watch_catalog import tmdb_image_url

if TYPE_CHECKING:
    from mediaman.services.media_meta.tmdb import TmdbClient

logger = logging.getLogger(__name__)

KEY_MAX = 40
KEY_PATTERN = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"
#: The poster size a style's anchors are drawn at.
POSTER_SIZE = "w185"
_KINDS = ("movie", "tv")
_TITLE_MAX = 200


@dataclass(frozen=True, slots=True)
class Anchor:
    """A title that shows a style, as TMDB knows it."""

    title: str
    tmdb_id: int
    media_type: str
    poster_path: str | None = None

    def as_json(self) -> dict[str, object]:
        return {
            "title": self.title,
            "tmdb_id": self.tmdb_id,
            "media_type": self.media_type,
            "poster_path": self.poster_path,
        }

    def shown(self) -> dict[str, object]:
        """As the page draws it: its title and the app's own address of its poster."""
        return {"title": self.title, "poster": tmdb_image_url(self.poster_path, POSTER_SIZE)}


def is_key(text: object) -> bool:
    return isinstance(text, str) and len(text) <= KEY_MAX and bool(re.match(KEY_PATTERN, text))


def slug(text: str) -> str:
    """*text* as a key: plain lower-case letters and digits joined by hyphens; "style" when
    none of it is."""
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:KEY_MAX].strip("-") or "style"


def read_anchors(raw: object) -> tuple[Anchor, ...]:
    """The anchors kept as JSON, without any that is not one."""
    found: list[Anchor] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, Mapping):
            continue
        title, tmdb_id, kind = item.get("title"), item.get("tmdb_id"), item.get("media_type")
        poster = item.get("poster_path")
        if (
            isinstance(title, str)
            and 0 < len(title) <= _TITLE_MAX
            and isinstance(tmdb_id, int)
            and not isinstance(tmdb_id, bool)
            and kind in _KINDS
        ):
            found.append(
                Anchor(title, tmdb_id, str(kind), poster if isinstance(poster, str) else None)
            )
    return tuple(found)


def resolve_anchors(
    client: TmdbClient | None,
    titles: Iterable[str],
    *,
    known: Mapping[str, tuple[str, int]],
    earlier: Mapping[str, Anchor],
    missed: set[str],
    expired: Callable[[], bool] = lambda: False,
    empty: set[str] | None = None,
) -> tuple[Anchor, ...]:
    """Each of *titles* as TMDB knows it; one TMDB does not know is left out. *known* gives,
    by case-folded title, the kind and id of a title the person played, which is fetched by
    its id and not searched for; *earlier* the anchors found before, which are not looked up
    again. *missed* holds the case-folded titles a search found no match for: those in it are
    not searched for, and each new one is added. Once *expired* says so, no more are looked
    up, and the ones left are not noted as missed. *empty*, when given, gets the case-folded
    titles TMDB answered with no film or show at all, or refused to search for with a client
    error other than a refused token, which asking again would not change; a search that failed
    otherwise is in neither."""
    found: list[Anchor] = []
    for title in titles:
        fold = title.casefold()
        if fold in earlier:
            found.append(earlier[fold])
            continue
        if client is None or fold in missed or expired():
            continue
        hint = known.get(fold)
        anchor = _by_id(client, title, hint) if hint else None
        if anchor is None:
            try:
                answer = client.search_multi_paged_or_raise(title)
            except (SafeHTTPError, requests.RequestException, ValueError) as exc:
                status = exc.status_code if isinstance(exc, SafeHTTPError) else None
                # The title itself stays out of the log: it is the person's own.
                logger.warning(
                    "Looking up a taste style's title in TMDB failed: %s",
                    status or type(exc).__name__,
                )
                # Slow down and a refused token (fixed in settings later) say nothing of the title.
                refused = (
                    status is not None and 400 <= status < 500 and status not in (401, 403, 429)
                )
                if refused and empty is not None:
                    empty.add(fold)
                continue  # TMDB failing says nothing of the title: it is looked up again
            results = [r for r in answer if r.get("media_type") in _KINDS]
            if not results and empty is not None:
                empty.add(fold)
            best = next(
                (r for r in results if hint and (r.get("media_type"), r.get("id")) == hint), None
            ) or _exact_result(results, title, None)  # type: ignore[arg-type]
            tmdb_id = best.get("id") if best else None
            if best is None or not isinstance(tmdb_id, int):
                # Only a search that found other titles is a miss to remember at once.
                if results:
                    missed.add(fold)
                continue
            poster = best.get("poster_path")
            anchor = Anchor(
                title,
                tmdb_id,
                str(best.get("media_type")),
                poster if isinstance(poster, str) else None,
            )
        found.append(anchor)
    return tuple(found)


def _by_id(client: TmdbClient, title: str, hint: tuple[str, int]) -> Anchor | None:
    """The title of kind and id *hint* as TMDB has it; None when TMDB does not answer."""
    kind, tmdb_id = hint
    details = client.details(kind, tmdb_id)
    if details is None:
        return None
    poster = details.get("poster_path")
    return Anchor(title, tmdb_id, kind, poster if isinstance(poster, str) else None)


# --- Choices -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Choice:
    """More of (1) or Less of (-1) a style, as the person chose it."""

    key: str
    name: str
    anchors: tuple[Anchor, ...]
    choice: int
    chosen_at: str


def read_choices(conn: sqlite3.Connection, user_id: int) -> list[Choice]:
    """The person's choices, the oldest first."""
    rows = conn.execute(
        "SELECT key, name, anchors, choice, chosen_at FROM user_style_choices"
        " WHERE user_id = ? ORDER BY chosen_at, key",
        (user_id,),
    ).fetchall()
    choices = []
    for r in rows:
        try:
            anchors = read_anchors(json.loads(r["anchors"]))
        except ValueError:
            anchors = ()
        choices.append(Choice(r["key"], r["name"], anchors, r["choice"], r["chosen_at"]))
    return choices


def set_choice(
    conn: sqlite3.Connection,
    user_id: int,
    key: str,
    name: str,
    anchors: Iterable[Anchor],
    choice: int,
    now: datetime,
) -> None:
    """Keep the person's *choice* of the style *key*; 0 clears it. No *anchors* leaves those
    kept before, as ones found since the style was read may be."""
    with conn:
        if choice == 0:
            conn.execute(
                "DELETE FROM user_style_choices WHERE user_id = ? AND key = ?", (user_id, key)
            )
            return
        conn.execute(
            "INSERT INTO user_style_choices (user_id, key, name, anchors, choice, chosen_at)"
            " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (user_id, key) DO UPDATE SET"
            " name = excluded.name, anchors = CASE WHEN excluded.anchors = '[]'"
            " THEN user_style_choices.anchors ELSE excluded.anchors END, choice = excluded.choice,"
            " chosen_at = excluded.chosen_at",
            (
                user_id,
                key,
                name,
                json.dumps([a.as_json() for a in anchors]),
                choice,
                now.isoformat(),
            ),
        )
