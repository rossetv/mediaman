"""dl-panel.js run under node against a fake DOM: what the download pill opens."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

HARNESS = Path(__file__).parent / "js" / "dl_panel_harness.js"


def _run(scenario: str):
    result = subprocess.run(
        ["node", str(HARNESS), scenario], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _heads(groups) -> list[str]:
    return [g["head"] for g in groups]


def test_an_admin_sees_everybody_s_downloads_grouped_with_who_asked_and_the_speed() -> None:
    groups = _run("admin")["groups"]
    assert _heads(groups) == [
        "Downloading218.4 MB/s",
        "Importing1",
        "Needs attention1",
        "Waiting to download2",
        "Coming up3",
    ]
    down = groups[0]["rows"]
    assert [(r["top"], r["line"], r["who"]) for r in down] == [
        ("T164%", "12 min left · 2.8 of 4.4 GB", "Asked by sam"),
        ("T2S1 E631%", "<1m left · 600 MB of 1.9 GB", "Asked by you"),
    ]
    assert groups[1]["rows"][0]["top"] == "T3S2 E1–3"
    stuck = groups[2]["rows"][0]
    assert (stuck["line"], stuck["hint"], stuck["who"]) == (
        "Stalled: no progress for 6 hours",
        "Fix it in Radarr: Activity → Queue",
        "Asked by sam and 2 others",
    )


def test_an_admin_is_offered_try_again_and_abandon_only_where_the_server_allows_them() -> None:
    groups = _run("admin")["groups"]
    acts = {r["top"]: r["acts"] for g in groups for r in g["rows"] if r["acts"]}
    assert acts == {"T4": ["Try again"], "T5": ["Abandon"]}
    out = _run("tryAgain")
    assert out["posted"] == [["/api/downloads/4/try-again", {"arr_id": 9}], ["abandon", "5"]]


def test_a_viewer_sees_only_their_own_and_never_what_radarr_says_or_who_asked() -> None:
    groups = _run("viewer")["groups"]
    rows = [r for g in groups for r in g["rows"]]
    assert [r["top"] for r in rows] == ["T2S1 E631%", "T4", "T5", "Orchard RoadFri"]
    assert rows[1]["line"] == "Won’t finish until an admin sorts it out"
    assert all(r["who"] is None and r["acts"] == [] for r in rows)
    assert "MB/s" not in "".join(_heads(groups))


def test_coming_up_is_split_into_this_week_and_later_by_the_day() -> None:
    coming = _run("admin")["groups"][-1]
    assert coming["when"] == ["This week", "Later"]
    assert [r["top"] for r in coming["rows"]] == [
        "BrightwaterS1 E7 · Tomorrow",
        "Orchard RoadFri",
        "Kite SeasonFri 18 Dec",
    ]


def test_nothing_downloading_says_so_in_the_reader_s_own_words() -> None:
    out = _run("empty")
    assert out["admin"] == {
        "words": "Nothing downloadingAnything anyone asks for shows up here.",
        "groups": 0,
    }
    assert out["viewer"]["words"] == "Nothing downloadingAnything you ask for shows up here."


def test_before_its_answer_the_panel_draws_what_the_pill_knows_of_the_reader_s_own() -> None:
    out = _run("first")
    assert out["groups"] == [
        {
            "head": "Downloading1",
            "rows": [
                {
                    "top": "Dune40%",
                    "line": "18 min left",
                    "hint": None,
                    "who": None,
                    "href": "/#title=tmdb-movie-1",
                    "poster": None,
                    "acts": [],
                }
            ],
            "when": [],
        }
    ]


def test_the_panel_draws_the_small_poster_and_the_same_one_once_its_own_answer_is_in() -> None:
    out = _run("small")
    assert out["before"] == ["/api/poster/9?w=100"]
    assert out["after"][0] == out["before"][0]


def test_a_download_with_no_small_poster_is_drawn_with_its_poster() -> None:
    assert _run("small")["after"][1:] == [
        "/api/watch/img/tmdb/w185/5.jpg",
        "/api/watch/img/tmdb/w342/6.jpg",
    ]


def test_the_abandon_question_is_given_the_small_poster() -> None:
    assert _run("small")["abandon"] == "/api/watch/img/tmdb/w185/5.jpg"


def test_an_address_or_picture_off_this_site_is_never_used() -> None:
    rows = [r for g in _run("admin")["groups"] for r in g["rows"]]
    t5 = next(r for r in rows if r["top"] == "T5")
    assert (t5["href"], t5["poster"]) == (None, None)


def test_a_service_that_does_not_answer_is_said_at_the_top() -> None:
    assert _run("outage") == "Downloads aren’t available right now"
