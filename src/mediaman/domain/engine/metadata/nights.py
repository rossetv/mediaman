"""The night each episode aired, as those who post a show by date name it.

A show on after midnight belongs to the night before: TVmaze lists it so, while TMDB gives the day
after for some shows and the night for others, and a show may move from one slot to the other. The
two also number their seasons differently and each lacks an episode the other has, so TMDB's dates
are laid over TVmaze's nights as they stand and a day earlier, never number by number, and the
way that fits is taken, for each stretch of the show.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from itertools import islice, pairwise

from mediaman.domain.engine.metadata.types import EpisodeInfo

#: What it costs a stretch to end between two nights, and to end where TVmaze has the show move
#: over midnight or has nothing near.
_TURN, _FREE_TURN = 3.0, 0.1
#: What a night a day earlier costs where TVmaze has the show on before midnight.
_EVENING = 0.1
#: The most that nights TVmaze has between two episodes cost.
_SKIPPED = 2
#: By how much one way must fit better than the other to be taken: a single episode that either
#: source lacks makes a difference of one.
_CLEAR = 1.5
#: How far from any night TVmaze has the ones around it still say how a day is dated.
_NEAR = timedelta(days=14)


def nights_aired(
    ours: Sequence[EpisodeInfo],
    theirs: Sequence[EpisodeInfo],
    title_of: Callable[[EpisodeInfo], str | None],
) -> list[str | None]:
    """The night each of *ours*, TMDB's episodes, aired, by *theirs*, TVmaze's; None where that is
    unsure. *title_of* gives an episode's title to compare, None for one that says nothing."""
    dated = [_day(e.air_date_utc) for e in ours]
    order = sorted(
        (day, e.season_number, e.episode_number, at)
        for at, (e, day) in enumerate(zip(ours, dated, strict=True))
        if day is not None and e.season_number > 0
    )
    fit = _Fit(theirs, title_of)
    shifts = fit.shifts([(day, title_of(ours[at])) for day, _, _, at in order])
    shift_of = {at: shift for (*_, at), shift in zip(order, shifts, strict=True)}
    days = [day for day, *_ in order]
    nights: list[str | None] = []
    for at, (ep, day) in enumerate(zip(ours, dated, strict=True)):
        shift = shift_of.get(at, 0)
        if day is not None and ep.season_number == 0 and days:
            # A special goes by the episode aired nearest to it.
            near = bisect_left(days, day)
            around = [n for n in (near - 1, near) if 0 <= n < len(days)]
            shift = shifts[min(around, key=lambda n: abs((days[n] - day).days))]
        known = day is not None and shift is not None
        nights.append(str(day - timedelta(days=shift or 0)) if day and known else None)
    return nights


class _Fit:
    """How well days fit TVmaze's nights."""

    def __init__(
        self, theirs: Sequence[EpisodeInfo], title_of: Callable[[EpisodeInfo], str | None]
    ) -> None:
        listed = [(day, e) for e in theirs if (day := _day(e.aired_on)) is not None]
        self._held = Counter(day for day, _ in listed)
        self._regular = sorted({day for day, e in listed if e.season_number > 0})
        self._late: dict[date, bool] = {}
        self._titles: dict[date, set[str]] = defaultdict(set)
        for day, e in listed:
            self._late[day] = e.after_midnight or self._late.get(day, False)
            if title := title_of(e):
                self._titles[day].add(title)
        self._nights = sorted(self._late)
        self._days: list[date] = []

    def _beside(self, night: date) -> tuple[date | None, date | None]:
        """The last night TVmaze has up to that one, and the first after it."""
        at = bisect_right(self._nights, night)
        return (
            self._nights[at - 1] if at else None,
            self._nights[at] if at < len(self._nights) else None,
        )

    def _is_told(self, night: date) -> bool:
        """Whether that TVmaze has nothing on a night says there was nothing: not where its list
        stops or has a hole while TMDB's goes on."""
        before, after = self._beside(night)
        if before == night or (before and after and after - before <= _NEAR):
            return True
        # The day after the last night may be that very night's.
        first = bisect_right(self._days, before + timedelta(days=1)) if before else 0
        return first >= (bisect_left(self._days, after) if after else len(self._days))

    def _is_far(self, night: date) -> bool:
        return all(near is None or abs(near - night) > _NEAR for near in self._beside(night))

    def _is_late(self, night: date) -> bool:
        """Whether the show was on after midnight then, or on the last night known before it."""
        if not self._nights:
            return False
        return self._late[self._nights[max(bisect_right(self._nights, night) - 1, 0)]]

    def _alone(self, night: date, other: date, title: str | None) -> float:
        """What it costs an episode to be that *night*'s and not the *other*'s."""
        cost = 1.0 if night not in self._held and self._is_told(night) else 0.0
        if title and title in self._titles.get(other, ()):
            cost += title not in self._titles.get(night, ())
        return cost + (_EVENING if night < other and not self._is_late(night) else 0)

    def _skipped(self, last: date | None, night: date | None) -> float:
        """What the nights TVmaze has between two that follow each other cost; None for the start
        and the end of TMDB's list. One at the edge of a hole in TVmaze's list costs nothing."""
        start = bisect_right(self._regular, last) if last else 0
        end = bisect_left(self._regular, night) if night else len(self._regular)
        told = (n for n in self._regular[start:end] if not self._is_an_edge(n))
        return float(sum(1 for _ in islice(told, _SKIPPED)))

    def _is_an_edge(self, night: date) -> bool:
        one = timedelta(days=1)
        before, _ = self._beside(night - one)
        _, after = self._beside(night)
        lone = (before is None or night - before > _NEAR, after is None or after - night > _NEAR)
        return (lone[0] and not self._is_told(night - one)) or (
            lone[1] and not self._is_told(night + one)
        )

    def _after(self, last: date, night: date, *, turns: bool) -> float:
        """What it costs an episode of that *night* to come next after one of the *last*."""
        if night > last:
            cost = self._skipped(last, night)
        else:
            cost = 0.0 if night == last and self._held[night] > 1 else 1.0
        if not turns:
            return cost
        # The nights around a hole in TVmaze's list do not say how those beyond it are dated.
        free = self._is_late(last) != self._is_late(night) or self._is_far(night)
        return cost + (_FREE_TURN if free else _TURN)

    def shifts(self, episodes: Sequence[tuple[date, str | None]]) -> list[int | None]:
        """By how many days each of *episodes*, a day and a title in order, is dated after its
        night: none or one, or None where neither fits better, or TVmaze has nothing near, and the
        show is on after midnight."""
        if not episodes:
            return []
        self._days = [day for day, _ in episodes]
        both = [(day, day - timedelta(days=1)) for day, _ in episodes]
        alone = [
            (self._alone(day, before, title), self._alone(before, day, title))
            for (day, before), (_, title) in zip(both, episodes, strict=True)
        ]
        steps = [
            [[self._after(a, b, turns=i != j) for j, b in enumerate(to)] for i, a in enumerate(of)]
            for of, to in pairwise(both)
        ]
        # The least it costs up to each episode, and from it to the end, for each way.
        first, last = ([self._skipped(None, n) for n in both[0]],
                       [self._skipped(n, None) for n in both[-1]])  # fmt: skip
        upto = [(first[0] + alone[0][0], first[1] + alone[0][1])]
        beyond = [(last[0], last[1])]
        for step, own in zip(steps, alone[1:], strict=True):
            was = upto[-1]
            least = [min(was[0] + step[0][j], was[1] + step[1][j]) for j in (0, 1)]
            upto.append((own[0] + least[0], own[1] + least[1]))
        for step, own in zip(reversed(steps), reversed(alone[1:]), strict=True):
            then = (own[0] + beyond[-1][0], own[1] + beyond[-1][1])
            beyond.append(
                (min(step[0][0] + then[0], step[0][1] + then[1]),
                 min(step[1][0] + then[0], step[1][1] + then[1]))
            )  # fmt: skip
        found: list[int | None] = []
        for (day, before), so_far, rest in zip(both, upto, reversed(beyond), strict=True):
            better = (so_far[0] + rest[0]) - (so_far[1] + rest[1])
            if abs(better) >= _CLEAR and not self._is_far(day):
                found.append(int(better > 0))
            else:
                found.append(None if self._is_late(before) or self._is_late(day) else 0)
        return found


def _day(value: str | None) -> date | None:
    try:
        return date.fromisoformat((value or "")[:10])
    except ValueError:
        return None
