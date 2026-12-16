"""Titles for a person's question, or like a title they chose, or both: the model proposes,
TMDB says which of them are real."""

from __future__ import annotations

import json
import logging
import math
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from typing import TypedDict

import requests

from mediaman.services.ai.call import ask
from mediaman.services.ai.options import option
from mediaman.services.infra import SafeHTTPError
from mediaman.services.media_meta.tmdb import TmdbClient, year_of
from mediaman.services.openai.client import _title_hostile
from mediaman.services.openai.recommendations.enrich import _exact_result
from mediaman.services.openai.recommendations.prompts import (
    MEDIA_TYPE,
    ROLE,
    STRING,
    YEAR,
    closed,
    items_schema,
    strip_season_suffix,
)
from mediaman.services.openai.recommendations.reasons import names_any
from mediaman.services.watch_catalog import (
    TitleNotFound,
    TmdbUnavailable,
    details,
    normalise_title,
)

from .taste import Taste, checked_line, clean_list, clean_text, data_block, words

logger = logging.getLogger(__name__)

#: TMDB checks of one answer at once, each a search and the details of what it found. At 1
#: they run one after another in the run's own thread.
CHECKERS = 6
_MAX_CHIPS = 4
_CHIP_LEN = 32
_HEADING_LEN = 60
_REASON_LEN = 140
_TITLE_LEN = 200
#: The most characters of a person's taste portrait one prompt holds, about 750 tokens.
PORTRAIT_MAX_LEN = 3000
# Seconds the TMDB checks of one answer may take, and failures before it is left alone.
_CHECK_S = 30.0
_FAILURES_MAX = 2
# How long the wait for a check lasts before a stop is looked for again.
_POLL_S = 0.25
# A question about the asker ("films I would like", "something like what we watched").
_PRONOUNS = frozenset({"i", "me", "my", "mine", "myself", "we", "our", "ours"})
_WORD_RE = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?")
# Words a roman numeral follows: "World War I", "Episode I".
_NUMBERED = frozenset({"part", "episode", "chapter", "war", "volume", "vol", "book", "act"})
# "Because you liked Alibi: ...": a claim of what the person liked, or else played. A title
# may hold ": " too.
_LEAD_RE = re.compile(r"^because you(?:'ve| have)? (?P<how>\w+) ", re.IGNORECASE)
_LIKED = frozenset({"liked", "loved", "enjoyed", "adored", "rated"})
_COLON_RE = re.compile(r"\s*:\s+")
# Where a lead without a colon may end: "Because you liked Alibi, a ..." or "... Alibi – a ...".
_CUT_RE = re.compile(r"\s*,\s+|\s+[-–—]\s+")


def is_personal(text: str) -> bool:
    """Whether *text* speaks of the asker; a pronoun that is part of a title does not count:
    a capitalised one after "like" ("films like Me Before You") or a numeral ("World War I",
    "Rocky I")."""
    found = _WORD_RE.findall(text)
    for at, word in enumerate(found):
        head, _, tail = word.partition("'")
        if head.casefold() not in _PRONOUNS:
            continue
        before = found[at - 1] if at else ""
        # "I" is capitalised wherever it stands, so it says nothing of a title.
        if before.casefold() == "like" and head[:1].isupper() and head != "I":
            continue
        numeral = word == "I" and (
            before.casefold() in _NUMBERED or (at == len(found) - 1 and before[:1].isupper())
        )
        if not numeral:
            return True
    return False


@dataclass(frozen=True, slots=True)
class Question:
    """What is asked: *text* in the person's words, titles like *like*, or a question that
    names *like*. *refine* is a chip of the answer whose titles are *narrowing*."""

    text: str = ""
    like: str = ""
    like_year: int | None = None
    like_key: tuple[str, int | None] | None = None
    refine: str = ""
    narrowing: tuple[str, ...] = ()
    #: Titles left out of the answer by (kind, TMDB id): of a personal question, those played.
    skip: frozenset[tuple[str, int]] = frozenset()
    #: As *skip*, by (kind, normalised title), for those TMDB was never matched to.
    skip_titles: frozenset[tuple[str, str]] = frozenset()
    #: The titles of the answer given before, when others are asked for.
    shown: tuple[str, ...] = ()


class AnswerTitle(TypedDict):
    media_type: str
    tmdb_id: int
    title: str
    year: int | None
    poster_path: str | None
    vote_average: float | None
    minutes: int | None
    season_count: int | None
    genre: str | None
    reason: str
    #: The "Because you liked <title>" *reason* starts with, kept as it names one of theirs.
    reason_lead: str | None


class AssistAnswer(TypedDict):
    titles: list[AnswerTitle]
    chips: list[str]
    instead: list[str]
    #: A few words over the titles. An answer kept from before it was given has none.
    heading: str | None


def instructions(titles: int) -> str:
    """What every call for an answer of up to *titles* titles is told; the question and the
    person come after it."""
    return f"""{ROLE}

Answer with up to {titles} titles, the best fit first.
- Only real, released movies and TV shows that you are sure exist. Never invent one to fill a gap.
- Every title must fit all of what is asked. Fewer titles, or none, is better than a poor fit.
- No adult titles. At most two of one franchise. Nothing under "disliked" and little like it.
- "reason" is one plain British English sentence of at most 90 characters that says how this title fits what is asked, specific to it. No hype, no plot past the set-up, and nothing about the reader.
- Also give 3 or 4 chips: short ways (2 to 4 words) to narrow this answer, such as "Under 100 minutes" or "Funnier".
- Also give one heading: a plain title of at most 50 characters for the titles you give, such as "Netflix originals worth your time".
- If no title fits, give instead 2 or 3 simpler searches, each the same wish with one part dropped.
Return one JSON object and nothing else:
{{"items":[{{"kind":"heading","text":"..."}},{{"kind":"title","title":"official English title","year":2017,"media_type":"movie","reason":"..."}},{{"kind":"chip","text":"..."}},{{"kind":"instead","text":"..."}}]}}
"media_type" is "movie" or "tv". "year" is the first release year."""


SCHEMA = items_schema(
    {
        "anyOf": [
            closed(
                {
                    "kind": {"type": "string", "enum": ["title"]},
                    "title": STRING,
                    "year": YEAR,
                    "media_type": MEDIA_TYPE,
                    "reason": STRING,
                }
            ),
            closed(
                {"kind": {"type": "string", "enum": ["heading", "chip", "instead"]}, "text": STRING}
            ),
        ]
    }
)


def _bounded(portrait: str) -> str:
    """*portrait* held to PORTRAIT_MAX_LEN by leaving out its last lanes; its markers, what to
    avoid, the appetite for a stretch and the person's own note are always kept."""
    if len(portrait) <= PORTRAIT_MAX_LEN:
        return portrait
    *head, end = portrait.split("\n")
    markers, body = head[:2], head[2:]
    lanes = [line for line in body if line.startswith("- ")]
    rest = [line for line in body if not line.startswith("- ")]
    size = sum(len(line) + 1 for line in [*markers, *rest]) + len(end)
    kept: list[str] = []
    for lane in lanes:
        size += len(lane) + 1
        if size > PORTRAIT_MAX_LEN:
            break
        kept.append(lane)
    return "\n".join([*markers, *kept, *rest, end])


def _prompt(question: Question, taste: Taste) -> str:
    data: dict[str, object] = {**taste.fields()}
    portrait = _bounded(taste.portrait) if taste.portrait else ""
    has_taste = bool(data) or bool(portrait)
    personal = not question.like and has_taste and is_personal(question.text)
    if question.like and question.text:
        data["question"] = clean_text(question.text)
        data["title"] = clean_list([question.like])
        data["year"] = question.like_year
        wish = (
            'Find movies and TV shows for the wish under "question". It names the title under '
            '"title": find titles like it, in what makes it itself. Leave it out.'
        )
    elif question.like:
        data["title"] = clean_list([question.like])
        data["year"] = question.like_year
        wish = 'Find titles like the one under "title", in what makes it itself. Leave it out.'
    elif personal:
        data["question"] = clean_text(question.text)
        wish = (
            'Find movies and TV shows for the wish under "question". It is about the asker: '
            'build the answer from their own lists, newest first. Follow what is under "liked" '
            'and "played"; stay away from what is under "disliked" and "abandoned". Leave out '
            'every title under "played".'
        )
        if data.get("liked") or data.get("played"):
            wish += (
                ' Here a "reason" may speak of the reader: each starts with the title of theirs '
                'it follows from, as "Because you liked <title>:" for one under "liked" or '
                '"Because you watched <title>:" for one under "played".'
            )
        if portrait:
            wish += (
                " Their taste portrait sums up their taste as lanes: draw the answer from across"
                " its lanes, about in their shares, not from one title, and keep away from what"
                " it says to avoid."
            )
    else:
        data["question"] = clean_text(question.text)
        wish = 'Find movies and TV shows for the wish under "question".'
    if question.refine:
        data["narrow_to"] = clean_list([question.refine])
        data["answered"] = clean_list(question.narrowing)
        wish += (
            ' It was answered with "answered". Narrow it to "narrow_to": keep those that fit '
            "and add others that do."
        )
    if question.shown:
        data["shown"] = clean_list(question.shown)
        wish += ' The titles under "shown" were offered already: give others.'
    if has_taste and not personal:
        wish += (
            " The other lists and any taste portrait are the asker's own taste: use them only to"
            " choose between fits."
        )
    return f"{wish}\n{data_block(data)}" + (f"{portrait}\n" if portrait else "")


def _texts(items: list[dict[str, object]], kind: str, max_len: int) -> list[str]:
    found: dict[str, str] = {}
    refused: list[object] = []
    for item in items:
        if item.get("kind") != kind:
            continue
        if text := checked_line(item.get("text"), max_len):
            found.setdefault(text.casefold(), text)
        else:
            refused.append(item.get("text"))
    if refused:
        logger.info(
            "Search answer left out %d %s that may not be shown: %r", len(refused), kind, refused
        )
    return list(found.values())[:_MAX_CHIPS]


def _year(value: object) -> int | None:
    valid = isinstance(value, int) and not isinstance(value, bool) and 1880 <= value <= 2100
    return value if valid else None  # type: ignore[return-value]


class _Stopped(Exception):
    """The run was stopped while the model was answering."""


class _Failed(Exception):
    """TMDB failed too often for the answer to be checked."""


class _Checks:
    """The TMDB checks of one answer's titles, each begun as its title arrives, kept in the
    model's order; at most *CHECKERS* at once, or one after another in the caller's thread."""

    def __init__(
        self,
        client: TmdbClient,
        question: Question,
        taste: Taste,
        clock: Callable[[], float],
        stopped: Callable[[], bool],
        found_so_far: Callable[[list[AnswerTitle]], None],
        titles: int,
    ) -> None:
        self._client, self._question, self._taste = client, question, taste
        self._titles = titles
        # *stopped* may read the run's own database connection: it is called in its thread only.
        self._clock, self._stopped, self._found_so_far = clock, stopped, found_so_far
        self._pool = (
            ThreadPoolExecutor(max_workers=CHECKERS, thread_name_prefix="assist-check")
            if CHECKERS > 1
            else None
        )
        self._lock = threading.Lock()
        self._taken: set[str] = set()
        self._checked: dict[int, AnswerTitle] = {}
        self._going: set[Future[None]] = set()
        self._waiting: list[tuple[int, dict[str, object]]] = []
        self.failures = 0
        self.ends_at = math.inf
        #: Set by the run's own thread: the run's stop can be read only there.
        self.stop = threading.Event()

    def take(self, item: dict[str, object]) -> None:
        """Begin the check of *item*, when it is a title not taken before and there is room."""
        if item.get("kind", "title") != "title":
            return
        named = json.dumps(item, sort_keys=True, default=str)
        if (
            named in self._taken
            or len(self._taken) >= self._titles
            or self.failures >= _FAILURES_MAX
        ):
            return
        if self._pool is None and self._clock() >= self.ends_at:
            return
        at = len(self._taken)
        self._taken.add(named)
        if self._pool is None:
            self._check(at, item)
            return
        self._waiting.append((at, item))
        self.start()

    def start(self) -> None:
        """Begin the checks waiting, while fewer than *CHECKERS* are going. Only the run's own
        thread begins one, so none begins after it has seen a stop."""
        if self._pool is None or self.stop.is_set():
            return
        if self._waiting and self._stopped():
            self.stop.set()
            return
        while self._waiting and len(self.going()) < CHECKERS:
            at, item = self._waiting.pop(0)
            with self._lock:
                self._going.add(self._pool.submit(self._check, at, item))

    def _check(self, at: int, item: dict[str, object]) -> None:
        """Check *item* and keep what TMDB found: its future ends only once that is kept."""
        # A check that waited its turn past a stop asks TMDB nothing.
        if self.stop.is_set():
            return
        try:
            title = _checked(self._client, item, self._question)
        except (SafeHTTPError, requests.RequestException, ValueError, TmdbUnavailable):
            self._failed()
            return
        except Exception:
            logger.exception("Search answer check of a title broke")
            self._failed()
            return
        if title is None or _skipped(title, self._question):
            return
        reason, lead = _honest(title["reason"], self._taste)
        if not reason:
            return
        title["reason"], title["reason_lead"] = reason, lead
        with self._lock:
            if not self.stop.is_set():
                self._checked[at] = title
                self._found_so_far(_in_order(self._checked))

    def _failed(self) -> None:
        # Counted as checks end, so the first two to fail end it, whichever they are.
        with self._lock:
            self.failures += 1

    def going(self) -> set[Future[None]]:
        """The checks not yet ended, however each ended."""
        with self._lock:
            self._going = {f for f in self._going if not f.done()}
            return set(self._going)

    def waiting(self) -> bool:
        return bool(self._waiting)

    def close(self) -> list[AnswerTitle]:
        """The titles found so far; a check still running ends on its own, and counts no more."""
        self.stop.set()
        with self._lock:
            titles = _in_order(self._checked)
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)
        return titles


def make_answer(
    conn: sqlite3.Connection,
    client: TmdbClient,
    question: Question,
    taste: Callable[[], Taste],
    *,
    secret_key: str,
    stopped: Callable[[], bool],
    clock: Callable[[], float] = time.monotonic,
    stage: Callable[[str], None] = lambda _: None,
    found_so_far: Callable[[list[AnswerTitle]], None] = lambda _: None,
) -> AssistAnswer | None:
    """The answer to *question*; None when TMDB could not be asked, or it was *stopped*.
    No titles at all means nothing real fits. Raises AIUnavailable when the model gave
    no answer. *stage* is told each step as it begins: "taste", "choosing", "checking".
    *found_so_far* is told the titles checked so far, in the model's order, as they come:
    each title is checked as soon as the model has given it."""
    stage("taste")
    known = taste()
    prompt = _prompt(question, known)
    if stopped():
        return None
    stage("choosing")
    most = option(conn, "ai_answer_titles")
    checks = _Checks(client, question, known, clock, stopped, found_so_far, most)

    def listening() -> None:
        if stopped():
            checks.stop.set()
            raise _Stopped
        if checks.failures >= _FAILURES_MAX:
            raise _Failed

    def heard(item: dict[str, object]) -> None:
        listening()
        checks.take(item)

    try:
        try:
            items = ask(
                "answer",
                instructions(most),
                prompt,
                conn,
                secret_key=secret_key,
                schema=SCHEMA,
                on_item=heard,
                on_event=listening,
            )
        except (_Stopped, _Failed):
            return None
        if stopped():
            return None
        stage("checking")
        checks.ends_at = clock() + _CHECK_S
        # What was not given while the answer came, such as all of it with web search on.
        for item in items:
            checks.take(item)
        while checks.failures < _FAILURES_MAX:
            if stopped():
                checks.stop.set()
                return None
            if clock() >= checks.ends_at:
                break
            checks.start()
            going = checks.going()
            if not going and not checks.waiting():
                break
            timeout = min(_POLL_S, max(0.0, checks.ends_at - clock()))
            wait(going, timeout=timeout, return_when=FIRST_COMPLETED)
        if stopped():
            return None
    finally:
        titles = checks.close()
    if checks.failures and not titles:
        return None
    answer = AssistAnswer(
        titles=titles,
        chips=_texts(items, "chip", _CHIP_LEN) if titles else [],
        instead=[] if titles else _texts(items, "instead", 60),
        heading=_heading(items) if titles else None,
    )
    if titles and not (answer["chips"] and answer["heading"]):
        logger.info(
            "Search answer came back with %s", "no chips" if not answer["chips"] else "no heading"
        )
    return answer


def _heading(items: list[dict[str, object]]) -> str | None:
    said = next((i.get("text") for i in items if i.get("kind") == "heading"), None)
    return checked_line(said, _HEADING_LEN)


def _in_order(checked: dict[int, AnswerTitle]) -> list[AnswerTitle]:
    """The titles found, in the order the model gave them, each once."""
    seen: dict[tuple[str, int], AnswerTitle] = {}
    for at in sorted(checked):
        seen.setdefault((checked[at]["media_type"], checked[at]["tmdb_id"]), checked[at])
    return list(seen.values())


def _skipped(title: AnswerTitle, question: Question) -> bool:
    kind = title["media_type"]
    named = (kind, normalise_title(title["title"]))
    return (kind, title["tmdb_id"]) in question.skip or named in question.skip_titles


def _honest(reason: str, taste: Taste) -> tuple[str, str | None]:
    """*reason* without a "Because you liked <title>" lead that names no title of the person's
    own: one they liked for "liked", one they played for "watched" and the like; and the lead
    when it was kept. Empty when nothing is left of it."""
    lead = _LEAD_RE.match(reason)
    if lead is None:
        return reason, None
    theirs = taste.liked if lead["how"].casefold() in _LIKED else taste.played
    after = reason[lead.end() :]
    colons = list(_COLON_RE.finditer(after))
    # Not the shape asked for, or a title that holds ": " itself: the title ends at a comma or a
    # dash, if anywhere.
    commas = list(_CUT_RE.finditer(after))
    cuts = colons or commas
    # The last that names one of theirs: a title may hold ": " or ", " too.
    for cut in [*reversed(colons), *reversed(commas)]:
        if _is_one_of(after[: cut.start()], theirs):
            return reason, reason[: lead.end() + cut.start()]
    if colons:
        rest = after[colons[-1].end() :]
    elif names_any(reason, theirs):
        return reason, None
    else:
        # Only the lead goes: up to where it ends, or the words that make it.
        rest = after[cuts[0].end() :] if cuts else after
    return (rest[:1].upper() + rest[1:] if words(rest) else ""), None


def _is_one_of(named: str, titles: Sequence[str]) -> bool:
    """Whether *named* is one of *titles*, as a reason would spell it: each names the other."""
    # Not where a sentence begins, where a title of one word names nothing.
    said = "Because of {}"
    return any(
        names_any(said.format(named), [title]) and names_any(said.format(title), [named])
        for title in titles
    )


def _checked(client: TmdbClient, item: dict[str, object], question: Question) -> AnswerTitle | None:
    """The title the model named as TMDB knows it; None when it is not real, is the one the
    others should be like, or has no reason that may be shown."""
    # Only what TMDB is asked for: the name shown is TMDB's.
    name, year = str(item.get("title") or "").strip(), _year(item.get("year"))
    reason = checked_line(item.get("reason"), _REASON_LEN)
    kind = item.get("media_type")
    if len(name) > _TITLE_LEN or _title_hostile(name) or not reason or kind not in ("movie", "tv"):
        return None
    kind = str(kind)
    if kind == "tv":
        name = strip_season_suffix(name) or name
    best = None
    for asked_year in dict.fromkeys((year, None)):
        results = client.search_results_or_raise(name, year=asked_year, media_type=kind)
        best = _exact_result(results, name, year)
        if best is not None:
            break
    if best is None:
        return None
    tmdb_id = best.get("id")
    released = year_of(best.get("release_date") or best.get("first_air_date"))
    # Of two titles of one name the reason was written for one.
    if not isinstance(tmdb_id, int) or (year and released and abs(year - released) > 1):
        return None
    title = str(best.get("title") or best.get("name") or "")
    if question.like_key is not None:
        like_kind, like_id = question.like_key
        if kind == like_kind and (
            tmdb_id == like_id or normalise_title(title) == normalise_title(question.like)
        ):
            return None
    try:
        # Not behind the gate of requests that wait on TMDB: nobody's request waits here.
        meta = details(client, kind, tmdb_id, background=True)
    except TitleNotFound:
        return None
    poster, vote = best.get("poster_path"), best.get("vote_average")
    return AnswerTitle(
        media_type=kind,
        tmdb_id=tmdb_id,
        title=title,
        year=released,
        poster_path=poster if isinstance(poster, str) else None,
        vote_average=float(vote) if isinstance(vote, int | float) else None,
        minutes=meta["runtime_min"],
        season_count=meta["season_count"],
        genre=next(iter(meta["genres"]), None),
        reason=reason,
        reason_lead=None,
    )
