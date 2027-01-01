"""The lists behind the panel's Disk space page: what each says, and what Keep, Delete and
Re-download ask of the server."""

from __future__ import annotations

import json
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "panel_disk_lists_harness.js"
TEMPLATE = (Path(__file__).parents[3] / "src/mediaman/web/templates/panes/_p_disk.html").read_text(
    encoding="utf-8"
)
G = 1 << 30


class _Specs(HTMLParser):
    """The pane's markup as the ``[tag, attrs, *children]`` lists the fake page is built from."""

    def __init__(self) -> None:
        super().__init__()
        self.root: list[Any] = []
        self.stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node: list[Any] = [tag, {k: v or "" for k, v in attrs}]
        self.stack[-1].append(node)
        if tag not in {"input", "br", "img"}:
            self.stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        if tag not in {"input", "br", "img"}:
            self.stack.pop()


def _markup() -> list[Any]:
    specs = _Specs()
    specs.feed("".join(line.strip() for line in TEMPLATE.splitlines()))
    return specs.root


def _disk(**over: Any) -> dict[str, Any]:
    disk = {
        "key": "films",
        "path": "/media/films",
        "readable": True,
        "held_by": None,
        "total_bytes": 4000 * G,
        "free_bytes": 500 * G,
        "keep_free_bytes": 100 * G,
        "other_bytes": 12 * G,
        "kinds": {},
    }
    return {**disk, **over}


def _stats(*disks: dict[str, Any], **over: Any) -> dict[str, Any]:
    storage = {
        "would_be": False,
        "disks": list(disks) or [_disk()],
        "kinds": {
            "movie": {
                "size_bytes": 3000 * G,
                "reclaimable_bytes": 1000 * G,
                "titles": 214,
                "kept": 8,
                "disks": ["films"],
            },
            "other": {"size_bytes": 12 * G},
        },
    }
    return {"mode": "on", "storage": storage, "notices": [], **over}


def _title(media_id: str = "7", name: str = "Monsoon Hotel", **over: Any) -> dict[str, Any]:
    item = {
        "media_item_id": media_id,
        "media_ids": [media_id],
        "show_rating_key": None,
        "ref": f"movie-{media_id}",
        "title": name,
        "kind": "movie",
        "seasons": None,
        "size_bytes": 38 * G,
        "tag": "reclaimable",
        "why": None,
        "poster_url": "",
        "last_watched_at": None,
    }
    return {**item, **over}


def _heavy(*items: dict[str, Any], titles: int | None = None) -> dict[str, Any]:
    return {"items": list(items), "titles": len(items) if titles is None else titles}


def _question(*ids: str, keep: Any = None, **over: Any) -> dict[str, Any]:
    items = [{"id": i, "season": None, "bytes": 38 * G, "keep": keep} for i in ids or ("7",)]
    return {"items": items, "show_keep": None, "partly": False, **over}


def _run(scenario: str, place: str = "storage/films", **given: Any) -> Any:
    given.setdefault("stats", _stats())
    given.setdefault("heavy", {"all": _heavy(_title())})
    return run_harness(
        HARNESS, scenario, json.dumps({"markup": _markup(), "place": place, **given})
    )


# ── Each kind ──


@pytest.mark.parametrize(
    ("place", "name"),
    [
        ("reclaimable", "reclaimable"),
        ("evicted", "evicted"),
        ("films", "movie"),
        ("tv", "tv"),
        ("anime", "anime"),
        ("other", "other"),
    ],
)
def test_each_list_has_its_own_view_and_comes_with_no_figures_of_its_own(place, name):
    view = TEMPLATE.split(f'data-view="storage/{place}"')[1].split("</div></div>")[0]

    assert f'data-dkl="{name}"></section>' in view


def test_a_kind_says_its_size_what_can_go_and_how_each_title_stands():
    items = [
        _title(),
        _title("8", "Copper Moon", tag="kept"),
        _title("9", "Paper Harbour", tag="not_reclaimable", why="hand_picked"),
        _title("10", "Opal", last_watched_at="1969-12-31T12:00:00+00:00"),
    ]

    out = _run("drawn", heavy={"all": _heavy(*items, titles=214)})

    assert out["head"] == "2.93 TB"
    assert out["say"] == "214 films, 8 kept. 0.98 TB can go when a disk needs room."
    assert "Never watched" in out["rows"][0]
    assert "Kept" in out["rows"][1]
    assert "Hand-picked copy" in out["rows"][2]
    assert "Watched today" in out["rows"][3]
    assert "The heaviest of 214, first. See all 214 by size" in out["text"]
    assert "Keep Monsoon Hotel" in out["named"]
    assert "Keep Copper Moon" not in out["named"]
    assert "Delete Copper Moon" in out["named"]
    assert out["gets"][-1] == "/api/dashboard/heaviest?kind=movie&limit=8"


def test_cutting_the_list_asks_for_that_part_and_is_no_change():
    heavy = {"all": _heavy(_title()), "room": _heavy(_title("8", "Opal")), "stays": _heavy()}

    out = _run("cut", heavy=heavy)

    assert "Opal" in out["cango"]["rows"][0]
    assert "Every one of these films can go." in out["stays"]["text"]
    assert out["asked"][-2:] == [
        "/api/dashboard/heaviest?kind=movie&limit=8&part=room",
        "/api/dashboard/heaviest?kind=movie&limit=8&part=stays",
    ]
    assert not {"All", "Can go", "Stays"} & set(out["stays"]["named"])


def test_a_kind_only_on_a_disk_that_cannot_be_read_says_so():
    out = _run("drawn", stats=_stats(_disk(readable=False)))

    assert out["head"] == "Can’t be read"


def test_other_says_where_it_lies():
    out = _run("drawn", place="storage/other", stats=_stats(_disk(), _disk(key="tv", path="/tv")))

    assert out["head"] == "12 GB"
    assert out["rows"] == ["/media/films12 GB", "/tv12 GB"]


# ── Delete ──


# The server lists a title no longer once it is gone.
_THEN_GONE = {
    "GET /api/dashboard/heaviest?kind=movie&limit=8": [_heavy(_title()), _heavy()],
}


def test_delete_asks_with_what_the_library_holds_and_deletes_only_that():
    out = _run("remove", question=_question(), routes=_THEN_GONE)

    title, body, label, variant = out["asked"][0]
    assert (title, label, variant) == ("Delete Monsoon Hotel?", "Delete", "danger")
    assert body == "This deletes the film and its 38 GB of files. It can’t be undone."
    assert out["posts"] == [
        ["/api/media/7/delete", {"shown": {"7": {"season": None, "bytes": 38 * G}}}]
    ]
    assert out["rows"] == []
    assert out["toasts"] == ["Deleted Monsoon Hotel"]


def test_a_no_deletes_nothing():
    out = _run("remove", question=_question(), answers=[False])

    assert out["posts"] == []
    assert out["busy"] == 0


def test_a_kept_title_is_asked_about_as_kept_and_the_keep_is_sent_with_it():
    keep = {
        "action": "protected_forever",
        "execute_at": None,
        "kept_at": "2026-01-01",
        "label": "Kept",
    }

    out = _run("remove", question=_question(keep=keep))

    assert out["asked"][0][1].startswith("Monsoon Hotel is kept. Deleting it ends its keep. ")
    assert "7" in out["posts"][0][1]["even_if_kept"]


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        pytest.param(_question(items=[]), "No longer in the library.", id="gone"),
        pytest.param({"fail": 500}, "Couldn’t check it. Try again.", id="failed"),
    ],
)
def test_with_nothing_to_ask_about_the_row_says_why_and_nothing_is_deleted(answer, said):
    out = _run("remove", question=answer)

    assert out["asked"] == [] and out["posts"] == []
    assert said in out["rows"][0]


@pytest.mark.parametrize("yes", [True, False])
def test_a_title_that_is_playing_is_deleted_only_after_a_second_yes(yes):
    playing = {"fail": 409, "error": "playing", "message": "amy is watching it."}

    out = _run(
        "remove",
        question=_question(),
        answers=[True, yes],
        routes={"POST /api/media/7/delete": [playing, {"ok": True}], **(_THEN_GONE if yes else {})},
    )

    assert out["asked"][1][:3] == ["Playing now", "amy is watching it.", "Delete anyway"]
    assert len(out["posts"]) == (2 if yes else 1)
    assert len(out["rows"]) == (0 if yes else 1)
    assert out["toasts"] == (["Deleted Monsoon Hotel"] if yes else [])


@pytest.mark.parametrize(
    ("identity", "toasts"),
    [
        ("yes", ["Deleted Monsoon Hotel"]),
        ("no", []),
        ("refused", ["Not deleted Monsoon Hotel: Too many tries."]),
    ],
)
def test_a_delete_that_asks_who_you_are_goes_only_once_that_is_answered(identity, toasts):
    first = {"fail": 403, "error": "reauth_required", "reauth_required": True}
    yes = identity == "yes"

    out = _run(
        "remove",
        question=_question(),
        identity=identity,
        routes={"POST /api/media/7/delete": [first, {"ok": True}], **(_THEN_GONE if yes else {})},
    )

    assert len(out["posts"]) == (2 if yes else 1)  # the one refused, and the one after the yes
    assert len(out["rows"]) == (0 if yes else 1)
    assert out["toasts"] == toasts and out["busy"] == 0


def test_a_title_marked_keep_since_it_was_asked_about_is_asked_about_again():
    kept = {"fail": 409, "error": "kept", "message": "Kept."}

    out = _run(
        "remove",
        question=_question(),
        answers=[True, False],
        routes={"POST /api/media/7/delete": [kept, {"ok": True}]},
    )

    assert [a[0] for a in out["asked"]] == ["Delete Monsoon Hotel?"] * 2


def test_a_title_already_deleted_leaves_the_list():
    gone = {"fail": 409, "error": "already_deleted", "message": "Gone."}

    out = _run(
        "remove", question=_question(), routes={"POST /api/media/7/delete": gone, **_THEN_GONE}
    )

    assert out["rows"] == []


def test_a_refused_delete_keeps_the_row_and_says_why():
    no = {"fail": 500, "error": "delete_failed", "message": "A file is stuck."}

    out = _run("remove", question=_question(), routes={"POST /api/media/7/delete": no})

    assert len(out["rows"]) == 1
    assert out["busy"] == 0
    assert out["toasts"] == ["Not deleted Monsoon Hotel: A file is stuck."]
    # asked after however small it is now
    assert out["gets"][-1].endswith("&also=7")


# ── Keep ──


def test_keep_offers_the_four_spans_and_undo_takes_off_only_that_keep():
    keep = {"action": "snoozed", "execute_at": "x", "kept_at": "y"}

    out = _run("keep", routes={"POST /api/media/7/keep": {"keep": keep}})

    assert out["items"] == [
        ["7 days", True],
        ["30 days", True],
        ["90 days", True],
        ["forever", True],
    ]
    assert out["said"] == ["Monsoon Hotel stays for 30 days"]
    assert out["posts"] == [
        ["/api/media/7/keep", {"duration": "30 days", "read_action": "none"}],
        ["/api/media/7/unprotect", {"read": keep}],
    ]
    assert out["after"][-1] == "Keep undone for Monsoon Hotel."


def test_keeping_a_show_keeps_the_seasons_with_no_keep_of_their_own():
    show = _title("s1", "Fable Street", seasons=2, show_rating_key="rk", media_ids=["s1", "s2"])
    own = {"action": "protected_forever", "execute_at": None, "kept_at": "k"}
    made = {"action": "snoozed", "execute_at": "x", "kept_at": "y"}
    was = {"seasons": [{"id": "s1", "keep": None}, {"id": "s2", "keep": own}], "show_kept": None}
    now = {"seasons": [{"id": "s1", "keep": made}, {"id": "s2", "keep": own}], "show_kept": made}

    out = _run("keep", heavy={"all": _heavy(show)}, routes={"GET /api/show/rk/seasons": [was, now]})

    assert out["posts"][0] == ["/api/show/rk/keep", {"duration": "30 days", "season_ids": ["s1"]}]
    # the show's keep alone, then the one season this keep gave one: s2 is never touched
    assert out["posts"][1:] == [
        ["/api/show/rk/remove", {"read": {"show": made, "seasons": {"s1": made, "s2": own}}}],
        ["/api/media/s1/unprotect", {"read": made}],
    ]


def _keep_show(**routes: Any) -> Any:
    show = _title("s1", "Fable Street", seasons=2, show_rating_key="rk", media_ids=["s1", "s2"])
    seasons = {"seasons": [{"id": "s1", "keep": None}], "show_kept": None}
    routes = {"GET /api/show/rk/seasons": seasons, **routes}
    return _run("keep", heavy={"all": _heavy(show)}, routes=routes)


@pytest.mark.parametrize(
    "no", [{"fail": 500}, {"fail": 429, "message": "Too many."}, {"silent": True}]
)
def test_a_keep_of_a_show_that_did_not_happen_is_not_told_as_kept(no):
    out = _keep_show(**{"POST /api/show/rk/keep": no})

    assert out["said"] == [] and len(out["errors"]) == 1


def test_a_kept_show_whose_seasons_cannot_be_read_again_is_kept_without_an_undo():
    was = {"seasons": [{"id": "s1", "keep": None}], "show_kept": None}

    out = _keep_show(**{"GET /api/show/rk/seasons": [was, {"fail": 500}]})

    assert out["said"] == out["after"] == ["Fable Street stays for 30 days"]
    assert out["errors"] == [] and len(out["posts"]) == 1


def test_an_undo_that_stops_half_way_is_not_told_as_done():
    out = _keep_show(**{"POST /api/media/s1/unprotect": {"fail": 429, "message": "Too many."}})

    assert out["after"] == ["Fable Street stays for 30 days"]
    assert out["errors"] == ["Too many."]


@pytest.mark.parametrize("whole", [False, True])
def test_a_keep_of_what_is_already_being_deleted_says_that_it_may_be_gone(whole):
    late = {"keep": {"action": "snoozed"}, "deletion_running": True, "message": "Too late."}

    out = (
        _keep_show(**{"POST /api/show/rk/keep": late})
        if whole
        else _run("keep", routes={"POST /api/media/7/keep": late})
    )

    assert out["said"] == ["Too late."] and len(out["posts"]) == 1


# ── Every title that can go ──


def _line(**over: Any) -> dict[str, Any]:
    item = {
        "media_item_id": "7",
        "ref": "movie-7",
        "title": "Monsoon Hotel",
        "show_title": None,
        "season_number": None,
        "size_bytes": 38 * G,
        "poster_url": "",
        "added_at": None,
        "last_watched_at": None,
        "after_season": None,
    }
    disk = {
        "key": "films",
        "path": "/media/films",
        "reclaimable_bytes": 38 * G,
        "evictable_bytes": 38 * G,
        "more": 3,
        "items": [item, {**item, "media_item_id": "8", "title": "Opal"}],
    }
    answer = {
        "summary": {"titles": 5, "bytes": 38 * G},
        "disks": [disk],
        "not_reclaimable": [
            {**item, "media_item_id": "9", "title": "Emberline", "reason": "hand_picked"}
        ],
    }
    return {**answer, **over}


def test_what_can_go_is_listed_by_disk_with_the_first_marked_and_the_rest_counted():
    out = _run("drawn", place="storage/reclaimable", line=_line())

    assert out["head"] == "5 titles can go, 38 GB"
    assert "Goes next. Never watched" in out["rows"][0]
    assert "Goes next" not in out["rows"][1]
    assert "Hand-picked copy" in out["rows"][2]
    assert "and 3 more" in out["text"]
    assert "Keep Emberline" not in out["named"]
    assert out["gets"][-1] == "/api/dashboard/reclaimable?limit=100"


def test_the_first_title_is_evicting_now_while_room_is_made():
    notices = [{"kind": "making_room", "disk": "films"}]

    out = _run("drawn", place="storage/reclaimable", line=_line(), stats=_stats(notices=notices))

    assert "Evicting now" in out["rows"][0]


def test_with_eviction_off_nothing_is_next_and_the_order_is_what_would_be():
    stats = _stats()
    stats["storage"]["would_be"] = True

    out = _run("drawn", place="storage/reclaimable", line=_line(), stats=stats)

    assert "Goes next" not in out["text"]
    assert out["head"] == "5 titles would go, 38 GB"


# ── Evicted ──


def _evicted(**item: Any) -> dict[str, Any]:
    row = {
        "id": 1,
        "title": "Marble Arcade",
        "kind": "movie",
        "size_bytes": 96 * G,
        "poster_url": "",
        "redownload": {"tmdb_id": 5, "title": "Marble Arcade"},
        "last_watched_at": None,
        "minutes_in": 12,
    }
    group = {
        "day": "d",
        "at": "2026-12-08T10:00:00+00:00",
        "for_title": "Sparrow Hill",
        "keep_free_disk": None,
        "items": [{**row, **item}],
    }
    return {"days": 7, "groups": [group]}


def test_what_was_evicted_is_grouped_and_says_where_a_person_was():
    out = _run("drawn", place="storage/evicted", evicted=_evicted())

    assert out["head"] == "1 title evicted, 96 GB"
    assert "for Sparrow Hill" in out["text"]
    assert "Your place is kept: 12 minutes in" in out["rows"][0]
    assert out["named"] == ["Re-download Marble Arcade"]


def test_what_left_with_its_disk_is_not_counted_as_evicted():
    evicted = _evicted()
    evicted["groups"].append({**evicted["groups"][0], "day": "c", "reason": "its disk is gone"})

    out = _run("drawn", place="storage/evicted", evicted=evicted)

    assert out["head"] == "2 titles not here any more, 192 GB"


def test_re_download_goes_queued_ready_play_and_the_row_leaves():
    out = _run(
        "again",
        place="storage/evicted",
        evicted=_evicted(),
        routes={"GET /api/watch/again?movie=5": {"titles": []}},
    )

    assert out["words"] == ["Re-download", "Queued", "Ready", "Play"]
    assert out["playable"] == ["false", False]
    assert out["posts"] == [["/api/media/redownload", {"tmdb_id": 5, "title": "Marble Arcade"}]]
    assert out["toasts"] == ["Queued Marble Arcade"]
    assert out["clicked"] == ["/#title=tmdb-movie-5"]
    assert out["rows"] == []


def test_a_refused_re_download_puts_the_button_back_and_says_so():
    out = _run(
        "again",
        place="storage/evicted",
        evicted=_evicted(),
        routes={"POST /api/media/redownload": {"fail": 409, "message": "No indexer."}},
    )

    assert out["words"][1] == "Re-download"
    assert out["toasts"] == ["No indexer."]


# ── Loading ──


@pytest.mark.parametrize(
    ("first", "said"),
    [
        pytest.param({"fail": 500}, "Couldn’t load the titles.", id="failed"),
        pytest.param({"fail": 503, "data": {"detail": {"reading": True}}}, "", id="reading"),
    ],
)
def test_a_list_that_did_not_come_is_asked_for_again(first, said):
    url = "GET /api/dashboard/heaviest?kind=movie&limit=8"

    out = _run("retry", routes={url: [first, _heavy(_title())]})

    assert said in out["before"]
    assert "Monsoon Hotel" in out["after"]


def test_a_list_nobody_looks_at_asks_nothing():
    assert _run("hidden")["more"] == 0


# -- Held, empty and stopped disks --


def _held_line(**disk: Any) -> dict[str, Any]:
    line = _line()
    line["disks"][0].update(disk)
    return line


@pytest.mark.parametrize(
    ("held_by", "sum_words", "front"),
    [
        ("limit", "held for today", True),
        ("stopped", "eviction stopped", False),
        ("untrusted", "eviction stopped", False),
        ("downloads_off", "eviction stopped", False),
    ],
)
def test_a_held_disk_says_so_and_only_a_day_s_limit_keeps_what_goes_next(
    held_by, sum_words, front
) -> None:
    stats = _stats(_disk(held_by=held_by))

    out = _run("drawn", place="storage/reclaimable", line=_line(), stats=stats)

    assert f"/media/films{sum_words}" in out["text"]
    assert ("Goes next" in out["rows"][0]) is front


@pytest.mark.parametrize(
    ("held_by", "would_be", "room", "words"),
    [
        ("limit", False, 0, "kept. The day’s limit holds eviction on the /media/films disk."),
        ("stopped", False, 0, "kept. Eviction has stopped on the /media/films disk."),
        (
            "untrusted",
            False,
            0,
            "The /media/films disk can’t be read, so nothing on it is evicted.",
        ),
        ("downloads_off", False, 0, "kept. Downloads are off, so nothing is evicted."),
        ("not_moved_in", False, 0, "kept. A library is being brought in, so nothing is evicted."),
        (
            "limit",
            False,
            1000 * G,
            "room. The day’s limit holds eviction on the /media/films disk.",
        ),
        (None, False, 0, "Nothing can go now."),
        (None, True, 1000 * G, "would go if automatic eviction were on."),
        (None, True, 0, "Nothing would go."),
    ],
)
def test_a_kind_says_why_nothing_of_it_can_go(held_by, would_be, room, words) -> None:
    stats = _stats(_disk(held_by=held_by))
    stats["storage"]["would_be"] = would_be
    stats["storage"]["kinds"]["movie"]["reclaimable_bytes"] = room

    out = _run("drawn", stats=stats)

    assert out["say"].endswith(words)


def test_with_no_title_that_can_go_the_head_says_nothing_can_go_now() -> None:
    line = _line(summary={"titles": 0, "bytes": 0}, disks=[], not_reclaimable=[])

    out = _run("drawn", place="storage/reclaimable", line=line)

    assert out["head"] == "Nothing can go now"


@pytest.mark.parametrize(
    ("disk", "kinds_on", "words"),
    [
        ({"readable": False}, ["films"], "This disk can’t be read, so nothing on it is evicted."),
        ({}, [], "Nothing of your library is on this disk yet."),
        (
            {},
            ["films"],
            "Nothing here can go: what is left is kept, being watched, arrived today or can’t be deleted.",
        ),
    ],
)
def test_a_disk_with_no_line_says_whether_it_is_unread_empty_or_all_kept(
    disk, kinds_on, words
) -> None:
    stats = _stats(_disk(**disk))
    stats["storage"]["kinds"]["movie"]["disks"] = kinds_on

    out = _run("drawn", place="storage/reclaimable", line=_held_line(items=[]), stats=stats)

    assert words in out["text"]


@pytest.mark.parametrize(
    ("amount", "words"),
    [(20 * G, "to keep 20 GB free on /media/tv"), (None, "to keep space free on /media/tv")],
)
def test_titles_evicted_to_keep_room_say_the_amount_of_that_time(amount, words) -> None:
    evicted = _evicted()
    evicted["groups"][0].update(for_title=None, keep_free_disk="/media/tv", keep_free_bytes=amount)

    out = _run("drawn", place="storage/evicted", evicted=evicted)

    assert words in out["text"].replace("\u00a0", " ")


def test_titles_evicted_for_what_is_new_say_so() -> None:
    evicted = _evicted()
    evicted["groups"][0].update(for_title=None, for_new=True)

    out = _run("drawn", place="storage/evicted", evicted=evicted)

    assert "to keep room for new titles" in out["text"]


def test_titles_that_left_with_their_disk_are_headed_by_why() -> None:
    evicted = _evicted()
    evicted["groups"][0].update(for_title=None, reason="Its disk counted as gone")

    out = _run("drawn", place="storage/evicted", evicted=evicted)

    assert "Its disk counted as gone" in out["text"]


# -- A show, deleted --

_SHOW = _title("11", "Fable Street", seasons=2, show_rating_key="rk", media_ids=["11", "12"])
_SEASONS = {
    "items": [{"id": i, "season": n, "bytes": G, "keep": None} for n, i in enumerate(("11", "12"))],
    "show_keep": None,
    "partly": False,
}
_LIST = "/api/dashboard/heaviest?kind=movie&limit=8"


def _delete_show(*answers: dict[str, Any], stays: bool = True, **given: Any) -> Any:
    routes: dict[str, Any] = {"POST /api/media/11/delete": list(answers)}
    if not stays:
        routes[f"GET {_LIST}"] = [_heavy(_SHOW), _heavy()]
        routes[f"GET {_LIST}&also=12"] = _heavy()
    heavy = {"all": _heavy(_SHOW)}
    return _run("remove", heavy=heavy, question=_SEASONS, routes=routes, **given)


def test_a_whole_show_is_asked_about_by_its_key_and_deleted_in_one_post() -> None:
    routes = {f"GET {_LIST}": [_heavy(_SHOW), _heavy()], "POST /api/media/11/delete": {"ok": True}}

    out = _run("remove", heavy={"all": _heavy(_SHOW)}, question=_SEASONS, routes=routes)

    assert "all 2 seasons" in out["asked"][0][1]
    ((url, body),) = out["posts"]
    assert url == "/api/media/11/delete"
    assert (body["seasons"], body["whole_show"]) == (["12"], True)
    assert set(body["shown"]) == {"11", "12"}
    assert out["rows"] == []


def test_a_show_that_is_playing_is_sent_again_whole_once_confirmed() -> None:
    playing = {"fail": 409, "error": "playing", "message": "amy is watching it."}

    out = _delete_show(playing, {"ok": True}, stays=False)

    first, second = (body for _, body in out["posts"])
    assert second == {**first, "even_if_playing": True}


@pytest.mark.parametrize("stays", [True, False])
def test_a_show_only_partly_deleted_is_listed_as_long_as_the_server_lists_it(stays) -> None:
    cut = {"fail": 500, "error": "delete_failed", "message": "Stuck.", "data": {"deleted": ["11"]}}
    routes: dict[str, Any] = {"POST /api/media/11/delete": cut}
    routes[f"GET {_LIST}&also=12"] = _heavy(_SHOW) if stays else _heavy()

    out = _run("remove", heavy={"all": _heavy(_SHOW)}, question=_SEASONS, routes=routes)

    # the season left is asked after however small the show is now
    assert out["gets"][-1] == f"{_LIST}&also=12"
    assert len(out["rows"]) == (1 if stays else 0)
    assert out["busy"] == 0


@pytest.mark.parametrize("stays", [True, False])
def test_a_show_with_a_season_already_deleted_leaves_only_once_the_server_drops_it(stays) -> None:
    gone = {"fail": 409, "error": "already_deleted", "message": "Gone."}
    routes: dict[str, Any] = {"POST /api/media/11/delete": gone}
    routes[f"GET {_LIST}&also=11"] = _heavy(_SHOW) if stays else _heavy()

    out = _run("remove", heavy={"all": _heavy(_SHOW)}, question=_SEASONS, routes=routes)

    assert len(out["rows"]) == (1 if stays else 0)


def test_a_question_not_answered_in_five_seconds_says_it_could_not_be_checked() -> None:
    out = _run("late", question={"hang": True})

    assert "Couldn’t check it" not in out["early"][0]
    assert "Couldn’t check it. Try again." in out["rows"][0]
    assert out["asked"] == 0 and out["posts"] == []


# -- Keeping the list right --


def test_an_undo_of_a_keep_given_up_leaves_the_title_kept_and_says_nothing() -> None:
    keep = {"action": "snoozed", "execute_at": "x", "kept_at": "y"}

    out = _run("keep", routes={"POST /api/media/7/keep": {"keep": keep}}, confirms=False)

    assert out["after"] == ["Monsoon Hotel stays for 30 days"] and out["errors"] == []
    assert [post[0] for post in out["posts"]] == ["/api/media/7/keep"]


def test_deletes_that_end_together_read_the_figures_once() -> None:
    assert _run("ended") == 1


def test_the_open_list_is_asked_for_again_only_once_the_figures_change() -> None:
    changed = _stats(_disk(free_bytes=900 * G))
    routes = {"GET /api/dashboard/stats": [_stats(), _stats(), changed]}

    assert _run("polls", routes=routes) == [[1, 1], [2, 1], [3, 2]]


@pytest.mark.parametrize(
    ("others", "focus"),
    [
        ([_title("8", "Opal")], {"key": "del:8", "tag": "BUTTON"}),
        ([], {"key": None, "tag": "H3"}),
    ],
)
def test_the_focus_of_a_row_that_leaves_goes_to_the_next_one_or_the_head(others, focus) -> None:
    heavy = _heavy(_title(), *others)
    routes = {f"GET {_LIST}": [heavy, _heavy(*others)]}

    assert _run("focus", heavy={"all": heavy}, question=_question(), routes=routes) == focus


# -- On the way back --


def _coming(step: str, **download: Any) -> Any:
    title = {"tmdb_id": 5, "tvdb_id": None, "season": None, "step": step, "pct": None}
    return _run(
        "coming",
        place="storage/evicted",
        evicted=_evicted(),
        downloads=[{"key": "movie-5", **download}] if download else [],
        routes={"GET /api/watch/again?movie=5": {"titles": [title]}},
    )


def test_a_title_coming_back_says_how_far_it_is_and_is_asked_after_less_in_time() -> None:
    out = _coming("queued", state="downloading", percent=40)

    assert out["word"] == "Downloading 40%"
    assert (out["soon"], out["late"]) == (15, 2)


def test_a_title_an_admin_deleted_since_leaves_the_list_unannounced() -> None:
    out = _coming("gone")

    assert out["rows"] == []
    assert not any("ready" in words for words in out["said"])
