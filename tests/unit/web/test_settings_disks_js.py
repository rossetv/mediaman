"""The disks card of Overview and Cleanup: what it says of each disk, and when it warns.

settings/disks.js runs under node against the fake DOM (js/settings_disks_harness.js).
"""

from __future__ import annotations

import json
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "settings_disks_harness.js"
G = 1 << 30

_run = partial(run_harness, HARNESS)


def _disk(key: str = "films", **over: Any) -> dict[str, Any]:
    """A disk of 1000 GB that keeps 100 GB free, so under 20 GB above that is nearly full."""
    gb = {
        "total": over.pop("total", 1000),
        "free": over.pop("free", 500),
        "keep_free": over.pop("keep", 100),
        "reclaimable": over.pop("reclaimable", 200),
        "stays": over.pop("stays", 300),
    }
    evictable = over.pop("evictable", gb["reclaimable"])
    disk = {
        "key": key,
        "path": key.title(),
        "folders": [f"/media/{key}"],
        "readable": True,
        "state": "ok",
        "held_by": None,
        **{f"{name}_bytes": value * G for name, value in gb.items()},
        "evictable_bytes": evictable * G,
    }
    return {**disk, **over}


def _stats(
    *disks: dict[str, Any], mode: str = "on", notices: Any = (), **more: Any
) -> dict[str, Any]:
    kinds = {k: {"size_bytes": n * G} for k, n in (("movie", 300), ("tv", 200), ("anime", 0))}
    kinds["other"] = {"size_bytes": 0}
    storage = {"configured": True, "readable": True, "disks": list(disks), "kinds": kinds}
    return {"mode": mode, "storage": storage, "notices": list(notices), **more}


def _draw(*disks: dict[str, Any], spec: dict[str, Any] | None = None, **stats: Any) -> dict:
    return _run("draw", json.dumps({"answers": [_stats(*disks, **stats)], **(spec or {})}))


def _plain(text: str) -> str:
    return text.replace("\u00a0", " ")


def _case(*disks: dict[str, Any], **stats: Any) -> list[str]:
    return [t["case"] for t in _draw(*disks, **stats)["troubles"]]


def test_a_disk_that_cannot_be_read_is_a_trouble_before_anything_else() -> None:
    disk = _disk(readable=False, state="waiting", free=0, total=0)
    (trouble,) = _draw(disk)["troubles"]
    assert (trouble["case"], trouble["act"]) == ("unread", "storage")
    assert trouble["title"] == "The Films disk can’t be read"


@pytest.mark.parametrize(
    ("state", "notice", "case"),
    [
        ("stopped", {"kind": "stopped", "waiting": []}, "stopped"),
        ("waiting", {"kind": "waiting", "title": "Paper Lanterns"}, "waiting"),
        ("limit", {"kind": "limit", "need_bytes": G, "title": "Paper Lanterns"}, "limit"),
        # today's limit is used up, and no download needs more than is left of it
        ("limit", {"kind": "limit", "need_bytes": None}, None),
        # the disk is only short of what it keeps free: no download waits
        ("waiting", {"kind": "waiting", "title": None, "need_bytes": G, "waiting": []}, None),
        ("limit", {"kind": "limit", "title": None, "need_bytes": G, "waiting": []}, None),
        ("making_room", {"kind": "making_room"}, None),
    ],
)
def test_eviction_that_is_held_up_is_a_trouble(state, notice, case) -> None:
    found = _case(_disk(state=state), notices=[{**notice, "disk": "films"}])
    assert found == ([case] if case else [])


def test_a_waiting_download_is_named_and_the_limit_is_said() -> None:
    notices = [{"kind": "limit", "disk": "films", "need_bytes": G, "title": "Paper Lanterns"}]
    (trouble,) = _draw(_disk(state="limit"), notices=notices)["troubles"]
    assert trouble["title"] == "A download waits for room on the Films disk"
    assert trouble["text"] == "Paper Lanterns is waiting. Today’s limit is reached."


@pytest.mark.parametrize(
    ("state", "text"),
    [
        ("waiting", "Paper Lanterns is waiting."),
        ("limit", "Paper Lanterns is waiting. Today’s limit is reached."),
    ],
)
def test_a_download_held_beside_the_keep_free_amount_is_named(state, text) -> None:
    notice = {"kind": state, "disk": "films", "title": None, "waiting": ["Paper Lanterns"]}
    (trouble,) = _draw(_disk(state=state, free=50), notices=[notice])["troubles"]
    assert (trouble["case"], trouble["text"]) == (state, text)


@pytest.mark.parametrize("state", ["waiting", "limit"])
def test_a_disk_under_what_it_keeps_free_with_nothing_to_evict_is_full_not_waiting(state) -> None:
    notice = {"kind": state, "disk": "films", "title": None, "need_bytes": G, "waiting": []}
    disk = _disk(state=state, free=50, evictable=0, reclaimable=0)
    assert _case(disk, notices=[notice]) == ["full"]


def test_with_eviction_off_a_leftover_notice_with_no_download_says_no_download_waits() -> None:
    notice = {"kind": "waiting", "disk": "films", "title": None, "waiting": []}
    assert _case(_disk(state="waiting", free=10), mode="off", notices=[notice]) == ["off"]


@pytest.mark.parametrize(
    ("free", "evictable", "cases"),
    [
        (90, 29, ["full"]),
        (90, 30, []),  # evicting everything leaves exactly the share that is enough
        (119, 0, ["full"]),
        (120, 0, []),  # not nearly full, so what can be evicted is not asked
    ],
)
def test_a_disk_is_full_only_while_evicting_everything_would_not_make_room(
    free, evictable, cases
) -> None:
    assert _case(_disk(free=free, evictable=evictable)) == cases


def test_a_held_disk_is_judged_by_what_would_go_not_by_what_is_reclaimable_now() -> None:
    disk = _disk(state="limit", held_by="limit", free=90, reclaimable=0, evictable=500)
    assert _case(disk, notices=[{"kind": "limit", "disk": "films", "need_bytes": None}]) == []


@pytest.mark.parametrize(
    ("free", "title", "tail"),
    [
        (90, "The Films disk is full", "too little can be evicted to make up the rest."),
        (100, "The Films disk is full", "too little can be evicted to make up the rest."),
        (
            110,
            "The Films disk is almost full",
            "too little is left to evict. After 10 GB more, downloads for it wait.",
        ),
    ],
)
def test_a_full_disk_says_whether_it_is_under_what_is_kept_free(free, title, tail) -> None:
    (trouble,) = _draw(_disk(free=free, evictable=0))["troubles"]
    assert trouble["title"] == title
    assert trouble["text"] == f"{free} GB is free, mediaman keeps 100 GB, and {tail}"


@pytest.mark.parametrize(
    ("over", "mode", "cases"),
    [
        ({"free": 19}, "off", ["off"]),
        ({"free": 20}, "off", []),
        ({"free": 19, "held_by": "downloads_off"}, "on", ["off"]),
        ({"free": 19, "held_by": "not_moved_in"}, "on", ["off"]),
        ({"free": 110, "evictable": 0}, "off", []),
    ],
)
def test_where_eviction_does_not_run_only_the_free_share_counts(over, mode, cases) -> None:
    assert _case(_disk(**over), mode=mode) == cases


def test_a_disk_with_eviction_off_leads_to_cleanup() -> None:
    (trouble,) = _draw(_disk(free=10), mode="off")["troubles"]
    assert trouble["act"] == "cleanup"


def test_a_nearly_full_disk_with_room_to_make_is_plain_and_says_how_much_fits() -> None:
    out = _draw(_disk(free=110, reclaimable=600), _disk("tv", free=900))
    assert out["troubles"] == []
    assert out["near"] == [True, False]
    films, tv = out["ov"]["rows"]
    assert films["low"] is False
    assert _plain(films["line"]) == (
        "89% full. Room for 10 GB more before titles are evicted; up to 600 GB is reclaimable."
    )
    assert _plain(tv["line"]) == "Room for 800 GB more before anything is evicted."


def test_a_disk_under_what_it_keeps_free_says_titles_go_as_room_is_needed() -> None:
    (row,) = _draw(_disk(free=90, reclaimable=600))["ov"]["rows"]
    assert _plain(row["line"]) == (
        "91% full. Titles are evicted as room is needed; up to 600 GB is reclaimable."
    )


def test_the_disk_with_trouble_comes_first_and_shows_why() -> None:
    out = _draw(_disk(free=110, reclaimable=600), _disk("tv", free=110, evictable=0))
    first, second = out["set"]["rows"]
    assert (first["name"].startswith("Tv"), first["low"], second["low"]) == (True, True, False)
    assert first["line"] == out["troubles"][0]["text"]


def test_the_headline_counts_free_space_once_a_disk_and_leaves_out_an_unread_one() -> None:
    shared = _disk("tv", folders=["/media/tv", "/media/anime"], free=300, reclaimable=100)
    gone = _disk(readable=False, total=0, free=0, reclaimable=0, stays=0)
    out = _draw(gone, shared, _disk("kids", free=200))["ov"]
    assert _plain(out["headline"]) == (
        "500 GB freeof 1.95 TB. Evicting everything reclaimable would free 300 GB more."
    )
    unread, _kids, tv = out["rows"]
    assert (unread["figure"], unread["bar"]) == ("Can’t be read", [])
    assert "One disk: /media/tv and /media/anime" in tv["name"]
    assert out["retry"] is True


def test_each_disk_has_a_bar_of_what_stays_and_what_is_reclaimable() -> None:
    (row,) = _draw(_disk(total=1000, stays=300, reclaimable=200))["ov"]["rows"]
    assert row["bar"] == [0.3, 0.2]


def test_only_overview_ends_with_the_totals_by_kind() -> None:
    out = _draw(_disk())
    assert len(out["ov"]["feet"]) == 2 and len(out["set"]["feet"]) == 1
    assert [_plain(part) for part in out["ov"]["feet"][1]] == [
        "Films 300 GB",
        "TV 200 GB",
        "Anime 0 GB",
    ]


def test_the_totals_by_kind_are_left_out_while_a_disk_cannot_be_read() -> None:
    gone = _disk(readable=False, total=0, free=0)
    (parts,) = _draw(gone, _disk("tv"))["ov"]["feet"]
    assert not any(part.startswith("Films") for part in parts)


def test_turning_the_eviction_switch_redraws_both_cards_before_it_is_saved() -> None:
    spec = {"answers": [_stats(_disk(free=10, evictable=0))], "toggle": True}
    out = _run("turned", json.dumps(spec))
    assert out["before"]["troubles"] == ["full"]
    for card in ("ov", "set"):
        turned = out["turned"][card]
        assert "Eviction is off." in turned["headline"]
        assert any(part.startswith("Would be reclaimable") for part in turned["feet"][0])
    assert out["turned"]["troubles"] == ["off"]
    assert out["asked"] == 1


def test_with_no_library_folder_the_card_leads_to_libraries_with_the_media_folders_figures():
    stats = _stats()
    stats["storage"].update(configured=False, free_bytes=50 * G, total_bytes=200 * G)
    out = _run("draw", json.dumps({"answers": [stats]}))
    for card in (out["ov"], out["set"]):
        assert card["link"] == "#setg-libraries"
        assert _plain(card["headline"]) == "50 GB freeof 200 GB."


def test_a_folder_is_found_on_the_disk_that_holds_it() -> None:
    spec = {"of": ["/media/films/", "/media/films/new", "/media/filmstock"]}
    assert _draw(_disk(), spec=spec)["of"] == ["films", "films", None]


def test_every_answer_and_every_failure_is_announced() -> None:
    assert _draw(_disk())["events"] == ["mm:disks-read"]
    out = _run("draw", json.dumps({"answers": [{"fail": 500}]}))
    assert out["events"] == ["mm:disks-read"]
    assert "Couldn’t read the disks." in out["ov"]["text"] and out["ov"]["retry"] is True


def test_figures_that_did_not_come_can_be_asked_for_again() -> None:
    out = _run("triedAgain", json.dumps({"answers": [{"fail": 500}, _stats(_disk())]}))
    assert out["failed"]["data"] is None
    # what was served keeps its height, so nothing under it jumps up
    assert out["failed"]["height"] == "356px"
    assert out["asking"] == "Reading the disks…"
    assert len(out["came"]["rows"]) == 1


def test_newer_figures_are_asked_for_while_read_and_only_once_a_card_is_seen() -> None:
    answers = [
        {**_stats(_disk(free=100)), "reading": True, "outdated": True},
        {**_stats(_disk(free=200)), "reading": True},
        {**_stats(_disk(free=300))},
        {**_stats(_disk(free=400))},
    ]
    got = _run("follows", json.dumps({"answers": answers, "looks": 2}))
    assert got["unseen"] == 1
    seen = [(_plain(line).split("of")[0], dim, waits) for line, dim, _n, waits in got["out"]]
    assert seen == [
        ("100 GB free", True, [2000]),
        ("200 GB free", False, [5000]),
        ("300 GB free", False, []),
        ("400 GB free", False, []),
    ]
    # the first ask may take the read another part of the page made; a save asks anew
    assert got["asked"] == ["recent", "new", "new", "recent"]


def test_a_trouble_storage_solves_has_a_way_there_from_both_cards() -> None:
    out = _draw(_disk(state="stopped"), _disk("tv"))
    for card in ("ov", "set"):
        assert [row["opens"] for row in out[card]["rows"]] == [["storage"], []]
        assert [row["at"] for row in out[card]["rows"]] == [["films"], []]
    # one that Cleanup's own switch solves does not
    (row,) = _draw(_disk(free=10), mode="off")["set"]["rows"]
    assert row["opens"] == []


def test_overview_s_row_drops_its_button_only_for_the_disk_its_card_already_opens() -> None:
    spec = {"answers": [_stats(_disk(state="stopped"), _disk("tv", state="stopped"))]}
    out = _run("led", json.dumps({**spec, "lead": "films"}))

    def shut(box: dict[str, Any]) -> dict[str, list[bool]]:
        return {row["at"][0]: row["shut"] for row in box["rows"]}

    for box in (out["told"]["ov"], out["redrawn"]):
        assert shut(box) == {"films": [True], "tv": [False]}
    assert shut(out["told"]["set"]) == {"films": [False], "tv": [False]}


@pytest.mark.parametrize(
    ("held_by", "said"),
    [
        ("downloads_off", "Downloads are off, so nothing is evicted."),
        ("not_moved_in", "A library is being brought in, so nothing is evicted."),
    ],
)
def test_eviction_that_is_on_and_held_says_what_holds_it(held_by, said) -> None:
    out = _draw(_disk(free=10, held_by=held_by))
    assert said in out["ov"]["headline"] and said in out["troubles"][0]["text"]
    assert "Eviction is off" not in out["ov"]["text"]


def test_removed_files_still_on_a_disk_are_said_on_its_row_while_there_are_some() -> None:
    out = _draw(_disk(leaving_bytes=12 * G), _disk("tv"))
    films, tv = out["ov"]["rows"]
    assert _plain(films["notes"][-1]) == "12 GB of removed files is still on its way."
    assert len(tv["notes"]) == 1


def test_figures_that_cannot_be_read_after_a_save_stay_marked_old_with_a_way_to_ask_again() -> None:
    same = _stats(_disk())
    out = _run("lost", json.dumps({"answers": [same, {"fail": 500}, same]}))
    kept, came = out["kept"], out["came"]
    assert len(kept["rows"]) == 1 and kept["outdated"] is True and kept["retry"] is True
    assert came["outdated"] is False and came["retry"] is False


@pytest.mark.parametrize(
    ("held_by", "said"), [("limit", "Today’s limit is reached"), ("stopped", "has stopped")]
)
def test_what_is_held_back_from_eviction_is_not_called_nothing(held_by, said) -> None:
    held = _disk(held_by=held_by, state=held_by, reclaimable=0, evictable=200)
    headline = _plain(_draw(held)["ov"]["headline"])
    assert said in headline and "200 GB" in headline
    assert "Nothing is reclaimable" not in headline
    empty = _draw(_disk(reclaimable=0))["ov"]["headline"]
    assert "Nothing is reclaimable" in empty


def test_a_first_reading_still_being_taken_is_waited_for_and_not_called_failed() -> None:
    reading = {"fail": 503, "data": {"detail": {"reading": True}}}
    out = _run("stillReading", json.dumps({"answers": [reading, _stats(_disk())]}))

    assert out["waiting"] == {"text": "", "events": [], "waits": [2000]}
    assert out["came"]["headline"]
