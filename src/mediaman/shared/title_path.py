"""The readable address of a title on Watch: its name, then the number that decides.

``/show/severance-9530``, ``/show/severance-9530/season-2``, ``/movie/her-2013-412`` for
the library; ``/movie/dune-2021-tmdb438631`` and ``/show/<name>-tmdb<id>`` for a title
outside it. The page opens a title by the trailing number alone, so a wrong or missing
name still opens it. The page's own script builds the same slug.
"""

from __future__ import annotations

import re
import unicodedata

_SLUG_MAX = 60
_NOT_SLUG_RE = re.compile(r"[^a-z0-9]+")
# A ref as the page's cards and title sheets name a title.
_REF_RE = re.compile(
    r"(movie|show)-([0-9]{1,18})|tmdb-(movie|tv)-([0-9]{1,10})|(rec|pick)-([0-9]{1,10})"
)


def slugify(text: str) -> str:
    """*text* as lower-case ASCII words joined by ``-``, accents dropped, at most 60 long."""
    folded = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    slug = _NOT_SLUG_RE.sub("-", folded.lower()).strip("-")
    return slug[:_SLUG_MAX].rstrip("-")


def title_path(
    ref: str,
    title: str = "",
    *,
    year: int | None = None,
    season: int | None = None,
    kind: str = "movie",
) -> str:
    """The Watch address of the title *ref* ("movie-<key>", "show-<key>", "tmdb-movie-<id>",
    "tmdb-tv-<id>", "rec-<id>" or "pick-<id>"), on *season* for a show; "/" for any other ref.

    *kind* ("movie" or "show"/"tv") places a rec- or pick- ref, whose own name does not say.
    """
    match = _REF_RE.fullmatch(ref)
    if match is None:
        return "/"
    if match[1]:
        show, number = match[1] == "show", match[2]
    elif match[3]:
        show, number = match[3] == "tv", f"tmdb{match[4]}"
    else:
        show, number = kind in ("show", "tv"), f"{match[5]}{match[6]}"
    parts = [slugify(title)]
    if not show and year is not None and 1800 <= year <= 9999:
        parts.append(str(year))
    parts.append(number)
    path = ("/show/" if show else "/movie/") + "-".join(p for p in parts if p)
    if show and season is not None and 0 <= season <= 9999:
        path += f"/season-{season}"
    return path
