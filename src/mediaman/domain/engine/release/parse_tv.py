"""Parse a series release name into title, season(s), episode(s) and release group.

Adapted from Sonarr (https://github.com/Sonarr/Sonarr), Copyright (c) Team
Sonarr, GPL-3.0: the series regexes of ``Parser/Parser.cs``, the hashed-name
rejection list, the title normaliser and the release-group rules of
``Parser/ReleaseGroupParser.cs``. The patterns were rewritten for Python's
``re`` (no repeated group names or variable-width lookbehind, so a chain of
episodes is captured as one group and split afterwards); the air date of a daily
show is read by ``air_date``.

Pure and self-contained: no I/O. A name that matches nothing, or that looks
like an obfuscated hash, comes back with ``unparsed=True`` so the caller can
fall back to the folder name.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from typing import NamedTuple

from mediaman.domain.engine.release.air_date import (
    AIR_DATE,
    holds_a_date,
    is_a_range,
    read_air_date,
)
from mediaman.domain.engine.release.entities import unescape_entities
from mediaman.domain.engine.release.language import (
    is_release_word,
    names_a_language,
    reads_as_title_word,
)
from mediaman.domain.engine.release.parse_movie import GROUP_NOISE_RE, LATIN_SPELT
from mediaman.domain.engine.release.quality_parse import is_release_tag, join_tags

__all__ = ["BESIDE", "ParsedSeries", "holds_a_written_date", "normalize_title", "parse_series"]


@dataclass(frozen=True, slots=True)
class ParsedSeries:
    """What a series release name says about itself."""

    title: str = ""
    normalized_title: str = ""
    year: int | None = None
    seasons: tuple[int, ...] = ()
    episodes: tuple[int, ...] = ()
    absolute_episodes: tuple[int, ...] = ()
    is_full_season: bool = False
    is_multi_season: bool = False
    is_special: bool = False
    #: A miniseries' "5of10" or "Part 5": the number, and the count where the name gives it.
    part: int | None = None
    parts: int | None = None
    #: The day it aired, for a name that gives it and no number.
    air_date: date | None = None
    release_group: str | None = None
    unparsed: bool = False
    #: The season was read from words the title keeps ("2nd Season"), which may be its name.
    season_from_title: bool = False
    #: What follows the season and episode numbers, or the air date, in the name.
    after: str = ""


class _Pattern(NamedTuple):
    regex: re.Pattern[str]
    anime: bool  # also reads special markers (OVA, NCOP...) in the rest of the name


_I = re.IGNORECASE

MAX_NAME_LENGTH = 512

# ---- shared fragments -------------------------------------------------------
_TITLE = r"(?P<title>.+?)"
_SEP = r"(?:[-_\W](?<![()\[!]))+"
_BR = r"^\[(?P<subgroup>[^\]]+?)\][-_. ]?"
_NUM = r"\d{2,4}(?:\.\d{1,2})?"
# Two numbers with a dash between; _is_range says whether the second ends a range.
_NUM_OR_RANGE = _NUM + r"(?:[-_. ]*[-~][-_. ]*\d{2,4}(?:\.\d{1,2})?(?![\dip]))?"
# In brackets straight after a season, these are a picture's height and never an episode.
_NOT_RESOLUTION = r"(?!(?:480|576|720|1080|2160)(?!\d))"
# The tags, not more of the title, follow.
_BEFORE_TAGS = r"(?=(?:v\d+)?[-_. ]*(?:[\[(]|$))"
# One episode number, then any more joined by "E", "-E", "-" (a range) or "x".
# A "-NN" continuation is not an episode when a letter follows ("-2HD", "-1x06").
# The last of a range of episodes ("EP01-EP10", "Ep01-12").
_TO_EPISODE = r"(?:-(?:Ep?[ ._]?)?\d{1,4}(?![\da-z]))?"
_EP_TAIL = r"(?:(?:-?[ex]\d{1,3}(?!\d)|[-_. ]e\d{1,3}(?!\d)|-\d{1,3}(?![\da-z])))*"
_SEASON_WORD = r"(?:S|Seasons?|Series|Saison|Stagione|Temporada)"
# Two or more seasons: "01-03", "S01.S02", "1.to.3", "1 and 2".
_SEASON_CHAIN = (
    r"\d{1,2}(?!\d)(?:(?:-S?|[-_. ]{1,3}S|[-_. ]{1,3}-[-_. ]{1,3}(?:S|Seasons?)[-_. ]?"
    r"|[-_. ]{0,3}(?:to|thru|through|and|&|\+)[-_. ]{0,3}(?:(?:S|Seasons?)[-_. ]?)?(?=\d{1,2}(?![a-z\d])))"
    r"\d{1,2}(?!\d))+"
)


def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, _I)


# ---- explicit season/episode markers ---------------------------------------
_EP_TOKEN = r"(?:e|[-_. ]e){1,2}\d{1,3}(?!\d)"
# A name that repeats the whole token: S01E05.S01E06, S01E05-S01E06, 1x05-1x06.
# The chain is captured whole and the episodes read out of it afterwards.
_REPEATED = (
    _Pattern(
        _rx(
            r"^"
            + _TITLE
            + _SEP
            + r"(?P<rep>S(?P<season>\d{1,4})(?!\d)(?:"
            + _EP_TOKEN
            + r")+(?:"
            + _SEP
            + r"S\d{1,4}(?!\d)(?:"
            + _EP_TOKEN
            + r")+)+)"
        ),
        False,
    ),
    _Pattern(
        _rx(
            r"^"
            + _TITLE
            + _SEP
            + r"(?P<rep>(?P<season>(?<!\d)\d{1,2})x{1,2}\d{1,3}(?!\d)(?:"
            + _SEP
            + r"\d{1,2}x{1,2}\d{1,3}(?!\d))+)"
        ),
        False,
    ),
)

_SXE = (
    _Pattern(
        _rx(  # S01E01, S01E01E02, S01E01-E03, S01E05-06, S01.E05, S01E05a
            r"^"
            + _TITLE
            + _SEP
            + r"S(?P<season>\d{1,4})(?!\d)(?:(?:[ex]|\W[ex]){1,2}|[ ._]+-[ ._]+e)"
            r"(?P<eps>\d{1,3}(?!\d)" + _EP_TAIL + r")[a-d]?(?:[-_. ]|$|[\[(])"
        ),
        False,
    ),
)

# Explicit season markers other than SxxExx; each also wins over a dash-number.
_EXPLICIT_S = (
    _Pattern(
        _rx(  # Title - [02x01], [02x01x02], [02x01-02]
            r"^"
            + _TITLE
            + _SEP
            + r"\[s?(?P<season>(?<!\d)\d{1,2})[ex](?P<eps>\d{2}(?:[-ex]{1,2}\d{2})*)\]"
        ),
        False,
    ),
    _Pattern(
        _rx(  # Title [S01E11E12], [S01E11-12]
            r"^" + _TITLE + r"[-._ ]+\[S(?P<season>(?<!\d)\d{1,2})(?!\d)"
            r"(?P<eps>(?:[E-]{1,2}\d{1,2}(?!\d))+)\]"
        ),
        False,
    ),
    _Pattern(
        _rx(  # Title (S01E11E12), (S01E11-12), (S1E1-3 of 12)
            r"^" + _TITLE + r"[-._ ]+\(S(?P<season>(?<!\d)\d{1,2})(?!\d)"
            r"(?P<eps>(?:[E-]{1,2}\d{1,2}(?!\d))+)(?:[._ ]+of[._ ]+[\dx]+)?\)"
        ),
        False,
    ),
    _Pattern(
        _rx(  # Title S01.05
            r"^" + _TITLE + _SEP + r"S(?P<season>(?<!\d)\d{2})\.(?P<eps>\d{2,3}(?!\d))(?:[-_. ]|$)"
        ),
        False,
    ),
    _Pattern(
        _rx(  # S1.Ep1, S01.Ep.01, S1-E1
            r"^" + _TITLE + r"(?:\W|_)+S(?P<season>(?<!\d)\d{1,2})(?!\d)(?:\W|_)?Ep?[ ._]?"
            r"(?P<eps>(?<!\d)\d{1,2}(?!\d)" + _TO_EPISODE + r")"
        ),
        False,
    ),
)

_EPISODE_IN_BRACKETS = (
    _Pattern(
        _rx(  # Title S2 [05]
            r"^" + _TITLE + r"[-_. ]+(?:S|Season[-_. ]?)(?P<season>\d{1,2})[-_. ]*"
            r"\[" + _NOT_RESOLUTION + r"(?P<abs>\d{2,3})(?:v\d+)?\]"
        ),
        True,
    ),
)

_EXPLICIT_X = (
    _Pattern(
        _rx(  # 1x05
            r"^"
            + _TITLE
            + _SEP
            + r"(?P<season>(?<!\d)\d{1,2})x(?P<eps>\d{2,3}(?!\d)"
            + _EP_TAIL
            + r")(?:[-_. ]|$|[\[(])"
        ),
        False,
    ),
    _Pattern(
        _rx(  # Season 2 Episode 4
            r"^" + _TITLE + _SEP + r"Season\W?(?P<season>\d{1,2})(?!\d)(?:\W|_)+Episode\W?"
            r"(?P<eps>\d{1,3}(?!\d)" + _EP_TAIL + r")"
        ),
        False,
    ),
    _Pattern(
        _rx(  # Title.E05 (no season)
            r"^" + _TITLE + r"[-._ ]e(?P<eps>\d{2,3}(?!\d)" + _EP_TAIL + r")(?:[-_. ]|$)"
        ),
        False,
    ),
)
_EXPLICIT = _REPEATED + _SXE + _EXPLICIT_S + _EPISODE_IN_BRACKETS + _EXPLICIT_X

# ---- season packs -----------------------------------------------------------
_PACKS = (
    _Pattern(
        _rx(  # S01-S03, S01.S02.S03, Seasons 1-3
            r"^"
            + _TITLE
            + r"(?:[-_. ]+Complete[-_. ]+Series)?[-_. ]+[\[(]?"
            + _SEASON_WORD
            + r"[-_. ]?(?P<seasons>"
            + _SEASON_CHAIN
            + r")"
        ),
        False,
    ),
    _Pattern(
        _rx(  # S01, Season 3, (Season 2)
            r"^"
            + _TITLE
            + r"[-_. ]+[\[(]?"
            + _SEASON_WORD
            + r"[-_. ]?(?P<season>\d{1,2})(?![-_. ]?(?!(?:19|20)\d{2}(?!\d))\d)"
            r"(?![-_. ]+-[-_. ]+\d{1,3}(?!\d))"
            r"(?:[-_. )\]]|$)"
        ),
        False,
    ),
)

# ---- named by the day it aired ----------------------------------------------
# A day, the month's name and the year: nothing else is written so.
_MONTH_NAME = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_WRITTEN_DATE = (
    r"(?<![a-z\d])(?P<day>0?[1-9]|[12]\d|3[01])(?:st|nd|rd|th)?[-_. ]+(?:of[-_. ]+)?"
    r"(?P<month>" + _MONTH_NAME + r")[-_. ]+(?P<written_year>19[5-9]\d|20\d\d)(?![a-z\d])"
)
_ANY_WRITTEN_DATE = _rx(_WRITTEN_DATE)
_AIRED = (
    _Pattern(
        _rx(  # Title 2026.12.01, Title (2026-12-01)
            r"^" + _TITLE + r"[-_. ]+[\[(]?(?P<date>" + AIR_DATE + r")"
        ),
        False,
    ),
    _Pattern(  # Title 1st December 2026, Title.1.Dec.2026
        _rx(r"^" + _TITLE + r"[-_. ]+[\[(]?(?P<date>" + _WRITTEN_DATE + r")"), False
    ),
)

# ---- miniseries numbered in parts -------------------------------------------
_PARTS = (
    _Pattern(
        _rx(  # Title 5of10, Title (5 of 10), Title Pt 5 of 6
            r"^" + _TITLE + r"[-_. ]+[\[(]?(?:(?:Part|Pt)[-_. ]?)?(?<!\d)(?P<part>\d{1,2})"
            r"[-_. ]?of[-_. ]?(?P<parts>\d{1,2})(?![\da-z])"
        ),
        False,
    ),
    _Pattern(
        _rx(  # Title Part 5; not "PT.5.1", which is audio, nor before a year, as films are posted
            r"^" + _TITLE + r"[-_. ]+(?:Part|Pt)[-_. ]?(?P<part>\d{1,2})(?![\da-z])(?!\.\d(?!\d))"
            r"(?!.*(?<!\d)(?:19|20)\d{2}(?!\d))"
        ),
        False,
    ),
)

# What makes a "Part 3", or an "S01E03", the extras that go with it, not the third episode.
EXTRAS_OF_ONE = _rx(
    r"^[-_. )\]]*(?:bonus|interviews|trailers?|teaser)(?![a-z])"
    r"|(?<![a-z])(?:extras|featurettes?|bloopers?|gag[-_. ]reels?|behind[-_. ]the[-_. ]scenes"
    r"|deleted[-_. ]scenes|special[-_. ]features|making[-_. ]of)(?![a-z])"
)

# A season said in the words of an anime's title ("2nd Season", "Second Season", "S2").
_ORDINALS = ("second", "third", "fourth", "fifth")
_TITLE_SEASON = _rx(
    r"[-_. ]\(?(?:(?P<nth>\d{1,2})(?:st|nd|rd|th)[-_. ]+Season|(?P<word>"
    + "|".join(_ORDINALS)
    + r")[-_. ]+Season|(?:Season[-_. ]?|S)(?P<number>\d{1,2}))\)?$"
)

# ---- anime, release group in brackets --------------------------------------
_BRACKET = (
    _Pattern(
        _rx(  # [G] Title 105 (S02E05)
            _BR + _TITLE + r"[-_. ]+(?P<abs>" + _NUM + r")(?!\d)[-_. ]+\(S(?P<season>\d{1,2})"
            r"(?:[ex]|\W[ex]){1,2}(?P<eps>\d{2,3})\)"
        ),
        True,
    ),
    _Pattern(
        _rx(  # [G] Title S02E05
            _BR + _TITLE + _SEP + r"S?(?P<season>\d{1,2})(?!\d)(?:[ex]|\W[ex]){1,2}"
            r"(?P<eps>\d{1,3}(?!\d)" + _EP_TAIL + r")(?:v\d+)?(?:[-_. ]|$|[\[(])"
        ),
        True,
    ),
    _Pattern(
        _rx(  # [G] Title - 05 ~ 06
            _BR + _TITLE + r"[-_. ]-[-_. ]+(?P<abs>" + _NUM + r"\s?~\s?" + _NUM + r")(?!\d)"
        ),
        True,
    ),
    _Pattern(
        _rx(  # [G] Title (Season 2) - 05
            _BR
            + _TITLE
            + r"[_. ]+\(Season[_. ](?P<season>\d+)\)[-_. ]+(?P<abs>"
            + _NUM_OR_RANGE
            + r")(?!\d)"
        ),
        True,
    ),
    _Pattern(
        _rx(  # [G] Title S2 - 05, Title Season 2 - 05
            _BR
            + _TITLE
            + r"[-_. ]+(?:S|Season[-_. ]?)(?P<season>\d{1,2})"
            + r"(?:[-_. ]+-[-_. ]+|[-_. ]*\["
            + _NOT_RESOLUTION
            + r"(?=\d{2,3}(?:v\d+)?\]))(?P<abs>"
            + _NUM_OR_RANGE
            + r")(?!\d)"
        ),
        True,
    ),
    _Pattern(
        _rx(  # [G] Title S01-S02
            _BR + _TITLE + r"[-_. ]+[\[(]?(?:S|Seasons?[-_. ]?)(?P<seasons>" + _SEASON_CHAIN + r")"
        ),
        True,
    ),
    _Pattern(
        _rx(  # [G] Title S02 / Season 2; not "2nd Season 05" nor "S2 05", which are one episode
            _BR + _TITLE + r"(?<!\dst)(?<!\dnd)(?<!\drd)(?<!\dth)"
            r"[-_. ]+[\[(]?(?:S|Season[-_. ]?)(?P<season>\d{1,2})(?![ex]?\d)"
            r"(?![-_. ]+\d{2,3}(?:v\d+)?(?![a-z\d]))"
        ),
        True,
    ),
    _Pattern(
        _rx(  # [G] Title - 100 Days - 05 (tags): the number before the tags
            _BR + _TITLE + r"[-_. ]-[-_. ]+(?P<abs>" + _NUM_OR_RANGE + r")" + _BEFORE_TAGS
        ),
        True,
    ),
    _Pattern(
        _rx(  # [G] Title - 05, 05v2, 05-06, 01 - 12
            _BR + _TITLE + r"[-_. ]-[-_. ]+(?P<abs>" + _NUM_OR_RANGE + r")(?:v\d+)?(?![\dip])"
        ),
        True,
    ),
    _Pattern(
        _rx(  # [G] Title - OVA
            _BR + _TITLE + r"[-_. ]+(?P<special>special|ova|ovd|ncop|nced)(?![a-z])"
        ),
        True,
    ),
    _Pattern(
        _rx(  # [G] Title Episode 07
            _BR
            + _TITLE
            + r"[-_. ]+(?:Episode|Episodio|Ep)[-_. ]*"
            + r"(?P<abs>\d{1,4}(?:\.\d{1,2})?"
            + _TO_EPISODE
            + r")(?!\d)"
        ),
        True,
    ),
    _Pattern(
        _rx(  # [G] Title (01-12)
            _BR + _TITLE + r"[-_. ]+\(" + r"(?P<abs>" + _NUM + r"(?:-" + _NUM + r")?)\)"
        ),
        True,
    ),
    _Pattern(
        _rx(  # [G] Title [05]
            _BR + _TITLE + r"[-_. ]+\[(?P<abs>" + _NUM + r")(?:v\d+)?\]"
        ),
        True,
    ),
    _Pattern(
        _rx(  # [G] Title 100 Days 05 (tags), 13-24
            _BR + _TITLE + r"[-_. ]+(?P<abs>" + _NUM_OR_RANGE + r")" + _BEFORE_TAGS
        ),
        True,
    ),
    _Pattern(
        _rx(  # [G] Title 05
            _BR + _TITLE + r"[-_. ]+(?P<abs>" + _NUM_OR_RANGE + r")(?:v\d+)?(?![\dip])"
        ),
        True,
    ),
)

# ---- anime without a bracketed group ---------------------------------------
_ABSOLUTE_DASH = (
    _Pattern(
        _rx(  # Title S2 - 05, Title Season 2 - 05
            r"^"
            + _TITLE
            + r"[-_. ]+(?:S|Season[-_. ]?)(?P<season>\d{1,2})[-_. ]+-[-_. ]+(?P<abs>"
            + _NUM_OR_RANGE
            + r")(?:v\d+)?(?![\dip])"
        ),
        True,
    ),
    _Pattern(
        _rx(  # Title - 100 Days - 12 (tags)
            r"^" + _TITLE + r"[-_. ]-[-_. ]+(?P<abs>" + _NUM_OR_RANGE + r")" + _BEFORE_TAGS
        ),
        True,
    ),
    _Pattern(
        _rx(  # Title - 12
            r"^" + _TITLE + r"[-_. ]-[-_. ]+(?P<abs>" + _NUM_OR_RANGE + r")(?:v\d+)?(?![\dip])"
        ),
        True,
    ),
    _Pattern(
        _rx(  # Title Episode 12 / Title E12
            r"^"
            + _TITLE
            + r"[-_. ]+(?:(?:Episode|Episodio|Ep)[-_. ]*|E)(?P<abs>"
            + _NUM
            + _TO_EPISODE
            + r")(?!\d)"
        ),
        True,
    ),
)
_ABSOLUTE_BARE = (
    _Pattern(
        _rx(  # Title 105 [Group]
            r"^" + _TITLE + r"[-_. ]+(?P<abs>\d{3,4})(?:v\d+)?(?![\dip])"
        ),
        True,
    ),
)

# ---- compact season+episode (105 = S1E05) ----------------------------------
_COMPACT = (
    _Pattern(
        _rx(
            r"^" + _TITLE + r"(?:[-_. ](?<![()\[!]))+(?P<season>(?<!\d)[1-9])"
            r"(?P<eps>[1-9][0-9]|0[1-9])(?![a-z]|\d)(?:[-_. ]|$)"
        ),
        False,
    ),
)

_STANDARD_ORDER = _BRACKET + _EXPLICIT + _PACKS + _AIRED + _COMPACT + _PARTS
# An explicit SxxExx token wins over a dash-number: "S01E05-E07" is episodes, not absolute 7.
_ANIME_ORDER = (
    _BRACKET
    + _REPEATED
    + _SXE
    + _EXPLICIT_S
    + _EPISODE_IN_BRACKETS
    + _ABSOLUTE_DASH
    + _EXPLICIT_X
    + _PACKS
    + _ABSOLUTE_BARE
    + _COMPACT
)

# ---- clean-up and rejection -------------------------------------------------
_EXTENSION = re.compile(
    r"\.(?:mkv|mp4|m4v|avi|wmv|mov|ts|m2ts|iso|nzb|torrent|srt|ass|sub|idx)$", _I
)
_WEBSITE_PREFIX = re.compile(
    r"^(?:\[\s*)?(?:www\.)?[a-z0-9-]{1,256}\.(?:[a-z]{2,6}\.[a-z]{2,6}|[a-z]{2,})\b"
    r"(?:\s*\]|[ -]{2,})[ -]*",
    _I,
)
_TORRENT_SUFFIX = re.compile(r"[\s._-]*\[(?:ettv|rartv|rarbg|cttv|publichd)\]$", _I)
_SIMPLE_TITLE = re.compile(
    r"(?:(?:480|540|576|720|1080|1440|2160)[ip]|(?<![a-z0-9])[248]k(?![a-z0-9])"
    r"|[xh][\W_]?26[456]|DD\W?5\W1|[<>?*]|848x480|1280x720|1920x1080|3840x2160|4096x2160"
    r"|(?<![a-f0-9])(?:8|10)[ -]?(?:b(?![a-z0-9])|bit))\s*?",
    _I,
)
_HASHED = tuple(
    re.compile(p)
    for p in (
        r"^[0-9a-zA-Z]{32}",
        r"^[a-z0-9]{24}$",
        r"^[A-Z]{11}\d{3}$",
        r"^[a-z]{12}\d{3}$",
        r"^Backup_\d{5,}S\d{2}-\d{2}$",
        r"^123$",
        r"(?i)^abc$",
        r"(?i)^abc[-_. ]xyz",
        r"(?i)^b00bs$",
        r"^\d{6}_\d{2}$",
        r"^[0-9a-zA-Z]{30}",
        r"^[0-9a-zA-Z]{26}",
        r"^[0-9a-zA-Z]{39}",
        r"^[0-9a-zA-Z]{24}",
    )
)

_YEAR_IN_TITLE = re.compile(
    r"^(?P<title>.+?)(?:[-_. ]+[(\[]?|[(\[])(?P<year>(?:19|20)\d{2})[)\]]?$"
)
_EMPTY_BRACKETS = re.compile(r"\(\s*\)|\[\s*\]")
_SPECIAL_MARKER = re.compile(r"\b(?:special|ova|ovd|ncop|nced)\b", _I)
_SPECIAL_WORD = re.compile(r"\bspecials?\b", _I)
# "S2 - NCOP1" is the season's opening without its credits, not the season.
_CREDITLESS = re.compile(
    r"(?<![a-z])(?:S|Season[-_. ]?)\d{1,2}[\])]?[-_. ]+(?:-[-_. ]+)?NC(?:OP|ED)(?:v?\d+)?(?![a-z])",
    _I,
)
#: Words before "Extras" or "Specials" that say they come with what was asked for.
BESIDE = re.compile(
    r"(?:\+|&|(?<![a-z])(?:incl(?:udes?|uding)?|with|plus|and|w))[-_. /(\[]*(?:(?:all|the)[-_. ]+)*$",
    _I,
)
# An episode named in words ("S2 - Episode 4"): the season beside it is no pack.
_EPISODE_WORD = re.compile(r"(?<![a-z])ep(?:isode)?[-_. ]*\d", _I)
# The request id a newsgroup post may open with ("[group][509103]").
_REQUEST_ID = re.compile(r"^(?:\[[^\[\]]*\])*\[\d{5,}\][-_. ]*")
_HALF = re.compile(r"\.5(?!\.?\d)(?:[._ ]+([a-z0-9]+))?", _I)
# A first number, a hyphen with whatever spaces it, and a second.
_DASHED = re.compile(r"(\d+(?:\.\d+)?)([-_. ]*-[-_. ]*)(\d+(?:\.\d+)?)")
# A bracket or a word; a "+" is a word of its own unless written on to one ("DD+").
_NEXT_TOKEN = re.compile(r"[\[\](){}]|[^\s_.\[\](){}]+")
# What parts one tag into several words: "H 264", "AAC 2.0", "DD+5.1".
_CODEC_GAP = re.compile(r"(?<![a-z])([xh])[\s_.](?=26[456](?!\d))", _I)
_CHANNELS = re.compile(r"(?<=[a-z+])[\s_.]?([1-7])[\s_.]([01])(?![a-z\d])", _I)
_DUAL_AUDIO = re.compile(r"dual[\s_.-]+audio", _I)
# What a batch says beside the release tags.
_BATCH_WORDS = frozenset(
    {"batch", "end", "fin", "dualaudio", "completed", "final", "finale", "tv", "ova", "ovas"}
    | {"oad", "special", "specials", "uncensored", "raw", "hi10", "hi10p", "hi444pp"}
)
# Tags that open a title's compound too rarely to count: after one, a hyphen leads to the group.
_NEVER_IN_TITLE = frozenset(
    {"completed", "batch", "dubbed", "uncensored", "remux", "bluray", "bdrip", "dvdrip", "hdtv"}
    | {"web", "webdl", "webrip"}
)
_REPEATED_EPISODE = re.compile(r"[ex](\d{1,3})(?!\d)", _I)
_REPEATED_SEASON = re.compile(r"(?<![a-z\d])s?(\d{1,4})(?=[ex]\d)", _I)
_NUMBER = re.compile(r"([^\d]*)(\d+)(\.\d+)?")
_RANGE = re.compile(r"[-~]|to|thr", _I)

#: The groups of the patterns that hold a season's or an episode's number, or its day.
_NUMBERS = frozenset({"season", "seasons", "eps", "rep", "abs", "date"})

_NORMALIZE = re.compile(r"((?:\b|_)(?<!^)([aà](?!$)|an|the|and|or|of)(?!$)(?:\b|_))|\W|_", _I)
_PERCENT = re.compile(r"(?<=\d)%")

# release group
_GROUP_TAIL = re.compile(r"-(?P<g>[^\W_]+(?:-[^\W_]+)?)(?:\[[^\]]*\])?$|[-._ ]\[(?P<b>[^\W_]+)\]$")
# Groups whose names do not follow "-Group", matched as they are spelt in the release.
_GROUP_EXACT = re.compile(
    r"(?P<g>Fight-BB|VARYG|E\.N\.D|KRaLiMaRKo|BluDragon|DarQ|KCRT|BEN[_. ]THE[_. ]MEN|TAoE|QxR"
    r"|Vialle)\b",
    _I,
)
# Groups that end a release as "Group)" or "Group]".
_GROUP_BRACKETED = re.compile(
    r"(?<=[._ \[])(?P<g>Joy|ImE|UTR|t3nzin|Anime Time|Project Angel|Hakata Ramen|HONE|Vyndros|SEV"
    r"|Garshasp|Kappa|Natty|RCVR|SAMPA|YOGI|r00t|EDGE2020|Celdra)(?=[\])])",
    _I,
)
_NOT_A_GROUP = re.compile(
    r"^(?:dl|rip|ray|hd|ma|es|x|en|cat|ger|fra|fre|ita|hdtv|sdtv|bit|\d+|[se]\d+|s\d+e\d+"
    r"|[0-9a-f]{8}|\d{3,4}[pi])$",
    _I,
)


def normalize_title(title: str) -> str:
    """Lower-case, accent-free form of a series title for matching.

    Drops punctuation, spaces and the words a/an/the/and/or/of (except at the
    ends), so "The Quiet Orchard" and "Quiet-Orchard" compare by letters alone.
    """
    if not title.strip():
        return title
    if title.strip().isdigit():
        return title.strip()
    cleaned = _NORMALIZE.sub("", _PERCENT.sub("percent", title)).lower()
    decomposed = unicodedata.normalize("NFKD", cleaned)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).translate(LATIN_SPELT)


def _numbers(chain: str) -> tuple[list[int], bool]:
    """Numbers in a chain; "-", "~" or "to" between two means every number in between."""
    out: list[int] = []
    decimal = False
    for i, m in enumerate(_NUMBER.finditer(chain)):
        n = int(m.group(2))
        decimal = decimal or m.group(3) is not None
        if i and _RANGE.search(m.group(1)) and out and 0 < n - out[-1] < 100:
            out.extend(range(out[-1] + 1, n + 1))
        else:
            out.append(n)
    return out, decimal


def _is_tag(word: str) -> bool:
    """Whether a whole word tags a release, as nothing in a title would be expected to."""
    lower = word.lower()
    return (
        lower in _BATCH_WORDS
        or is_release_word(lower)
        or names_a_language(lower)
        or is_release_tag(word)
        or _SIMPLE_TITLE.fullmatch(word) is not None
    )


def _without_group(word: str) -> str:
    """The last word of a name without the group on it ("BD-GRP"), when it is a tag: not
    a compound such as "Real-Time", both halves capitalised as a title's are."""
    head, _, group = word.rpartition("-")
    compound = head.lower() not in _NEVER_IN_TITLE and all(
        part.isalpha() and part.istitle() for part in (head, group)
    )
    return head if head and not compound and _is_tag(head) else word


def _is_range(first: str, hyphen: str, second: str, after: str) -> bool:
    """Whether the second number of "01 - 12" ends a range, and does not start an episode's
    title ("07 - 10 Years Later"). *after* is what follows it in the name."""
    if float(second) <= float(first):
        return False
    # A batch starts at episode 1, and an episode 1 with such a title hardly exists.
    number = first.partition(".")[0]
    if hyphen == "-" or (len(number) == len(second.partition(".")[0]) and int(number) == 1):
        return True
    # A word hyphened on to the last number of a name is the release group.
    after = re.sub(r"^-[^\W_]+(?=$|[\s_.]*[\[({])", "", after)
    after = _CHANNELS.sub(r"\1\2", _CODEC_GAP.sub(r"\1", _DUAL_AUDIO.sub("dualaudio", after)))
    words = [w for w in _NEXT_TOKEN.findall(after) if w != "-"]
    ends = ("[", "(", "{", "+")
    last = next((i for i, w in enumerate(words) if w.startswith(ends)), len(words)) - 1
    if last >= 0:
        words[last] = _without_group(words[last])
    if not words or words[0].startswith(ends):
        return True
    return _is_tag(words[0]) and (len(words) == 1 or words[1].startswith(ends) or _is_tag(words[1]))


def _without_title_number(chain: str, name: str, after: str) -> str:
    """*chain*, or its first number alone when the second is not the end of a range. The tags
    that follow are read in *name*, which still has its resolution."""
    dashed = _DASHED.fullmatch(chain)
    if not dashed:
        return chain
    found = re.search(rf"(?<!\d){re.escape(chain)}(?!\d)", name)
    first, hyphen, second = dashed.groups()
    return (
        chain
        if _is_range(first, hyphen, second, name[found.end() :] if found else after)
        else first
    )


def _said_season(title: str) -> tuple[str, int | None]:
    """The season *title* says, and the title: without an "S2" or "Season 2", as before a dash,
    and whole where the season is in words, as aliases are named that way."""
    found = _TITLE_SEASON.search(title)
    if found is None:
        return title, None
    if number := found["number"]:
        return title[: found.start()].rstrip(" -(["), int(number)
    if word := found["word"]:
        return title, _ORDINALS.index(word.lower()) + 2
    return title, int(found["nth"])


def _clean_title(raw: str) -> tuple[str, int | None]:
    title = _EMPTY_BRACKETS.sub("", raw.replace("_", " ").replace(".", " "))
    title = re.sub(r"\s+", " ", title).strip(" -")
    year = None
    m = _YEAR_IN_TITLE.match(title)
    if m:
        title, year = m.group("title").strip(" -"), int(m.group("year"))
    return title, year


def _release_group(name: str, tail_from: int, subgroup: str | None) -> str | None:
    if subgroup and not _NOT_A_GROUP.match(subgroup):
        return subgroup
    tail = GROUP_NOISE_RE.sub("", join_tags(name)[tail_from:])
    for rx in (_GROUP_BRACKETED, _GROUP_EXACT):
        found = rx.findall(tail)
        if found:
            return str(found[-1])
    m = _GROUP_TAIL.search(tail)
    if not m:
        return None
    group = m.group("g") or m.group("b")
    # "WEB-DL-GRP" reads as one two-part group; drop a leading part that is no group, and
    # refuse "WEB-DL" or "Blu-Ray", whose last part is not one either.
    head, _, rest = group.partition("-")
    if rest and _NOT_A_GROUP.match(rest):
        return None
    if rest and _NOT_A_GROUP.match(head):
        group = rest
    return None if _NOT_A_GROUP.match(group) else group


def _is_half(rest: str) -> bool:
    """Whether what follows an episode number makes it a half one ("E05.5"), and is not an
    episode title starting with a five ("E05.5.Days")."""
    half = _HALF.match(rest)
    return half is not None and not (half[1] and reads_as_title_word(half[1].lower()))


def _special_words(rest: str) -> bool:
    """Whether *rest* names specials alone, not as something that comes with a season."""
    found = _SPECIAL_WORD.search(rest)
    return found is not None and not BESIDE.search(rest, 0, found.start())


def _part_is_extras(rest: str) -> bool:
    """Whether what follows a part's number names extras, not as something that comes with it."""
    found = EXTRAS_OF_ONE.search(rest)
    return found is not None and not BESIDE.search(rest, 0, found.start())


def _after(name: str, simple: str, m: re.Match[str]) -> str:
    """What follows the numbers *m* found in *simple*, read in *name*, which still has its
    resolution."""
    end = max((m.end(g) for g in m.groupdict() if g in _NUMBERS), default=-1)
    if end < 0:
        return ""
    numbers = simple[m.end("title") : end].lstrip(" -_.[(")
    at = name.find(numbers, m.end("title"))
    return simple[end:] if at < 0 else name[at + len(numbers) :]


def _aired(name: str, simple: str, m: re.Match[str]) -> date | None:
    """The air date *m* found in *simple*; None for one that is not sure to be the episode's: the
    name holds another, a part's number stands before it, or it comes after the tags, which *name*
    still has, as the day of the post does."""
    if m.groupdict().get("month") is None:
        day = read_air_date(m["date"])
    elif _ANY_WRITTEN_DATE.search(simple, m.end("date")):
        return None  # a second one: several days
    else:
        day = _written_day(m)
    if day is None or holds_a_date(m["title"]) or is_a_range(day, simple[m.end("date") :]):
        return None
    if any(p.regex.match(m["title"]) for p in _PARTS):
        return None
    before = name[: max(name.find(m["date"], m.end("title")), 0)]
    tagged = any(re.search(r"\d", tag[0]) for tag in _SIMPLE_TITLE.finditer(before))
    return None if tagged or not before else day


def holds_a_written_date(name: str) -> bool:
    return _ANY_WRITTEN_DATE.search(name) is not None


def _written_day(m: re.Match[str]) -> date | None:
    month = "janfebmaraprmayjunjulaugsepoctnovdec".index(m["month"][:3].lower()) // 3 + 1
    try:
        return date(int(m["written_year"]), month, int(m["day"]))
    except ValueError:
        return None


def _unparsed() -> ParsedSeries:
    return ParsedSeries(unparsed=True)


def parse_series(name: str, series_type: str = "standard") -> ParsedSeries:
    """Parse a release (or file/folder) name for a series.

    ``series_type`` is ``"anime"`` or ``"standard"``; anime tries the
    absolute-numbering patterns ahead of the season/episode ones, except where
    the name carries an SxxExx token. Names over ``MAX_NAME_LENGTH`` characters
    come back unparsed: indexer titles are untrusted and some patterns are
    quadratic on long input.
    """
    if len(name) > MAX_NAME_LENGTH:
        return _unparsed()
    name = _EXTENSION.sub("", unescape_entities(name).strip().replace("【", "[").replace("】", "]"))
    if not name or any(rx.search(name) for rx in _HASHED):
        return _unparsed()

    name = _REQUEST_ID.sub("", _TORRENT_SUFFIX.sub("", name))
    simple = _TORRENT_SUFFIX.sub("", _WEBSITE_PREFIX.sub("", _SIMPLE_TITLE.sub("", name)))
    order = _ANIME_ORDER if series_type == "anime" else _STANDARD_ORDER

    for pattern in order:
        m = pattern.regex.match(simple)
        if not m:
            continue
        title, year = _clean_title(m.group("title"))
        if not title:
            continue
        groups = m.groupdict()
        aired = _aired(name, simple, m) if groups.get("date") else None
        if groups.get("date") and aired is None:
            continue
        if groups.get("part") and _part_is_extras(
            simple[m.end("parts" if groups.get("parts") else "part") :]
        ):
            continue

        seasons: list[int] = []
        if groups.get("seasons"):
            seasons = _numbers(groups["seasons"])[0]
        elif groups.get("season"):
            seasons = [int(groups["season"])]
        episodes = _numbers(groups["eps"])[0] if groups.get("eps") else []
        if groups.get("rep"):
            episodes = [int(n) for n in _REPEATED_EPISODE.findall(groups["rep"])]
            # A chain across seasons ("S01E10-S02E01") is a pack of several episodes:
            # refuse it. Sonarr lets the next pattern read it as one episode, which files
            # a multi-episode release in the wrong place; a missed release costs less.
            if len(set(_REPEATED_SEASON.findall(groups["rep"]))) > 1:
                return _unparsed()
            # "S01E01-S01E03" spans the episodes between its ends, as Sonarr reads it.
            if len(episodes) > 1 and 0 < episodes[-1] - episodes[0] < 100:
                episodes = list(range(episodes[0], episodes[-1] + 1))
        # An episode range that runs backwards names no episodes ("S01E05-E03").
        if episodes and episodes[0] > episodes[-1]:
            return _unparsed()
        chain = groups.get("abs")
        if chain:
            chain = _without_title_number(chain, name, simple[m.end("abs") :])
        absolute, decimal = _numbers(chain) if chain else ([], False)
        # A half number ("05.5") is a recap between two episodes, not either of them.
        if decimal and len(absolute) == 1:
            absolute = []
        from_title = False
        if pattern.anime and not seasons:
            whole = title
            title, said = _said_season(whole)
            seasons = [] if said is None else [said]
            from_title = said is not None and title == whole
        # "S2 - 05" may count within the season or through the whole show: give both.
        if seasons and groups.get("abs") and not episodes:
            episodes = list(absolute)

        rest = simple[m.end("title") :]
        half = len(episodes) == 1 and bool(groups.get("eps")) and _is_half(simple[m.end("eps") :])
        if half:
            episodes = []
        special = bool(groups.get("special")) or decimal or half or 0 in seasons
        if pattern.anime and _SPECIAL_MARKER.search(rest):
            special = True
        named = episodes or groups.get("eps") or groups.get("abs") or groups.get("special")
        full = bool(seasons) and not (named or _EPISODE_WORD.search(rest))
        if full and (_special_words(rest) or _CREDITLESS.search(rest)):
            full, special = False, True

        # Sonarr reads the group from the cleaned name; anchor on the title end so a
        # hyphen inside the title is never taken for the group separator.
        group = _release_group(name, min(m.end("title"), len(name)), groups.get("subgroup"))
        return ParsedSeries(
            title=title,
            normalized_title=normalize_title(title),
            year=year,
            seasons=tuple(dict.fromkeys(sorted(seasons))),
            episodes=tuple(episodes),
            absolute_episodes=tuple(absolute),
            is_full_season=full,
            is_multi_season=full and len(set(seasons)) > 1,
            is_special=special,
            part=int(groups["part"]) if groups.get("part") else None,
            parts=int(groups["parts"]) if groups.get("parts") else None,
            air_date=aired,
            release_group=group,
            after=_after(name, simple, m),
            season_from_title=from_title,
        )
    return _unparsed()
