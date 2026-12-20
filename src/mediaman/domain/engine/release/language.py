"""Audio languages named in a release name.

Ported from the language handling of Sonarr and Radarr (Parser/LanguageParser.cs),
https://github.com/Sonarr/Sonarr and https://github.com/Radarr/Radarr, which are
licensed under the GNU General Public License v3.0. This port is a derivative work and
is distributed under the same licence: https://www.gnu.org/licenses/gpl-3.0.html

Codes are the ones mediaman uses (``mediaman.domain.tv.cast.tracks.LANGUAGES``): ISO
639-1 where a language has one, else 639-2/T.
"""

from __future__ import annotations

import re

#: Returned when the name tags no audio language: the caller treats the release as being in
#: the title's original language.
UNKNOWN = "unknown"
#: Returned for a multi-audio or dual-audio release. It does not say which languages the
#: release holds, so the caller decides what it counts for.
MULTI = "multi"

# Scene tokens that name a language unambiguously. Bare two-letter codes ("it", "de",
# "no") are left out: they are ordinary words or part of other tags.
_ALIASES: dict[str, tuple[str, ...]] = {
    "en": ("english", "eng"),
    "fr": ("french", "truefrench", "vf", "vff", "vfq", "vfi", "vf2", "vostfr", "subfrench"),
    "de": ("german", "ger", "deutsch"),
    "es": ("spanish", "spa", "castellano", "latino"),
    "it": ("italian", "ita"),
    "pt": ("portuguese", "por", "ptbr"),
    "nl": ("dutch", "flemish"),
    "ru": ("russian", "rus"),
    "pl": ("polish", "pol"),
    "ja": ("japanese", "jap", "jpn"),
    "ko": ("korean", "kor"),
    "zh": ("chinese", "mandarin", "chi", "chs", "cht"),
    "yue": ("cantonese",),
    "hi": ("hindi",),
    "sv": ("swedish", "swe"),
    "da": ("danish", "dan"),
    "fi": ("finnish", "fin"),
    "no": ("norwegian", "nor"),
    "cs": ("czech", "cze"),
    "hu": ("hungarian", "hun"),
    "tr": ("turkish", "tur"),
    "el": ("greek", "ell"),
    "he": ("hebrew", "heb"),
    "ar": ("arabic", "ara"),
    "th": ("thai",),
    "uk": ("ukrainian", "ukr"),
    "ro": ("romanian", "rum"),
    "ta": ("tamil",),
    "te": ("telugu",),
}
_CODE_BY_TOKEN = {token: code for code, tokens in _ALIASES.items() for token in tokens}

# Tags that make a language a subtitle, not audio, when they sit next to it.
_SUBTITLE_WORDS = frozenset({"sub", "subs", "subbed", "subtitle", "subtitles", "subtitled", "hc"})
# Tags that are subtitles on their own, whatever the surrounding tokens.
_SUBTITLE_ONLY = frozenset({"vostfr", "subfrench"})
_MULTI_WORDS = frozenset({"multi", "multiaudio", "multilang", "multilingual", "dualaudio"})
# Sonarr has no "dual" tag at all; here it counts only as "Dual Audio" or "Dual ENG SPA".
_DUAL = "dual"
_MAX_NAME_LENGTH = 512

_TOKEN_SPLIT = re.compile(r"[^a-z0-9]+")


def _is_dual_tag(tokens: list[str], i: int) -> bool:
    nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
    return tokens[i] == _DUAL and (nxt == "audio" or nxt in _CODE_BY_TOKEN)


_EPISODE_MARKER = re.compile(
    r"\bS\d{1,3}[ ._-]?E\d{1,4}(?:[-E]\d{1,4})*\b|\b\d{1,2}x\d{1,3}\b", re.I
)
_QUALITY_TOKEN = re.compile(
    r"(?<![^\W_])(?:360|480|540|576|720|1080|2160)[pi]|(?<![^\W_])(?:WEB[-. _]?DL|WEB[-. _]?Rip|WEB"
    r"|HDTV|PDTV|SDTV|DVDRip|BDRip|Blu[-. _]?Ray|Remux|[xh][-. _]?26[45]|HEVC|AVC)(?![^\W_])",
    re.I,
)


def tags_start(name: str, title_end: int) -> int:
    """Where a TV name's language tags can begin: after the episode title.

    The words between the episode marker and the first quality token are an episode title
    ("S01E05.French.Toast.1080p"), unless they are all language or subtitle tags
    ("S01E05.FRENCH.1080p"). With no quality token the words after the marker are read.
    """
    marker = _EPISODE_MARKER.search(name, title_end)
    if not marker:
        return title_end
    quality = _QUALITY_TOKEN.search(name, marker.end())
    if not quality:
        return marker.end()
    tags = _CODE_BY_TOKEN.keys() | _MULTI_WORDS | _SUBTITLE_WORDS | {_DUAL, "audio"}
    words = [t for t in re.split(r"[^A-Za-z0-9]+", name[marker.end() : quality.start()]) if t]
    # A short code only counts as a tag in capitals: "Dan" is a name, "DAN" a language.
    is_tags = all(w.lower() in tags and (len(w) > 3 or w.isupper()) for w in words)
    return marker.end() if is_tags else quality.start()


def parse_languages(name: str, title_end: int = 0) -> list[str]:
    """The audio languages a release name tags, in the order named, without repeats.

    ``["unknown"]`` when it tags none. A multi-audio or dual-audio tag adds ``"multi"``.
    A language written as a subtitle (``ENG.SUBS``, ``Sub.French``, ``VOSTFR``) is not audio.
    Only the text from ``title_end`` on is read, so a title such as "Quiet Chi Orchard"
    is not taken for a language; 0 reads the whole name. A name over 512 characters is
    refused as untrusted and gives ``["unknown"]``.
    """
    if len(name) > _MAX_NAME_LENGTH:
        return [UNKNOWN]
    tokens = [t for t in _TOKEN_SPLIT.split(name[title_end:].lower()) if t]
    # "dual" is a tag only before an audio word: rewrite it to a multi word, drop it otherwise.
    tokens = [
        "dualaudio" if _is_dual_tag(tokens, i) else t
        for i, t in enumerate(tokens)
        if t != _DUAL or _is_dual_tag(tokens, i)
    ]
    found: list[str] = []
    i = 0
    while i < len(tokens):
        if tokens[i] not in _CODE_BY_TOKEN and tokens[i] not in _MULTI_WORDS:
            i += 1
            continue
        # A run of language tags stands together: "Multi.German.English.Subs" are subtitles.
        end = i
        while end < len(tokens) and (tokens[end] in _CODE_BY_TOKEN or tokens[end] in _MULTI_WORDS):
            end += 1
        is_subs = (i > 0 and tokens[i - 1] in _SUBTITLE_WORDS) or (
            end < len(tokens) and tokens[end] in _SUBTITLE_WORDS
        )
        if not is_subs:
            for token in tokens[i:end]:
                if token in _SUBTITLE_ONLY:
                    continue
                code = MULTI if token in _MULTI_WORDS else _CODE_BY_TOKEN[token]
                if code not in found:
                    found.append(code)
        i = end
    return found or [UNKNOWN]
