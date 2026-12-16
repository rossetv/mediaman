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
_ROWS_MOST = 5
_ROW_TITLE_LEN = 60
#: Titles of the person's own a row's line under its title names: "Like A and B".
_ROW_LIKE_MOST = 2
#: The row of titles that no row the model gave holds.
LEFTOVER_ROW = "More picks"
_HERO_MOST = 5
_REWORDINGS_MOST = 3
_REWORDING_LEN = 60
#: Titles of their own, played or liked, fewer than which a personal ask cannot follow them.
_THIN_BELOW = 3
#: TMDB's genre of animation; with a Japanese origin, a show of it is anime.
_ANIMATION = 16
# A row named after one title: "More like Alibi", "Because you watched Alibi", "For fans of
# Alibi", "In the spirit of Alibi", "If you liked Alibi".
_ONE_TITLE_RE = re.compile(
    r"^(?:\w+\s+)?like\b|^because\b|^for fans of\b|^in the spirit of\b|^if you (?:like|love|enjoy)",
    re.IGNORECASE,
)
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
    #: A show TMDB has as animation of Japanese origin.
    anime: bool


class AnswerRow(TypedDict):
    title: str
    #: "Like A and B": titles of the person's own the row follows from; empty when none.
    sub: str
    #: Something new to them, beside what they asked for.
    fresh: bool
    #: Its titles by TMDB ref ("tmdb-movie-12"), in the model's order.
    titles: list[str]


class AssistAnswer(TypedDict):
    titles: list[AnswerTitle]
    chips: list[str]
    instead: list[str]
    #: A few words over the titles. An answer kept from before it was given has none.
    heading: str | None
    #: The titles grouped by style, each title in one; none when the model grouped none.
    rows: list[AnswerRow]
    #: The best fits by TMDB ref, best first.
    hero: list[str]
    #: Asked about the asker, who has too little history for it to follow.
    thin: bool
    #: Other ways to ask the same wish.
    rewordings: list[str]


def instructions(titles: int) -> str:
    """What every call for an answer of up to *titles* titles is told; the question and the
    person come after it."""
    return f"""{ROLE}

Answer with up to {titles} titles, each row's best fit first.
- Only real, released movies and TV shows that you are sure exist. Never invent one to fill a gap.
- Every title must fit all of what is asked. Fewer titles, or none, is better than a poor fit.
- No adult titles. At most two of one franchise. Nothing under "disliked" and little like it.
- "reason" is one plain British English sentence of at most 90 characters that says how this title fits what is asked, specific to it. No hype, no plot past the set-up, and nothing about the reader.
- Group the titles into 2 to 5 rows by style, each row a style or sub-style within what is asked, and add at most one row of something new beside it, with "fresh" true. Give each row before its titles.
- A row's "title" is at most 50 characters and names the style, such as "More dry workplace comedies" or "Slow-burn space thrillers"; a fresh row's starts "Something new: ", such as "Something new: Nordic crime dramas". Never name a row after one title, as "More like <title>" does.
- A row's "like" is up to two titles the asker's own lists name that the row follows from, when told to give them; else [].
- Every title gives "row", the number of its row, and "hero": 1 to 5 for the five best fits of all, 1 the best, else 0.
- Also give 3 or 4 chips: short ways (2 to 4 words) to narrow this answer, such as "Under 100 minutes" or "Funnier".
- Also give one heading: a plain title of at most 50 characters for the titles you give, such as "Netflix originals worth your time".
- Also give 2 or 3 rewordings: other ways of at most 60 characters to ask the same wish that might find better titles.
- If no title fits, give instead 2 or 3 simpler searches, each the same wish with one part dropped.
Return one JSON object and nothing else:
{{"items":[{{"kind":"heading","text":"..."}},{{"kind":"row","row":1,"title":"...","like":[],"fresh":false}},{{"kind":"title","title":"official English title","year":2017,"media_type":"movie","reason":"...","row":1,"hero":1}},{{"kind":"chip","text":"..."}},{{"kind":"reword","text":"..."}},{{"kind":"instead","text":"..."}}]}}
"media_type" is "movie" or "tv". "year" is the first release year."""


INTEGER: dict[str, object] = {"type": "integer"}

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
                    "row": INTEGER,
                    "hero": INTEGER,
                }
            ),
            closed(
                {
                    "kind": {"type": "string", "enum": ["row"]},
                    "row": INTEGER,
                    "title": STRING,
                    "like": {"type": "array", "items": STRING},
                    "fresh": {"type": "boolean"},
                }
            ),
            closed(
                {
                    "kind": {"type": "string", "enum": ["heading", "chip", "reword", "instead"]},
                    "text": STRING,
                }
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


def _personal(question: Question, taste: Taste) -> bool:
    """Whether *question* is answered from the asker's own taste."""
    has_taste = bool(taste.fields()) or bool(taste.portrait)
    return not question.like and has_taste and is_personal(question.text)


def is_thin(question: Question, taste: Taste) -> bool:
    """Whether *question* is about the asker, who has too little history for it to follow."""
    if question.like or not is_personal(question.text) or taste.portrait:
        return False
    return len({*taste.played, *taste.liked}) < _THIN_BELOW


def _prompt(question: Question, taste: Taste) -> str:
    data: dict[str, object] = {**taste.fields()}
    portrait = _bounded(taste.portrait) if taste.portrait else ""
    has_taste = bool(data) or bool(portrait)
    personal = _personal(question, taste)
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
                '"Because you watched <title>:" for one under "played". Give each row its "like"'
                ' from under "liked" and "played".'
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


def _texts(
    items: list[dict[str, object]], kind: str, max_len: int, most: int = _MAX_CHIPS
) -> list[str]:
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
    return list(found.values())[:most]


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
        #: The row and hero rank the model gave each title checked, by its place.
        self._placed: dict[int, tuple[int | None, int]] = {}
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
                self._placed[at] = (_number(item.get("row")), _number(item.get("hero")) or 0)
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

    def placed(self) -> dict[str, tuple[int | None, int]]:
        """By TMDB ref, the row and hero rank of each title found, as its first place gave."""
        with self._lock:
            found: dict[str, tuple[int | None, int]] = {}
            for at in sorted(self._checked):
                found.setdefault(title_ref(self._checked[at]), self._placed[at])
        return found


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
    rows, hero = _grouped(items, titles, checks.placed(), question, known)
    answer = AssistAnswer(
        titles=titles,
        chips=_texts(items, "chip", _CHIP_LEN) if titles else [],
        instead=[] if titles else _texts(items, "instead", 60),
        heading=_heading(items) if titles else None,
        rows=rows,
        hero=hero,
        thin=is_thin(question, known),
        rewordings=_rewordings(items, question),
    )
    if titles and not (answer["chips"] and answer["heading"]):
        logger.info(
            "Search answer came back with %s", "no chips" if not answer["chips"] else "no heading"
        )
    return answer


def title_ref(title: AnswerTitle) -> str:
    """*title* as its card names it."""
    return f"tmdb-{title['media_type']}-{title['tmdb_id']}"


def _number(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _rewordings(items: list[dict[str, object]], question: Question) -> list[str]:
    """The other ways to ask that the model gave, the question itself left out."""
    asked = question.text.casefold().strip()
    found = _texts(items, "reword", _REWORDING_LEN, most=_REWORDINGS_MOST + 1)
    return [t for t in found if t.casefold() != asked][:_REWORDINGS_MOST]


def _row_line(said: object, question: Question, taste: Taste) -> str:
    """ "Like A and B" of the titles *said* that are the asker's own, for a question about them."""
    if not _personal(question, taste) or not isinstance(said, list):
        return ""
    theirs = [*taste.liked, *taste.played]
    named: dict[str, str] = {}
    for value in said:
        title = checked_line(value, _TITLE_LEN)
        if title and _is_one_of(title, theirs):
            named.setdefault(title.casefold(), title)
    shown = list(named.values())[:_ROW_LIKE_MOST]
    return f"Like {' and '.join(shown)}" if shown else ""


def _grouped(
    items: list[dict[str, object]],
    titles: list[AnswerTitle],
    placed: dict[str, tuple[int | None, int]],
    question: Question,
    taste: Taste,
) -> tuple[list[AnswerRow], list[str]]:
    """The rows of *titles*, each title in one, and the best of them by TMDB ref, best first.
    Up to _ROWS_MOST rows of a style and one of something new are kept; the titles of a row
    left out, or of none, stand in a row before the new one. No rows when none was kept."""
    style: dict[int, AnswerRow] = {}
    fresh: dict[int, AnswerRow] = {}
    for item in items:
        number = _number(item.get("row"))
        if item.get("kind") != "row" or number is None or number in style or number in fresh:
            continue
        title = checked_line(item.get("title"), _ROW_TITLE_LEN)
        if title is None or _ONE_TITLE_RE.search(title):
            continue
        new = item.get("fresh") is True
        kept = fresh if new else style
        if len(kept) < (1 if new else _ROWS_MOST):
            line = "" if new else _row_line(item.get("like"), question, taste)
            kept[number] = AnswerRow(title=title, sub=line, fresh=new, titles=[])
    if not (style or fresh):
        return [], _hero(titles, placed)
    rows = {**style, **fresh}
    left = AnswerRow(title=LEFTOVER_ROW, sub="", fresh=False, titles=[])
    for t in titles:
        number = placed.get(title_ref(t), (None, 0))[0]
        row = rows.get(number, left) if number is not None else left
        row["titles"].append(title_ref(t))
    grouped = [r for r in [*style.values(), left, *fresh.values()] if r["titles"]]
    return ([] if grouped == [left] else grouped), _hero(titles, placed)


def _hero(titles: list[AnswerTitle], placed: dict[str, tuple[int | None, int]]) -> list[str]:
    """The titles the model ranked best, by TMDB ref, best first."""
    ranks = [(placed.get(title_ref(t), (None, 0))[1], at) for at, t in enumerate(titles)]
    return [title_ref(titles[at]) for rank, at in sorted(ranks) if rank > 0][:_HERO_MOST]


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
    genres, origin = best.get("genre_ids"), best.get("origin_country")
    animated = (isinstance(genres, list) and _ANIMATION in genres) or "Animation" in meta["genres"]
    japanese = best.get("original_language") == "ja" or (
        isinstance(origin, list) and "JP" in origin
    )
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
        anime=kind == "tv" and animated and japanese,
    )
