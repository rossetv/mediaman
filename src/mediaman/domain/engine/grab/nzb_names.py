"""Whether an NZB says beforehand that nobody could tell its videos apart.

Some packs are posted as bare video files under scrambled names. NZBGet names a single video after
its NZB, but the videos of a pack stay scrambled, or are renamed over each other, and a season's
worth is downloaded for nothing. Only the list of files is read, and only what is sure counts: a
name that may be a title, or an archive, which may hold anything, lets the NZB be sent.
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
_ONE_WORD = re.compile(r"[A-Za-z0-9-]{12,}")
#: "S01E02" or "1x02", also within a word, where no name is read.
_EPISODE = re.compile(r"s\d{1,2}e\d{1,3}|(?<!\d)\d{1,2}x\d{2}(?!\d)", re.IGNORECASE)
_HEX = re.compile(r"[0-9a-f-]{16,}", re.IGNORECASE)
_LETTER_BY_DIGIT = re.compile(r"(?<=[a-z])(?=\d)|(?<=\d)(?=[a-z])", re.IGNORECASE)


def names_no_episode(nzb: bytes) -> bool:
    """Whether the files of *nzb*, a pack's, are two or more bare videos, samples left out, all
    under scrambled names that say nothing of their episodes."""
    names: set[str] = set()
    try:
        for name in _file_names(nzb):
            if _ARCHIVE.search(name):
                return False
            stem, extension = os.path.splitext(name)
            if extension.lower() not in VIDEO_EXTENSIONS or _SAMPLE_FILE.search(name):
                continue
            if not _ONE_WORD.fullmatch(stem) or _EPISODE.search(stem):
                return False
            names.add(stem)
    except (ET.ParseError, DefusedXmlException, ValueError) as exc:
        logger.info("the file list of an NZB was not read: %s", type(exc).__name__)
        return False
    # All are of one make, so those that show it speak for the rest.
    return len(names) > 1 and 2 * sum(map(_is_scrambled, names)) >= len(names)


def _is_scrambled(word: str) -> bool:
    """Whether *word* can be no title: a hash, or letters and digits mixed all through."""
    return bool(_HEX.fullmatch(word)) or len(_LETTER_BY_DIGIT.findall(word)) >= 3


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
