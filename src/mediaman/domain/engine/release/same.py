"""Whether two names are of one release, posted once or again."""

from __future__ import annotations

import re

from mediaman.domain.engine.release.parse_movie import GROUP_NOISE_RE

_WORD_BREAK = re.compile(r"[\W_]+")
_YEAR = re.compile(r"(19|20)\d\d")


def release_key(name: str, *, with_year: bool = False) -> tuple[str, ...]:
    """A release name as the words that tell one release from another, without what a poster adds
    after the group. Any difference left, such as the quality, HDR, the source, the edition, a
    language, a repack or the group, makes it another release: a second broken download costs less
    than a title that never arrives. A year counts only *with_year*, as one posting may carry it
    and the next not; where another title has the name, it may be all that tells the two apart."""
    said = GROUP_NOISE_RE.sub("", name.strip()).lower()
    # A name of signs only has no words: it is its own key.
    words = [w for w in _WORD_BREAK.split(said) if w] or [said]
    return tuple(
        word
        for word, after in zip(words, [*words[1:], ""], strict=True)
        # A year before a month is the date of a daily episode, which tells episodes apart.
        if with_year or not _YEAR.fullmatch(word) or (len(after) == 2 and after.isdigit())
    )
