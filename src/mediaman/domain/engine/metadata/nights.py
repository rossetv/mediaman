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
from itertools import pairwise

from mediaman.domain.engine.metadata.types import EpisodeInfo

#: What it costs a stretch to end between two nights, and to end where TVmaze has the show move
#: over midnight.
_TURN, _TURN_WITH_THE_SLOT = 3.0, 0.5
#: What a night a day earlier costs where TVmaze has the show on before midnight.
_EVENING = 0.1
#: The most that nights TVmaze has between two episodes cost.
_SKIPPED = 2
#: By how much one way must fit better than the other to be taken.
_CLEAR = 0.5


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

    def _is_late(self, night: date) -> bool:
        """Whether the show was on after midnight then, or on the last night known before it."""
        if not self._nights:
            return False
        return self._late[self._nights[max(bisect_right(self._nights, night) - 1, 0)]]

    def _alone(self, night: date, other: date, title: str | None) -> float:
        """What it costs an episode to be that *night*'s and not the *other*'s."""
        cost = 0.0 if night in self._held else 1.0
        if title and title in self._titles.get(other, ()):
            cost += title not in self._titles.get(night, ())
        return cost + (_EVENING if night < other and not self._is_late(night) else 0)

    def _after(self, last: date, night: date, *, turns: bool) -> float:
        """What it costs an episode of that *night* to come next after one of the *last*."""
        if night > last:
            between = bisect_left(self._regular, night) - bisect_right(self._regular, last)
            cost = float(min(max(between, 0), _SKIPPED))
        else:
            cost = 0.0 if night == last and self._held[night] > 1 else 1.0
        if not turns:
            return cost
        moved = self._is_late(last) != self._is_late(night)
        return cost + (_TURN_WITH_THE_SLOT if moved else _TURN)

    def shifts(self, episodes: Sequence[tuple[date, str | None]]) -> list[int | None]:
        """By how many days each of *episodes*, a day and a title in order, is dated after its
        night: none or one, or None where neither fits better and the show is on after midnight."""
        if not episodes:
            return []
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
        upto, beyond = [alone[0]], [(0.0, 0.0)]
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
        for (day, before), first, rest in zip(both, upto, reversed(beyond), strict=True):
            better = (first[0] + rest[0]) - (first[1] + rest[1])
            if abs(better) >= _CLEAR:
                found.append(int(better > 0))
            else:
                found.append(None if self._is_late(before) or self._is_late(day) else 0)
        return found


def _day(value: str | None) -> date | None:
    try:
        return date.fromisoformat((value or "")[:10])
    except ValueError:
        return None
