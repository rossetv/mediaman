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
from bisect import bisect_left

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
    "fr": (
        "french",
        "truefrench",
        "fre",
        "fra",
        "vf",
        "vff",
        "vfq",
        "vfi",
        "vf2",
        "vostfr",
        "subfrench",
    ),
    "de": ("german", "ger", "deutsch", "swissgerman", "videomann"),
    "es": ("spanish", "spa", "esp", "castellano", "latino"),
    "it": ("italian", "ita"),
    "pt": ("portuguese", "por", "ptbr", "dublado", "brazilian"),
    "nl": ("dutch", "flemish"),
    "ru": ("russian", "rus"),
    # "lektor" is the Polish word for a voice-over track.
    "pl": ("polish", "pol", "dubpl", "lektor", "lektorpl", "pllek", "lekpl"),
    "ja": ("japanese", "jap", "jpn"),
    "ko": ("korean", "kor"),
    "zh": ("chinese", "mandarin", "chi", "chs", "cht"),
    "yue": ("cantonese",),
    "hi": ("hindi",),
    "sv": ("swedish", "swe"),
    "da": ("danish", "dan"),
    "fi": ("finnish", "fin"),
    "no": ("norwegian", "nor"),
    "cs": ("czech", "cze", "dabing"),
    "hu": ("hungarian", "hun"),
    "tr": ("turkish", "tur"),
    "el": ("greek", "ell"),
    "he": ("hebrew", "heb"),
    "ar": ("arabic", "ara"),
    "th": ("thai",),
    "uk": ("ukrainian", "ukr"),
    "ro": ("romanian", "rum", "rodubbed"),
    "ta": ("tamil",),
    "te": ("telugu",),
    "af": ("afrikaans",),
    "az": ("azerbaijani",),
    "bg": ("bulgarian", "bgaudio"),
    "bn": ("bengali",),
    "ca": ("catalan", "catala"),
    "fa": ("persian", "farsi"),
    "ga": ("irish",),
    "is": ("icelandic",),
    "ka": ("georgian",),
    "kn": ("kannada",),
    "lt": ("lithuanian",),
    "lv": ("latvian",),
    "ml": ("malayalam",),
    "mn": ("mongolian",),
    "mr": ("marathi",),
    "sk": ("slovak",),
    "sq": ("albanian",),
    "tl": ("tagalog",),
    "ur": ("urdu",),
    "uz": ("uzbek",),
    "vi": ("vietnamese",),
}
_CODE_BY_TOKEN = {token: code for code, tokens in _ALIASES.items() for token in tokens}
# A language and "dub" written as one word ("GERDUB", "HINDIDUB").
_CODE_BY_TOKEN |= {t + "dub": code for t, code in _CODE_BY_TOKEN.items() if len(t) > 2}
# Two letters are too often a word: Polish, Czech and Slovak releases tag them in capitals, and any
# of these counts beside a word for dubbing.
_SHORT_CODES = {"pl": "pl", "cz": "cs", "sk": "sk", "ua": "uk"}
_CAPITAL_TAGS = frozenset({"PL", "CZ", "SK"})
_DUB_WORDS = frozenset({"dub", "dubbed", "dubbing", "dabing", "lektor"})
# A short code and a word for dubbing written as one ("SKDUB", "CZDABING").
_CODE_BY_TOKEN |= {s + word: code for s, code in _SHORT_CODES.items() for word in _DUB_WORDS}
# Nationalities that group names, and titles after "the" or "a", hold more often than a dub tag.
_TITLE_NATIONALITIES = frozenset({"brazilian", "catalan", "georgian", "irish", "persian"})
# An anime-style name begins with its group in brackets: "[Group] Title". A web address there,
# or "[x]-[y]-", is what a repost puts before any name.
_ANIME_STYLE = re.compile(r"(?!\[[^\[\]]*\w\.(?!moe\])[a-z]{2})\[[^\[\]]+\][ _]*[^ _.\d-]", re.I)
# An anime file's checksum, or its episode's number in brackets: no repost adds either.
_ANIME_MARK = re.compile(r"\[(?:[0-9A-F]{8}|\d{2}(?:v\d)?)\]", re.I)
# What a film's name in an anime's style tags its subtitles with: no mark of an episode tells there.
_ANIME_SUBTITLE_TAGS = frozenset({"chs", "cht", "eng"})
# Tags that only ever mean a dubbed voice track, so they say what is heard wherever they stand.
_VOICE_TAGS = frozenset({"truefrench", "vf", "vff", "vfq", "vfi", "vf2"})
# What may follow the release group at the end of a name.
_AFTER_GROUP = re.compile(
    r"(?:[ ._]*\[[^\[\]]*\])*(?:\.(?:mkv|mp4|m4v|avi|ts|m2ts|nzb|torrent))?", re.I
)

# Tags that make a language a subtitle, not audio, when they sit next to it.
_SUBTITLE_WORDS = frozenset(
    {"sub", "subs", "subbed", "subtitle", "subtitles", "subtitled", "hc", "napisy", "titulky"}
    | {"hardsub", "hardsubs", "softsub", "softsubs", "multisub", "multisubs"}
)
# What a list of subtitle languages holds beside the tags: regions and the codes we do not read.
_LIST_WORDS = frozenset(
    {
        "en", "fr", "de", "es", "pt", "nl", "ru", "ar", "sv", "da", "fi", "br", "la", "latam", "419",
        "eu", "mx", "ca", "cn", "tw", "hk", "and", "ind", "id", "may", "msa", "vie", "tha", "nob",
        "nb", "dut", "nld", "cat", "hin", "tam", "tel", "mal", "est", "slv", "hrv", "srp", "ces",
        "slk", "ron",
    }
)  # fmt: skip
# Say that there are subtitles, not which: a language before one of these is heard.
_MANY_SUBTITLES = frozenset({"multisub", "multisubs"})
# These say what is heard, wherever they stand.
_AUDIO_TAGS = frozenset({"dualaudio", "multiaudio"})
# Tags that are subtitles on their own, whatever the surrounding tokens.
_SUBTITLE_ONLY = frozenset({"vostfr", "subfrench"})
_MULTI_WORDS = frozenset({"multi", "multiaudio", "multilang", "multilingual", "dualaudio"})
# Sonarr has no "dual" tag at all; here it counts as "Dual Audio", "Dual ENG SPA" or "DUAL".
_DUAL = "dual"
_MAX_NAME_LENGTH = 512

# An episode marker ends the series title; what follows it up to the first technical tag
# is the episode's own title, where a language word is a word and not an audio tag.
_EPISODE_MARKER = re.compile(r"s\d{1,4}(?:e\d{1,4})+|e\d{1,4}")
# Anime and daily releases tag their dubs straight after these, often with a word behind, so
# only "the" or "a" makes a language title text after one.
_LOOSE_MARKER = re.compile(
    r"(?<![a-z\d])(?:\d{1,2}(?:x(?!26[456])\d{2,3})+"  # "2x05", not "5.1x264"
    r"|(?:19|20)\d\d[ ._-](?:0[1-9]|1[0-2])[ ._-](?:0[1-9]|[12]\d|3[01])"  # a daily show's date
    r"|(?<=[ _.]-[ _.])(?!(?:19|20)\d\d)\d{2,4}(?:v\d)?"  # "Show - 05"
    r")(?![a-z\d])",
    re.I,
)
_EPISODE_TITLE_END = re.compile(
    r"\d{3,4}[pi]|[248]k|(?:19|20)\d{2}|dl|proper|repack|real|rerip|internal|web|webdl|webrip"
    r"|hdtv|pdtv|sdtv|bluray|bdrip|brrip|dvdrip|dvd|hdrip|remux|x26[45]|h26[45]|hevc|avc|xvid"
)

_TECHNICAL_SUFFIXES = ("mux", "rip", "scr", "dvd", "bd", "hd", "dl")

_TOKEN = re.compile(r"[A-Za-z0-9]+")

# Words that are release tags, never part of an episode title. When one follows a language
# tag, the language is audio.
_TECHNICAL_WORDS = frozenset(
    {
        # audio
        "ac3", "ac3d", "aac", "dts", "dd", "ddp", "eac3", "truehd", "atmos", "flac", "opus",
        "mp3", "av1", "ws", "dubbed", "dub", "dubbing", "dual", "audio", "dl", "multi",
        # picture
        "hdr", "hdr10", "hdr10plus", "hlg", "dv", "dovi", "sdr", "uhd", "fhd", "hd", "sd",
        "10bit", "8bit", "hq", "hybrid", "imax", "ntsc", "pal",
        # streaming services
        "nf", "amzn", "dsnp", "hmax", "atvp", "hulu", "pcok", "pmtp", "it", "max", "cr",
        # release flags
        "proper", "repack", "rerip", "internal", "real", "complete", "extended", "uncut",
        "remastered", "limited", "retail", "readnfo", "nfofix", "dirfix", "subforced",
        "sample", "web", "webdl", "webrip", "hdtv", "bluray", "bdrip", "dvdrip", "remux",
        "bdmux", "satrip", "dvdr", "dvdscr", "hddvd", "bdremux", "webdlrip", "uhdbd", "uhdrip",
        "webhd", "unrated", "directors", "theatrical", "hdlight", "anime", "divx", "dsr",
    }
)  # fmt: skip


def _is_dual_tag(tokens: list[str], i: int) -> bool:
    nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
    return tokens[i] == _DUAL and (nxt == "audio" or nxt in _CODE_BY_TOKEN)


def _is_bare_dual(text: str, matches: list[re.Match[str]], i: int) -> bool:
    """Whether "DUAL" stands alone, in capitals, with no title's word going on after it."""
    if matches[i].group() != _DUAL.upper():
        return False
    if i + 1 == len(matches):
        # After a hyphen at the very end it is the release group's name.
        return not text[: matches[i].start()].endswith("-")
    nxt = matches[i + 1]
    return text[nxt.start() - 1] == "-" or not _is_plain_word(nxt.group().lower())


def _is_plain_word(token: str) -> bool:
    """An ordinary word: letters only, and neither a subtitle tag nor a release tag.

    Source words come in many spellings (``WEBMux``, ``TVRip``, ``DLMux``), so a token that
    ends like one, or is one or two letters long, counts as a tag too.
    """
    return (
        token.isalpha()
        and len(token) > 2
        and token not in _SUBTITLE_WORDS
        and token not in _TECHNICAL_WORDS
        and not token.endswith(_TECHNICAL_SUFFIXES)
    )


def is_release_word(token: str) -> bool:
    """Whether a word, lower case and whole, tags a release: audio, picture, service or source."""
    return token in _TECHNICAL_WORDS


def names_a_language(token: str) -> bool:
    """Whether a word, lower case, is a language or says there are several."""
    return token in _CODE_BY_TOKEN or token in _MULTI_WORDS


def reads_as_title_word(token: str) -> bool:
    """Whether a word, lower case, is one an episode's title could hold: letters that are
    neither a release tag nor a language."""
    return (
        token.isalpha()
        and token not in _SUBTITLE_WORDS
        and token not in _TECHNICAL_WORDS
        and not token.endswith(_TECHNICAL_SUFFIXES)
        and not names_a_language(token)
    )


def _tag(tokens: list[str], written: list[str], i: int) -> str | None:
    """The language token *i* tags, MULTI for several, else None."""
    token = tokens[i]
    if token in _MULTI_WORDS:
        return MULTI
    if token in _SHORT_CODES and (
        written[i] in _CAPITAL_TAGS or _DUB_WORDS.intersection(tokens[max(i - 1, 0) : i + 2])
    ):
        return _SHORT_CODES[token]
    return _CODE_BY_TOKEN.get(token)


def _title_span(tokens: list[str], start: int) -> tuple[int, int]:
    """The token range holding the episode title that follows a marker ending before *start*."""
    while start < len(tokens) and re.fullmatch(r"e\d{1,4}", tokens[start]):
        start += 1
    end = next(
        (i for i in range(start, len(tokens)) if _EPISODE_TITLE_END.fullmatch(tokens[i])),
        len(tokens),
    )
    return start, end


def _episode_title_spans(
    tokens: list[str], starts: list[int], text: str
) -> tuple[tuple[int, int], tuple[int, int]]:
    """The episode title after ``SxxEyy`` or ``Exx``, and after any episode marker.

    Each is a token range, empty without such a marker. *starts* is where each token
    begins in *text*.
    """
    marker = next((i for i, t in enumerate(tokens) if _EPISODE_MARKER.fullmatch(t)), None)
    if marker is not None:
        span = _title_span(tokens, marker + 1)
        return span, span
    loose = _LOOSE_MARKER.search(text)
    if loose is None:
        return (0, 0), (0, 0)
    return (0, 0), _title_span(tokens, bisect_left(starts, loose.end()))


def _is_title_word(tokens: list[str], i: int, title: tuple[int, int]) -> bool:
    """Whether a language token is only a word of the episode's title ("S02E05.The.Irish")."""
    beside = (_DUB_WORDS | {"audio"}).intersection(tokens[max(i - 1, 0) : i + 2])
    if not title[0] <= i < title[1] or beside or tokens[i + 1 : i + 2] in (["dl"], ["ml"]):
        return False
    return tokens[i - 1] == "the" or (tokens[i - 1] == "a" and tokens[i] in _TITLE_NATIONALITIES)


def _listed_as_subtitles(
    tokens: list[str], tags: list[str | None], bracketed: list[bool]
) -> set[int]:
    """The tokens of the language lists that follow a word for subtitles, or lead up to one.

    After a word for many subtitles a list is in brackets or names several: "MULTiSUBS.FRENCH"
    says what is heard.
    """

    def of_the_list(i: int) -> bool:
        return 0 <= i < len(tokens) and (tags[i] is not None or tokens[i] in _LIST_WORDS)

    listed: set[int] = set()
    for k, token in enumerate(tokens):
        if token not in _SUBTITLE_WORDS:
            continue
        many = token in _MANY_SUBTITLES
        j = k + 1
        after: list[int] = []
        # A language with "dub" behind it, and nothing after that, is heard ("Multi-Subs ENG DUB").
        while of_the_list(j) and not (
            tokens[j + 1 : j + 2] and tokens[j + 1] in _DUB_WORDS and not any(tags[j + 2 : j + 3])
        ):
            after.append(j)
            j += 1
        if (
            not many
            or len(after) > 1
            or (after and (bracketed[after[0]] or tokens[j - 1] == "eng"))
        ):
            listed.update(after)
        # "ENG.Multi-Subs" alone says the same as "MultiSubs.ENG", which no dub is tagged by.
        if many and k and tokens[k - 1] == "eng" and not (k > 1 and tags[k - 2]):
            listed.add(k - 1)
        # With a language behind it the word opens a list: "ITA.SPA.Sub.Ita.Eng" keeps ITA.SPA.
        if many or (k + 1 < len(tokens) and tags[k + 1] is not None):
            continue
        j = k - 1
        while of_the_list(j):
            listed.add(j)
            j -= 1
    return listed


def _bare_dub(
    tokens: list[str], after_hyphen: list[bool], title: tuple[int, int], bracketed: list[bool]
) -> bool:
    """Whether "Dub" or "Dubbed" is a tag: not the group, nor a word of an episode's title."""
    if {"nl", "nordic"}.intersection(tokens):
        return False  # these name the dub's language
    for i, token in enumerate(tokens):
        if token not in ("dub", "dubbed") or (after_hyphen[i] and i == len(tokens) - 1):
            continue
        beside = [
            j for j in (i - 1, i + 1) if title[0] <= i < title[1] and title[0] <= j < title[1]
        ]
        if bracketed[i] or not any(reads_as_title_word(tokens[j]) for j in beside):
            return True
    return False


def _reads_as_anime(name: str, anime: bool | None) -> bool:
    """Whether a lone tag of *name* is read as an anime's. *anime* is what the show is known to
    be, or None, and then only the name's own marks can tell."""
    if not _ANIME_STYLE.match(name) or anime is False:
        return False
    return bool(anime or _ANIME_MARK.search(name) or _LOOSE_MARKER.search(name))


def parse_languages(
    name: str, title_end: int = 0, *, bare_dub: bool = True, anime: bool | None = None
) -> list[str]:
    """The audio languages a release name tags, in the order named, without repeats.

    ``["unknown"]`` when it tags none. A multi-audio or dual-audio tag adds ``"multi"``.
    A language written as a subtitle (``ENG.SUBS``, ``Sub.French``, ``VOSTFR``) is not audio.
    "Dub" or "Dubbed" with no language named is English, unless *bare_dub* is false.
    A lone German tag with ``DL`` adds ``"unknown"``: the original audio is on the release too.
    Between an episode marker (``S02E05``, ``2x05``, a date, ``- 05``) and the first technical
    tag a language word after "the", or a nationality such as "Irish" after "a", is title text,
    unless a dub word is beside it, ``DL`` or ``ML`` follows it, or it is in capitals where the
    name before it is not. A nationality that ends the name after a hyphen is the release group.
    After ``SxxEyy`` or ``Exx`` only, any other language word there is also read as part of an
    episode title when an ordinary word follows it, and that word is neither the last nor the
    group (``S01E04.Japanese.Garden.Party.1080p``). When unsure it counts: a wrong count
    refuses a good release, a missed dub grabs the wrong one.
    Only the text from ``title_end`` on is read, so a title such as "Quiet Chi Orchard"
    is not taken for a language; 0 reads the whole name. A name over 512 characters is
    refused as untrusted and gives ``["unknown"]``.
    """
    if len(name) > _MAX_NAME_LENGTH:
        return [UNKNOWN]
    text = name[title_end:]
    matches = list(_TOKEN.finditer(text))
    raw = [m.group().lower() for m in matches]
    # "dual" is a tag before an audio word or as "DUAL": rewrite it to a multi word, else drop it.
    # The "multi" of "Multi-Subs" and "Multiple Subtitle" says nothing of the sound.
    keep = [
        i
        for i, t in enumerate(raw)
        if (t != _DUAL or _is_dual_tag(raw, i) or _is_bare_dual(text, matches, i))
        and not (
            t in ("multi", "multiple") and raw[i + 1 : i + 2] and raw[i + 1] in _SUBTITLE_WORDS
        )
    ]
    # A bare "DUAL" says two languages; only "Dual Audio" is read as saying which.
    tokens = [
        raw[i] if raw[i] != _DUAL else "dualaudio" if _is_dual_tag(raw, i) else "multi"
        for i in keep
    ]
    # "Multi-Subs" and "Multiple Subtitle" say the same as "MultiSubs".
    tokens = [
        "multisubs" if t in _SUBTITLE_WORDS and i and raw[i - 1] in ("multi", "multiple") else t
        for i, t in zip(keep, tokens, strict=True)
    ]
    # A token written after a hyphen is the release group, not a word of an episode title.
    after_hyphen = [matches[i].start() > 0 and text[matches[i].start() - 1] == "-" for i in keep]
    sxe_title, any_title = _episode_title_spans(tokens, [matches[i].start() for i in keep], text)
    written = [matches[i].group() for i in keep]
    tags = [_tag(tokens, written, i) for i in range(len(tokens))]
    opened = [text[: matches[i].start()] for i in keep]
    bracketed = [sum(map(p.count, "[(")) > sum(map(p.count, "])")) for p in opened]
    listed = _listed_as_subtitles(tokens, tags, bracketed)
    found: list[str] = []
    i = 0
    while i < len(tokens):
        if tags[i] is None:
            i += 1
            continue
        # A run of language tags stands together: "Multi.German.English.Subs" are subtitles.
        end = i
        while end < len(tokens) and tags[end] is not None:
            end += 1
        in_episode_title = (
            sxe_title[0] <= i
            and end < sxe_title[1]
            and end < len(tokens) - 1
            and not after_hyphen[end]
            and _is_plain_word(tokens[end])
        )
        if not in_episode_title:
            for j in range(i, end):
                token, code = tokens[j], tags[j]
                if j in listed and token not in _AUDIO_TAGS:
                    continue
                group = (
                    token in _TITLE_NATIONALITIES
                    and after_hyphen[j]
                    and _AFTER_GROUP.fullmatch(text, matches[keep[j]].end())
                )
                capitals = written[j].isupper() and any(
                    c.islower() for c in name[: title_end + matches[keep[j]].start()]
                )
                title_word = not capitals and _is_title_word(tokens, j, any_title)
                if group or title_word:
                    continue
                if token not in _SUBTITLE_ONLY and code is not None and code not in found:
                    found.append(code)
        i = end
    if found == ["de"] and any(
        t == "dl" and (i == 0 or tokens[i - 1] != "web") for i, t in enumerate(tokens)
    ):
        found.append(UNKNOWN)
    # "Dual Audio" that names neither language is the original one and an English dub.
    if found == [MULTI] and "dualaudio" in tokens:
        found.append("en")
    if bare_dub and not found and _bare_dub(tokens, after_hyphen, any_title, bracketed):
        found = ["en"]
    # "[Group] Show [ENG]" most often says what its subtitles are in. A language written the
    # dotted way outside brackets is the sound's all the same.
    dotted = any(
        tags[j]
        and not bracketed[j]
        and "." in (text[matches[i].start() - 1 : matches[i].start()], text[matches[i].end() :][:1])
        for j, i in enumerate(keep)
    )
    said = {t for t, tag in zip(tokens, tags, strict=True) if tag}
    film = anime is None and _ANIME_STYLE.match(name) and said <= _ANIME_SUBTITLE_TAGS
    if (
        (_reads_as_anime(name, anime) or film)
        and not dotted
        and "ja" not in tags
        and not {MULTI, UNKNOWN}.intersection(found)
        and not any(
            "dub" in t or "audio" in t or t in _DUB_WORDS or t in _VOICE_TAGS for t in tokens
        )
    ):
        return [UNKNOWN]
    return found or [UNKNOWN]
