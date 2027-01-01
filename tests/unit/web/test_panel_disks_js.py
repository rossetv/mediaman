"""What the panel says of each disk: when it warns, how much fits, and its bar."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "panel_disks_harness.js"
G = 1 << 30


def _run(scenario: str, **args: Any) -> Any:
    return run_harness(HARNESS, scenario, json.dumps(args))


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
    storage = {"configured": True, "disks": list(disks), "kinds": more.pop("kinds", {})}
    return {"mode": mode, "storage": storage, "notices": list(notices), **more}


def _look(*disks: dict[str, Any], of: list[str] | None = None, **stats: Any) -> dict:
    return _run("look", answer=_stats(*disks, **stats), of=of or [])


def _case(*disks: dict[str, Any], **stats: Any) -> list[str]:
    return [t["case"] for t in _look(*disks, **stats)["troubles"]]


def _plain(text: str) -> str:
    return text.replace("\u00a0", " ")


def test_a_disk_that_cannot_be_read_is_a_trouble_before_anything_else() -> None:
    disk = _disk(readable=False, state="waiting", free=0, total=0)
    (trouble,) = _look(disk)["troubles"]
    assert (trouble["case"], trouble["disk"]) == ("unread", "films")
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


@pytest.mark.parametrize(
    ("state", "text"),
    [
        ("waiting", "Paper Lanterns is waiting."),
        ("limit", "Paper Lanterns is waiting. Today’s limit is reached."),
    ],
)
def test_a_download_held_beside_the_keep_free_amount_is_named(state, text) -> None:
    notice = {"kind": state, "disk": "films", "title": None, "waiting": ["Paper Lanterns"]}
    (trouble,) = _look(_disk(state=state, free=50), notices=[notice])["troubles"]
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
    (trouble,) = _look(_disk(free=free, evictable=0))["troubles"]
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


@pytest.mark.parametrize(
    ("held_by", "why"),
    [
        ("downloads_off", "Downloads are off, so nothing is evicted."),
        ("not_moved_in", "A library is being brought in, so nothing is evicted."),
    ],
)
def test_a_nearly_full_disk_where_eviction_is_held_says_what_holds_it(held_by, why) -> None:
    (trouble,) = _look(_disk(free=10, held_by=held_by))["troubles"]
    assert why in trouble["text"] and "Eviction is off" not in trouble["text"]


def test_eviction_held_on_every_disk_is_said() -> None:
    held = _disk(held_by="downloads_off")
    assert _look(held)["holding"] is True
    assert _look(held, _disk("tv"))["holding"] is False


def test_each_disk_says_how_much_more_fits() -> None:
    out = _look(
        _disk(free=110, reclaimable=600),
        _disk("tv", free=900),
        _disk("x", free=90, reclaimable=600),
    )
    assert out["near"] == [True, False, True]
    assert [_plain(line) for line in out["fits"]] == [
        "89% full. Room for 10 GB more before titles are evicted; up to 600 GB is reclaimable.",
        "Room for 800 GB more before anything is evicted.",
        "91% full. Titles are evicted as room is needed; up to 600 GB is reclaimable.",
    ]
    assert _plain(_look(_disk(), mode="off")["fits"][0]) == "Room for 500 GB more."


def test_the_disk_with_trouble_comes_first_and_then_the_one_with_least_room() -> None:
    out = _look(_disk("a", free=900), _disk("b", free=300), _disk("tv", free=110, evictable=0))
    assert out["order"] == ["tv", "b", "a"]


def test_a_disk_s_bar_shows_what_stays_and_what_is_reclaimable() -> None:
    out = _look(_disk(total=1000, stays=300, reclaimable=200, free=500))
    (bar,) = out["bars"]
    assert bar["label"] == "50% full"
    assert bar["parts"] == [["space-c--other", 30], ["space-c--other space-hatch", 20]]


def test_only_a_disk_of_one_kind_takes_that_kind_s_colour() -> None:
    kinds = {
        "movie": {"disks": ["films"]},
        "tv": {"disks": ["tv"]},
        "anime": {"disks": ["tv"]},
    }
    out = _look(_disk(), _disk("tv"), kinds=kinds)
    assert out["kinds"] == [["movie"], ["tv", "anime"]]
    assert [bar["parts"][0][0] for bar in out["bars"]] == ["space-c--movies", "space-c--other"]


def _held(**kinds: tuple[int, int]) -> dict[str, dict[str, int]]:
    return {
        kind: {"size_bytes": size * G, "reclaimable_bytes": reclaimable * G}
        for kind, (size, reclaimable) in kinds.items()
    }


def test_a_disk_s_bar_draws_each_kind_on_it_what_stays_then_what_can_go() -> None:
    kinds = _held(other=(50, 0), anime=(100, 100), movie=(300, 100), tv=(0, 0))
    (bar,) = _look(_disk(kinds=kinds, total=1000, free=450))["bars"]
    assert bar["parts"] == [
        ["space-c--movies", 20],
        ["space-c--movies space-hatch", 10],
        ["space-c--anime space-hatch", 10],
        ["space-c--other", 5],
    ]
    assert bar["label"] == "Films 300 GB, Anime 100 GB, Other 50 GB, 55% full"


def test_a_disk_s_bar_never_adds_up_to_more_than_the_disk() -> None:
    kinds = _held(movie=(700, 0), tv=(600, 200), other=(100, 0))
    (bar,) = _look(_disk(kinds=kinds, total=1000, free=0))["bars"]
    assert bar["parts"] == [
        ["space-c--movies", 70],
        ["space-c--tv", 10],
        ["space-c--tv space-hatch", 20],
    ]


def test_a_folder_is_found_on_the_disk_that_holds_it() -> None:
    of = ["/media/films/", "/media/films/new", "/media/filmstock"]
    assert _look(_disk(), of=of)["of"] == ["films", "films", None]


def test_a_reading_that_fails_is_told_and_one_still_being_taken_is_waited_for() -> None:
    failed = _run("follow", answers=[{"fail": 500}], waits=[60000])
    assert failed["events"] == [True] and failed["asks"] == [1, 1]
    reading = {"fail": 503, "data": {"detail": {"reading": True}}}
    waited = _run("follow", answers=[reading, _stats(_disk())], waits=[2000, 60000])
    assert waited["asks"] == [1, 2, 2] and waited["events"] == [False]


def test_newer_figures_are_asked_for_less_and_less_often_until_they_have_come() -> None:
    newer = {**_stats(_disk()), "reading": True}
    out = _run(
        "follow",
        answers=[newer, newer, newer, _stats(_disk())],
        waits=[2000, 4999, 1, 15000, 60000],
    )
    assert out["asks"] == [1, 2, 2, 3, 4, 4]


def test_nothing_is_asked_again_while_the_panel_is_shut() -> None:
    newer = {**_stats(_disk()), "outdated": True}
    out = _run("follow", answers=[newer, _stats(_disk())], waits=[2000, 60000], shut=True)
    assert out["asks"] == [1, 1, 1] and out["shown"] == 2


@pytest.mark.parametrize(("keys", "asks"), [(["keep_free_gb"], 2), (["plex_url"], 1)])
def test_a_save_that_moves_the_figures_reads_them_again_once_they_have_been_read(
    keys, asks
) -> None:
    assert _run("saved", answer=_stats(_disk()), keys=keys) == {"unread": 0, "asks": asks}


def test_a_disk_that_stops_answering_keeps_when_it_was_last_read() -> None:
    read = _disk(available_bytes=700 * G)
    gone = _disk(readable=False, total=0, free=0, available_bytes=0)
    out = _run("lost", answers=[_stats(read), _stats(gone)])
    assert out["readable"] is False and out["never"] is None
    assert out["last"] == {"at": 5000, "available_bytes": 700 * G, "total_bytes": 1000 * G}


def test_a_size_reads_as_the_server_says_it() -> None:
    sizes = _run("sizes", bytes=[5 * G, int(99.96 * G), 150 * G, 1198 * G, 1024 * 1024 * G])
    assert sizes == ["5 GB", "100 GB", "150 GB", "1.17 TB", "1 PB"]


def test_a_speed_reads_by_the_figure_it_rounds_to() -> None:
    mb = 1_000_000
    figures = [None, 99.4, 99.6, 299.4, 299.6, 300, 999.4, 999.6, 1000, 2500]

    said = _run("speeds", figures=[f and int(f * mb) for f in figures])

    assert said == [
        "Not measured yet",
        "Slow, 99 MB/s",
        "Medium, 100 MB/s",
        "Medium, 299 MB/s",
        "Fast, 300 MB/s",
        "Fast, 300 MB/s",
        "Fast, 999 MB/s",
        "Very fast, 1 GB/s",
        "Very fast, 1 GB/s",
        "Very fast, 2.5 GB/s",
    ]


def _way(*tiers: str, unlisted: str = "", kept_first: bool = False) -> str:
    """The sentence over *tiers*, each the names of one, a name ending in ``?`` not measured."""
    ids: list[list[str]] = [tier.split() for tier in tiers]
    disks = [
        {"id": name, "name": name.rstrip("?"), "speed": None if name.endswith("?") else 1}
        for tier in ids
        for name in tier
        if name != unlisted
    ]
    return _run("way", disks=disks, tiers=ids, kept_first=kept_first)


_FIRST = "New titles go to Flash first."


@pytest.mark.parametrize(
    ("tiers", "said"),
    [
        (
            ("Flash", "Media"),
            f"{_FIRST} As it fills, those untouched longest move to Media.",
        ),
        (
            ("Flash", "Passport", "Media", "Archive"),
            f"{_FIRST} As it fills, those untouched longest move to Passport, then to Media,"
            " then to Archive.",
        ),
        (
            ("Flash", "Spark", "Media", "Archive", "Attic"),
            f"{_FIRST} As it fills, those untouched longest move to Spark, and so on down the list.",
        ),
        (
            ("Flash Passport", "Media Archive Attic"),
            "New titles go to Flash or Passport first. As they fill, those untouched longest"
            " move to Media, Archive or Attic.",
        ),
        (
            ("A B C D", "Media"),
            "New titles go to one of 4 disks first. As they fill, those untouched longest move"
            " to Media.",
        ),
        (
            ("Media Archive",),
            "Media and Archive are about equally fast, so new titles go to the one with the most"
            " room.",
        ),
        (("Flash", "Passport?"), f"{_FIRST} Passport counts as the slowest until measured."),
        (
            ("Flash", "Media", "Passport? Shelf?"),
            f"{_FIRST} As it fills, those untouched longest move to Media."
            " Passport and Shelf count as the slowest until measured.",
        ),
        (("Flash? Media?",), ""),
        (("Flash",), ""),
        ((), ""),
    ],
    ids=[
        "two speeds",
        "four speeds",
        "five speeds",
        "several of a speed",
        "more than three of a speed",
        "one speed",
        "one not measured",
        "two not measured",
        "none measured",
        "one disk",
        "nothing moves",
    ],
)
def test_the_way_titles_go_is_said_by_the_disks_speeds(tiers: tuple[str, ...], said: str) -> None:
    assert _way(*tiers) == said


@pytest.mark.parametrize(
    ("tiers", "said"),
    [
        (
            ("Passport", "Media", "Archive"),
            "As Passport fills, its titles untouched longest move to Media, then to Archive.",
        ),
        (
            ("Passport Media", "Archive"),
            "As Passport and Media fill, their titles untouched longest move to Archive.",
        ),
        (
            ("Passport Media Shelf Attic", "Archive"),
            "As the 4 fastest shared disks fill, their titles untouched longest move to Archive.",
        ),
        (("Passport Media",), ""),
    ],
    ids=["one of a speed first", "several first", "many first", "one speed"],
)
def test_where_a_kept_disk_takes_new_titles_first_only_the_moves_are_told(
    tiers: tuple[str, ...], said: str
) -> None:
    assert _way(*tiers, kept_first=True) == said


def test_a_disk_in_a_tier_that_is_not_listed_is_left_out_of_the_way() -> None:
    assert _way("Flash", "Passport", "Media", unlisted="Passport") == (
        f"{_FIRST} As it fills, those untouched longest move to Media."
    )
