"""Movie release-name parser.

Adapted from Radarr (https://github.com/Radarr/Radarr), Copyright (c) Team Radarr,
GPL-3.0: the title/year/edition patterns of Parser/Parser.cs, the hashed-name
rejection list, and the release-group rules of Parser/ReleaseGroupParser.cs.

Python's ``re`` has no variable-width look-behind, so the German-language title
pattern is left out and the release-group look-behind is done as a post-check.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from mediaman.domain.engine.release.entities import unescape_entities
from mediaman.domain.engine.release.quality_parse import join_tags

_I = re.IGNORECASE

MAX_NAME_LENGTH = 512

_EDITION = (
    r"\(?\b(?P<edition>(((Recut.|Extended.|Ultimate.)?(Director.?s|Collector.?s|Theatrical"
    r"|Ultimate|Extended|Despecialized|(Special|Rouge|Final|Assembly|Imperial|Diamond"
    r"|Signature|Hunter|Rekall)(?=(.(Cut|Edition|Version)))|\d{2,3}(th)?.Anniversary)"
    r"(?:.(Cut|Edition|Version))?(.(Extended|Uncensored|Remastered|Unrated|Uncut|Open.?Matte"
    r"|IMAX|Fan.?Edit))?|((Uncensored|Remastered|Unrated|Uncut|Open?.Matte|IMAX|Fan.?Edit"
    r"|Restored|Encore|Redux|((2|3|4)in1))))))\b\)?"
)
_EDITION_RE = re.compile(_EDITION, _I)
_REPORT_EDITION_RE = re.compile(r"^.+?" + _EDITION, _I)

_YEAR = r"(?P<year>(1(8|9)|20)\d{2}"
# The bracketed groups a name opens with, the first of them the release's own. They are taken for
# good: giving them back one by one costs a long name of brackets seconds of backtracking.
_SUBGROUP = r"^(?>\[(?P<subgroup>[^\]]+)\](?:[-_. ]?\[[^\]]*\])*[-_. ]?)"
_HASH = r"(?P<hash>\[\w{8}\])"

_TITLE_RES = [
    # Anime-style: [group] title (year) ... [hash]
    re.compile(
        _SUBGROUP
        + r"(?P<title>(?![(\[]).+?)\s*\((?P<year>(1(8|9)|20)\d{2})\).*?"
        + _HASH
        + r"?(?:$|\.)",
        _I,
    ),
    re.compile(
        _SUBGROUP
        + r"(?P<title>(?![(\[]).+?)?(?:(?:[-_\W](?<![)\[!]))*"
        + _YEAR
        + r"(?!p|i|x|\d+|\]|\W\d+)))+.*?"
        + _HASH
        + r"?(?:$|\.)",
        _I,
    ),
    re.compile(
        _SUBGROUP + r"(?P<title>(?![(\[]).+?)((v)(?:\d{1,2})(?:([-_. ]))).*?" + _HASH + r"(?:$|\.)",
        _I,
    ),
    re.compile(_SUBGROUP + r"(?P<title>(?![(\[]).+?)\[.*?" + _HASH + r"(?:$|\.)", _I),
    re.compile(_SUBGROUP + r"(?P<title>(?![(\[]).+)(?:[\[(][^])]).*?" + _HASH + r"(?:$|\.)", _I),
    # Title, edition, year.
    re.compile(
        r"^(?P<title>(?![(\[]).+?)?(?:(?:[-_\W](?<![)\[!]))*"
        + _EDITION
        + r".{1,3}"
        + _YEAR
        + r"(?!p|i|\d+|\]|\W\d+)))+(\W+|_|$)(?!\\)",
        _I,
    ),
    # Title, year.
    re.compile(
        r"^(?P<title>(?![(\[]).+?)?(?:(?:[-_\W](?<![)\[!]))*"
        + _YEAR
        + r"(?!p|i|(1(8|9)|20)\d{2}|\]|\W+(1(8|9)|20)\d{2})))+(\W+|_|$)(?!\\)",
        _I,
    ),
    # Year given as a bracketed placeholder.
    re.compile(
        r"^(?P<title>.+?)?(?:(?:[-_\W](?<![()\[!]))*(?P<year>(\[\w *\])))+(\W+|_|$)(?!\\)", _I
    ),
    re.compile(
        r"^(?P<title>(?![(\[]).+?)?(?:(?:[-_\W](?<![)!]))*"
        + _YEAR
        + r"(?!p|i|\d+|\W\d+)))+(\W+|_|$)(?!\\)",
        _I,
    ),
    re.compile(
        r"^(?P<title>.+?)?(?:(?:[-_\W](?<![)\[!]))*"
        + _YEAR
        + r"(?!p|i|\d+|\]|\W\d+)))+(\W+|_|$)(?!\\)",
        _I,
    ),
]

# Only tried for folder names: year first.
_FOLDER_RE = re.compile(
    r"^(?:(?:[-_\W](?<![)!]))*(?P<year>(19|20)\d{2}(?!p|i|\d+|\W\d+)))+(\W+|_|$)(?P<title>.+?)?$"
)

_HASHED_RES = [
    re.compile(r"^[0-9a-zA-Z]{32}"),
    re.compile(r"^[a-z0-9]{24}$"),
    re.compile(r"^[A-Z]{11}\d{3}$"),
    re.compile(r"^[a-z]{12}\d{3}$"),
    re.compile(r"^Backup_\d{5,}S\d{2}-\d{2}$"),
    re.compile(r"^123$"),
    re.compile(r"^abc$", _I),
    re.compile(r"^abc[-_. ]xyz", _I),
    re.compile(r"^b00bs$", _I),
]

_SIMPLE_TITLE_RE = re.compile(
    r"(?:(480|540|576|720|1080|2160)[ip]|[xh][\W_]?26[456]|DD\W?5\W1|[<>?*]|848x480|1280x720"
    r"|1920x1080|3840x2160|4096x2160|(8|10)b(it)?|10-bit)\s*?(?![a-b0-9])",
    _I,
)
_JUNK_CHARS_RE = re.compile(r"\s*(?:[<>?*|])")
_WEBSITE_PREFIX_RE = re.compile(
    r"^(?:(?:\[|\()\s*)?(?:www\.)?[-a-z0-9-]{1,256}\.(?<!Naruto-Kun\.)"
    r"(?:[a-z]{2,6}\.[a-z]{2,6}|xn--[a-z0-9-]{4,}|[a-z]{2,})\b(?:\s*(?:\]|\))|[ -]{2,})[ -]*",
    _I,
)
_WEBSITE_POSTFIX_RE = re.compile(
    r"(?:\[\s*)?(?:www\.)?[-a-z0-9-]{1,256}\.(?:xn--[a-z0-9-]{4,}|[a-z]{2,6})\b(?:\s*\])$", _I
)
_TORRENT_SUFFIX_RE = re.compile(r"\[(?:ettv|rartv|rarbg|cttv|publichd)\]$", _I)

_RESOLUTION_RE = re.compile(
    r"[-_. ]*[\[(]?(?<![a-z\d])(?:480|576|720|1080|2160)[ip](?![a-z\d])", _I
)

_REVERSED_RE = re.compile(r"(?:^|[-._ ])(p027|p0801)[-._ ]")
_ALT_SPLIT_RE = re.compile(r"[ ]+(?:AKA|/)[ ]+", _I)
_BRACKETED_ALT_RE = re.compile(r"(.*) \([ ]*AKA[ ]+(.*)\)", _I)
_NORMALISE_AKA_RE = re.compile(r"[ ]+(?:A\.K\.A\.)[ ]+", _I)
_REQUEST_INFO_RE = re.compile(r"^(?:\[.+?\])+")
_IMDB_RE = re.compile(r"(?P<id>tt\d{7,8})", _I)
_TMDB_RE = re.compile(r"tmdb(?:id)?-(?P<id>\d+)", _I)
_ARTICLES = frozenset({"a", "an", "the", "and", "or", "of"})

_EXTENSIONS_RE = re.compile(
    r"\.(?:mkv|mp4|m4v|avi|wmv|mov|mpg|mpeg|ts|m2ts|iso|nzb|torrent|srt|sub|idx|ass|nfo)$", _I
)

_RELEASE_GROUP_RE = re.compile(
    r"-(?P<g>[a-z0-9]+(?P<p2>-[a-z0-9]+)?(?!.+?(?:480p|576p|720p|1080p|2160p)))(?:\b|[-._ ]|$)"
    r"|[-._ ]\[(?P<g2>[a-z0-9]+)\]$",
    _I,
)
# What the group may not end on: a codec/source/language tag, not a group.
_NOT_A_GROUP_RE = re.compile(
    r"(?:WEB-(?:DL|Rip)|Blu-Ray|480p|576p|720p|1080p|2160p|DTS-HD|DTS-X|DTS-MA|DTS-ES|-ES|-EN"
    r"|-CAT|-ENG|-JAP|-GER|-FRA|-FRE|-ITA|-HDRip|\d{1,2}-bit|[ ._]\d{4}-\d{2}|-\d{2}"
    r"|tmdb(?:id)?-\d+|tt\d{7,8})$",
    _I,
)
_INVALID_GROUP_RE = re.compile(r"^([se]\d+|[0-9a-f]{8})$", _I)
#: What indexers and reposts add after a release group.
GROUP_NOISE_RE = re.compile(
    r"(-(RP|1|NZBGeek|Obfuscated|Obfuscation|Scrambled|sample|Pre|postbot|xpost|Rakuv[a-z0-9]*"
    r"|WhiteRev|BUYMORE|AsRequested|AlternativeToRequested|GEROV|Z0iDS3N|Chamele0n|4P|4Planet"
    r"|AlteZachen|RePACKPOST))+$",
    _I,
)
_EXCEPTION_GROUP_RE = re.compile(
    r"\b(?P<g>KRaLiMaRKo|E\.N\.D|D\-Z0N3|Koten_Gars|BluDragon|ZØNEHD|HQMUX|VARYG|YIFY"
    r"|YTS(.(MX|LT|AG))?|TMd|Eml[. ]HDTeam|LMain|DarQ|BEN[. ]THE[. ]MEN|TAoE|QxR|126811)\b",
    _I,
)


@dataclass(frozen=True)
class ParsedMovie:
    """What a movie release name says about the film; ``unparsed`` means nothing could be read."""

    title: str = ""
    normalised_title: str = ""
    year: int = 0
    edition: str = ""
    release_group: str = ""
    imdb_id: str = ""
    tmdb_id: int = 0
    alternative_titles: tuple[str, ...] = ()
    unparsed: bool = True
    #: All that stands before the resolution of a name that gives no year, which is otherwise
    #: unparsed: it may be a film's whole name.
    bare_title: str = ""


#: Latin letters that carry no separable accent, as post names spell them.
LATIN_SPELT = str.maketrans(
    {"ß": "ss", "ẞ": "SS", "ø": "o", "Ø": "O", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE"}
    | {"ł": "l", "Ł": "L", "đ": "d", "Đ": "D", "ð": "d", "Ð": "D", "þ": "th", "Þ": "TH"}
    | {"ı": "i", "ħ": "h", "Ħ": "H"}
)


def _strip_accents(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text)
    return "".join(c for c in plain if not unicodedata.combining(c)).translate(LATIN_SPELT)


def normalise_title(title: str) -> str:
    """Lower-case a title to letters and digits for matching.

    Articles and joining words are dropped except as the first or last word;
    an all-digit title is kept as is.
    """
    if not title or title.strip().isdigit():
        return title
    text = _strip_accents(title.lower())
    for src, dst in (("ä", "ae"), ("ö", "oe"), ("ü", "ue")):
        text = text.replace(src, dst)
    words = [w for w in re.split(r"[\W_]+", text) if w]
    kept = [w for i, w in enumerate(words) if not (0 < i < len(words) - 1 and w in _ARTICLES)]
    return "".join(kept)


def _is_hashed(name: str) -> bool:
    return any(rx.search(name) for rx in _HASHED_RES)


def _parse_group(title: str) -> str:
    title = _EXTENSIONS_RE.sub("", title.strip())
    title = _WEBSITE_PREFIX_RE.sub("", title)
    title = _TORRENT_SUFFIX_RE.sub("", title)
    anime = re.match(r"^(?:\[(?P<g>(?!\s).+?(?<!\s))\](?:_|-|\s|\.)?)", title)
    if anime:
        return anime.group("g")
    title = GROUP_NOISE_RE.sub("", title)
    exact = list(_EXCEPTION_GROUP_RE.finditer(title))
    if exact:
        return exact[-1].group("g")
    found = ""
    for m in _RELEASE_GROUP_RE.finditer(title):
        group = m.group("g") or m.group("g2")
        if m.group("g"):
            part2 = m.group("p2") or ""
            if part2 and _NOT_A_GROUP_RE.search(title[: m.end("g") - len(part2)]):
                # "WEB-DL-GRP": the first part is a tag, the group is what follows it.
                group = part2[1:]
            if _NOT_A_GROUP_RE.search(title[: m.end("g")]):
                continue
        if group.isdigit() or _INVALID_GROUP_RE.match(group):
            found = ""
            continue
        found = group
    return found


def _alternatives(movie_name: str) -> tuple[str, ...]:
    unbracketed = _BRACKETED_ALT_RE.sub(r"\1 AKA \2", movie_name)
    return tuple(
        part for part in _ALT_SPLIT_RE.split(unbracketed) if part.strip() and part != movie_name
    )


def _clean_name(raw: str) -> str:
    """Turn the dotted title capture into words, keeping initialisms and 'Dr.' dotted."""
    name = _NORMALISE_AKA_RE.sub(" AKA ", raw.replace("_", " "))
    name = _REQUEST_INFO_RE.sub("", name).strip(" ")
    parts = name.split(".")
    out = ""
    previous_acronym = False
    for n, part in enumerate(parts):
        nxt = parts[n + 1] if n + 1 < len(parts) else ""
        low = part.lower()
        if (
            (
                len(part) == 1
                and low != "a"
                and not part.isdigit()
                and (previous_acronym or n < len(parts) - 1)
                and (previous_acronym or len(nxt) != 1 or not nxt.isdigit())
            )
            or (low == "a" and (previous_acronym or len(nxt) == 1))
            or low == "dr"
        ):
            out += part + "."
            previous_acronym = True
        else:
            if previous_acronym:
                out += " "
                previous_acronym = False
            out += part + " "
    return re.sub(r" {2,}", " ", out).strip(" ")


def parse_movie(name: str, *, is_dir: bool = False) -> ParsedMovie:
    """Parse a release or folder name; ``is_dir`` also allows a leading year.

    Names over ``MAX_NAME_LENGTH`` characters are refused unparsed: indexer titles
    are untrusted and some patterns here are quadratic on long input.
    """
    unparsed = ParsedMovie()
    if len(name) > MAX_NAME_LENGTH:
        return unparsed
    name = unescape_entities(name)
    if not any(c.isalnum() for c in name):
        return unparsed
    low = name.lower()
    if "password" in low and "yenc" in low:
        return unparsed
    stem = _EXTENSIONS_RE.sub("", name)
    if _is_hashed(stem):
        return unparsed

    if _REVERSED_RE.search(name):
        stem = stem[::-1]
    release = stem.strip("-_").replace("【", "[").replace("】", "]")
    simple = _SIMPLE_TITLE_RE.sub("", release)
    simple = _WEBSITE_PREFIX_RE.sub("", simple)
    simple = _WEBSITE_POSTFIX_RE.sub("", simple)
    simple = _TORRENT_SUFFIX_RE.sub("", simple)

    patterns = _TITLE_RES + ([_FOLDER_RE] if is_dir else [])
    for rx in patterns:
        match = rx.search(simple)
        if not match or not match.group("title") or match.group("title") == "(":
            continue
        movie_name = _clean_name(match.group("title"))
        if not movie_name:
            continue
        try:
            year = int(match.group("year") or 0)
        except (IndexError, ValueError):  # a pattern with no year group, or a placeholder
            year = 0
        edition = ""
        if "edition" in rx.groupindex and match.group("edition"):
            edition = match.group("edition").replace(".", " ")

        clean_release = _JUNK_CHARS_RE.sub("", release)
        span = match.span("title")
        placeholder = "A.Movie" if "." in match.group("title") else "A Movie"
        group_source = clean_release[: span[0]] + placeholder + clean_release[span[1] :]
        group = _parse_group(join_tags(group_source))
        if "subgroup" in rx.groupindex and match.group("subgroup"):
            group = match.group("subgroup")
        if not edition:
            found = _REPORT_EDITION_RE.match(group_source)
            edition = found.group("edition").replace(".", " ") if found else ""

        imdb = _IMDB_RE.search(group_source)
        tmdb = _TMDB_RE.search(group_source)
        return ParsedMovie(
            title=movie_name,
            normalised_title=normalise_title(movie_name),
            year=year,
            edition=edition,
            release_group=group,
            imdb_id=imdb.group("id") if imdb else "",
            tmdb_id=int(tmdb.group("id")) if tmdb else 0,
            alternative_titles=_alternatives(movie_name),
            unparsed=False,
        )
    return _without_year(release)


def _without_year(release: str) -> ParsedMovie:
    group = re.match(_SUBGROUP, release)
    start = group.end() if group else 0
    cut = _RESOLUTION_RE.search(release, start)
    return ParsedMovie(bare_title=_clean_name(release[start : cut.start()]) if cut else "")
