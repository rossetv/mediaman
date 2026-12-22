"""Whether an NZB says beforehand that nobody could tell its videos apart.

Some packs are posted as bare video files under scrambled names. NZBGet names a single video after
its NZB, but the videos of a pack stay scrambled, or are renamed over each other, and a season's
worth is downloaded for nothing. Only the list of files is read, and only what is sure counts: a
name that may be a title, an archive, which may hold anything, or a par2 file, by which NZBGet can
give the videos their own names back, lets the NZB be sent.
"""

from __future__ import annotations

import io
import logging
import os
import re
from collections.abc import Iterator

import defusedxml.ElementTree as ET
from defusedxml import DefusedXmlException

from mediaman.domain.engine.importing.select import _ARCHIVE, _SAMPLE_FILE, VIDEO_EXTENSIONS

logger = logging.getLogger(__name__)

_QUOTED = re.compile(r'"([^"]+)"')
#: A hash or an identifier. Digits alone may be a date and time.
_HEX = re.compile(
    r"(?=.*\d)(?=.*[a-f])(?:[0-9a-f]{16,}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})"
)
_RANDOM = re.compile(r"[A-Za-z0-9]{16,}")
#: What a name says of itself, also within a word: an episode, a part, a picture's height, a codec
#: or where it is from.
_SAYS = re.compile(
    r"s\d{1,2}e\d|(?<!\d)\d{1,2}x\d\d(?!\d)|e\d\d(?!\d)|(?:ep|episode|part|pt|disc|disk|cd|vol)\d"
    r"|\d{3,4}[pi](?![a-z])|[xh]26[45]|hevc|xvid|webdl|webrip|hdtv|bluray|dvd|remux|(?:19|20)\d\d",
    re.IGNORECASE,
)
#: So many letters written as words are.
_WORD = re.compile(r"[A-Z]?[a-z]{6,}|[A-Z]{7,}")
_LETTER_BY_DIGIT = re.compile(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])")
_CASE_CHANGE = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[a-z])")


def names_no_episode(nzb: bytes) -> bool:
    """Whether the files of *nzb*, a pack's, are two or more bare videos, samples left out, all
    under scrambled names that say nothing of their episodes."""
    names: set[str] = set()
    try:
        for name in _file_names(nzb):
            if _ARCHIVE.search(name) or name.lower().endswith(".par2"):
                return False
            stem, extension = os.path.splitext(name)
            if extension.lower() not in VIDEO_EXTENSIONS or _SAMPLE_FILE.search(name):
                continue
            if not _is_scrambled(stem):
                return False
            names.add(stem)
    except (ET.ParseError, DefusedXmlException, ValueError) as exc:
        logger.info("the file list of an NZB was not read: %s", type(exc).__name__)
        return False
    return len(names) > 1


def _is_scrambled(stem: str) -> bool:
    """Whether *stem* can only be made up: a hash, or a long row of letters and digits that says
    nothing and changes from one kind of character to another far more often than words do."""
    if _HEX.fullmatch(stem.lower()):
        return True
    if not _RANDOM.fullmatch(stem) or _SAYS.search(stem) or _WORD.search(stem):
        return False
    digits, cases = len(_LETTER_BY_DIGIT.findall(stem)), len(_CASE_CHANGE.findall(stem))
    often = 0.45 if cases else 0.3
    return digits >= 4 and digits + cases >= often * (len(stem) - 1)


def _file_names(nzb: bytes) -> Iterator[str]:
    """The name each file of *nzb* gives itself, one at a time; one that gives none is left out."""
    root = None
    for event, element in ET.iterparse(io.BytesIO(nzb), events=("start", "end")):
        if root is None:
            root = element
        if not element.tag.endswith("file"):
            continue
        if event == "start":
            if found := _QUOTED.search(element.get("subject") or ""):
                yield found[1].strip()
        else:
            root.clear()  # its segments, of which a pack has tens of thousands
