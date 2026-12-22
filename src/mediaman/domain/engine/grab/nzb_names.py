"""Whether an NZB says beforehand that nobody could tell its videos apart.

Some packs are posted as bare video files under scrambled names. NZBGet names a single video after
its NZB, but the videos of a pack stay scrambled, or are renamed over each other, and a season's
worth is downloaded for nothing. Only the list of files is read, and only what is sure counts: a
name that may be a title or cannot be read, an archive, which may hold anything, or a par2 file, by
which NZBGet can give the videos their own names back, lets the NZB be sent.
"""

from __future__ import annotations

import html
import os
import re
from collections.abc import Iterator

from mediaman.domain.engine.importing.select import _ARCHIVE, _SAMPLE_FILE, VIDEO_EXTENSIONS

#: A file's opening tag, up to the next one. No XML parser reads the list: one keeps every element
#: or, if not, every name of one it met, many times the size of an NZB made of such, while an honest
#: pack's may be as large as any that is fetched.
_FILE = re.compile(rb"<(?:\w+:)?file(?=[\s>/])([^<]{0,65536})", re.IGNORECASE)
_SUBJECT = re.compile(rb"""\ssubject\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_END = re.compile(rb"</(?:\w+:)?nzb\s*>\s*\Z")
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
    if b"<!ENTITY" in nzb or not _END.search(nzb[-256:]):
        return False  # cut short, or its names may stand for others
    names: set[str] = set()
    for name in _file_names(nzb):
        if not name or _ARCHIVE.search(name) or name.lower().endswith(".par2"):
            return False
        stem, extension = os.path.splitext(name)
        if extension.lower() not in VIDEO_EXTENSIONS or _SAMPLE_FILE.search(name):
            continue
        if not _is_scrambled(stem):
            return False
        if len(names) < 2:
            names.add(stem)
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
    """The name each file of *nzb* gives itself, one at a time; empty where it cannot be told."""
    for tag in _FILE.finditer(nzb):
        subject = _SUBJECT.search(tag[1])
        text = (subject[1] or subject[2] or b"") if subject else b""
        found = _QUOTED.findall(html.unescape(text.decode(errors="replace")))
        yield found[0].strip() if len(found) == 1 else ""
