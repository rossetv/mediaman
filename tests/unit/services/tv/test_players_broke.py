"""Why a TV gave up on a play, as the play keeps it for the TV page and the remote."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from mediaman.services.tv.players import Players, Report
from mediaman.web.routes import tv as tv_routes
from tests.unit.services.tv.test_players import TV, _poll, _start, clock, players  # noqa: F401


@pytest.mark.parametrize(
    ("said", "kept"), [("cut_off", "cut_off"), ("not_coming", "not_coming"), (None, "tv")]
)
def test_a_play_the_tv_gave_up_on_keeps_why(players: Players, said, kept) -> None:  # noqa: F811
    play = _start(players)
    _poll(players, Report(play.id, "error", 100.0, 50.0, 0.5, False, True, error=said))
    shown, _ = _poll(players)
    assert (shown["state"], shown["error"]) == ("failed", kept)


def test_a_tv_may_say_only_the_known_reasons() -> None:
    body = {"play_id": "p1", "state": "error", "error": "cut_off"}
    assert tv_routes._ReportIn(**body).error == "cut_off"
    with pytest.raises(ValidationError):
        tv_routes._ReportIn(**{**body, "error": "anything"})
