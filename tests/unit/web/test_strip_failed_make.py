"""The shared downloads answer remembers a failed make for as long as it holds a good one."""

from __future__ import annotations

import pytest

from mediaman.services.downloads import strip


def test_a_failed_make_is_not_tried_again_until_the_hold_has_passed() -> None:
    now = [100.0]
    held = strip.Shared(clock=lambda: now[0])
    made: list[int] = []

    def broken(_before):
        made.append(1)
        raise RuntimeError("down")

    for _ in range(3):
        with pytest.raises(strip.Unavailable):
            held.get(broken)
    assert len(made) == 1
    now[0] += strip.HOLD_S + 1
    with pytest.raises(strip.Unavailable):
        held.get(broken)
    assert len(made) == 2


def test_clearing_the_answer_lets_the_next_ask_make_it_at_once() -> None:
    held = strip.Shared(clock=lambda: 100.0)
    with pytest.raises(strip.Unavailable):
        held.get(lambda _before: (_ for _ in ()).throw(RuntimeError("down")))
    held.clear()
    assert held.get(lambda _before: strip.Strip()).strip == strip.Strip()
