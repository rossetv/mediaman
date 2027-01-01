"""The disks' routes: what a page is told of each disk, and what an admin does with one.

Disks are folders in a temporary directory with sizes the test sets; Plex is none unless a test
gives one.
"""

from __future__ import annotations

import json
import shutil
import threading
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mediaman.app import create_app
from mediaman.domain.disks import absence, adding, emptying, measuring
from mediaman.domain.engine import config_store
from mediaman.domain.engine.library import store
from mediaman.platform.storage import mounts
from mediaman.shared.time import now_utc
from mediaman.web.routes.dashboard import _data
from mediaman.web.routes.settings import disks
from tests.helpers.factories import insert_settings

G = 1 << 30

ROUTES = [
    ("GET", "/api/disks"),
    ("GET", "/api/disks/candidates"),
    ("POST", "/api/disks"),
    ("POST", "/api/disks/1/share"),
    ("GET", "/api/disks/1/setup"),
    ("POST", "/api/disks/1/setup"),
    ("PUT", "/api/disks/1"),
    ("GET", "/api/disks/1/stop"),
    ("POST", "/api/disks/1/stop"),
    ("POST", "/api/disks/1/keep"),
    ("POST", "/api/disks/1/use"),
    ("POST", "/api/disks/1/coming"),
    ("GET", "/api/disks/1/gone"),
    ("POST", "/api/disks/1/gone"),
    ("DELETE", "/api/disks/1"),
]


@pytest.fixture(autouse=True)
def _world(monkeypatch, tmp_path):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    monkeypatch.setattr(_data, "_sessions", lambda conn, key: lambda: [])
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda _path: SimpleNamespace(total=1000 * G, used=600 * G, free=400 * G),
    )
    monkeypatch.setattr(mounts, "_MOUNTINFO", str(tmp_path / "none"))
    monkeypatch.setattr(mounts, "candidates", list)
    monkeypatch.setattr(adding, "_plex", lambda _conn: None)
    disks._candidate_reads.reset()


@pytest.fixture
def app(app_factory, conn, db_path):
    return app_factory(disks.router, conn=conn, state_extras={"db_path": str(db_path)})


@pytest.fixture
def client(app, authed_client, conn):
    return authed_client(app, conn, with_reauth=True)


def _disk(conn, tmp_path, name: str, **columns) -> int:
    """A disk in use with a films folder for library 1 or, after the first, for its own."""
    path = tmp_path / name
    (path / "films").mkdir(parents=True)
    (path / "films" / ".mediaman-root").write_text("x")
    values = {"name": name, "path": str(path), "shared": 1, "added_at": "x", **columns}
    disk_id = conn.execute(
        f"INSERT INTO engine_disks ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
        tuple(values.values()),
    ).lastrowid
    root = store.add_root_folder(conn, "movie", str(path / "films"), "x")
    conn.execute(
        "UPDATE engine_root_folders SET disk_id = ?, plex_library_id = '1' WHERE id = ?",
        (disk_id, root),
    )
    if config_store.get_library_settings(conn, "1") is None:
        config_store.set_library_settings(conn, "1", kind="movie", root_folder_id=root)
        insert_settings(conn, plex_libraries=json.dumps(["1"]))
    conn.commit()
    return disk_id


def _listed(client) -> dict[str, dict]:
    answer = client.get("/api/disks")
    assert answer.status_code == 200, answer.text
    return {d["name"]: d for d in answer.json()["disks"]}


def _ago(**span) -> str:
    return (now_utc() - timedelta(**span)).isoformat()


@pytest.mark.parametrize(("method", "path"), ROUTES)
def test_only_an_admin_reads_or_changes_anything(app, viewer_client, conn, method, path) -> None:
    assert viewer_client(app, conn).request(method, path, json={}).status_code == 403
    assert TestClient(app).request(method, path, json={}).status_code == 401


def test_a_change_sent_from_another_site_is_refused(
    conn, db_path, secret_key, authed_client, monkeypatch
) -> None:
    app = create_app()
    app.state.config = SimpleNamespace(secret_key=secret_key)
    client = authed_client(app, conn)

    answer = client.post("/api/disks/1/coming", headers={"Origin": "https://evil.example"})

    assert answer.status_code == 403
    assert "CSRF" in answer.text


def test_each_disk_says_the_weightiest_thing_that_holds(client, conn, tmp_path) -> None:
    media = _disk(conn, tmp_path, "Media")
    _disk(conn, tmp_path, "Garage", bad_since="x")
    _disk(conn, tmp_path, "Satchel", state="empty", away_since=_ago(minutes=2))
    _disk(conn, tmp_path, "Crate", state="empty", bad_since="x")
    _disk(conn, tmp_path, "Trunk", state="emptying", emptying_at="2026-01-01", bad_since="x")
    _disk(conn, tmp_path, "Flash", state="empty")
    _disk(
        conn,
        tmp_path,
        "Passport",
        away_since=_ago(hours=2),
        away_seconds=7200,
        asked_at="x",
        bad_since="x",
    )
    _disk(
        conn,
        tmp_path,
        "Shoebox",
        state="gone",
        gone_at="2026-12-01T10:00:00+00:00",
        gone_said=json.dumps({"kept": 2, "partly": 1, "others": 7, "by": "person"}),
    )
    film = store.add_movie(conn, tmdb_id=1, title="Night Ferry", now="x", plex_library_id="1")
    archive = _disk(conn, tmp_path, "Archive")
    conn.execute(
        "INSERT INTO engine_moves (kind, title_id, from_disk, to_disk, why, state, asked_at)"
        " VALUES ('movie', ?, ?, ?, 'room', 'copying', 'x')",
        (film, media, archive),
    )
    conn.commit()

    found = _listed(client)

    assert {name: d["state"] for name, d in found.items()} == {
        "Media": "moving",
        "Archive": "ok",
        "Garage": "ok",
        "Satchel": "away",
        "Crate": "empty",
        "Trunk": "emptying",
        "Flash": "empty",
        "Passport": "away",
        "Shoebox": "gone",
    }
    # Errors never stand in for the state, nor the state for the errors.
    assert {name for name, d in found.items() if d["errors"]} == {"Garage", "Crate", "Trunk"}
    assert found["Media"]["moving"] == {"title": "Night Ferry", "season": None, "to": "Archive"}
    assert found["Shoebox"]["gone"] == {
        "at": "2026-12-01T10:00:00+00:00",
        "by": "person",
        "kept": 2,
        "partly": 1,
        "others": 7,
        "restart": False,
    }
    assert found["Satchel"]["away"]["was"] == "empty"
    away = found["Passport"]["away"]
    assert (away["asked"], away["can_go"], away["restart"]) == (True, True, False)
    assert timedelta(days=6, hours=21) < datetime.fromisoformat(away["counts_on"]) - now_utc()
    assert (found["Media"]["can_stop"], found["Passport"]["can_stop"]) == (True, False)


def test_the_time_a_disk_counts_as_gone_is_never_named_later_than_it_is(
    client, conn, tmp_path
) -> None:
    looked = now_utc().replace(microsecond=0) - timedelta(seconds=100)
    _disk(conn, tmp_path, "Media")
    _disk(
        conn,
        tmp_path,
        "Passport",
        away_since=_ago(hours=2),
        away_seconds=3600,
        looked_at=looked.isoformat(),
    )

    away = _listed(client)["Passport"]["away"]

    # The time since the last look counts too, at the next one.
    earliest = looked + timedelta(days=7, seconds=-3600)
    assert datetime.fromisoformat(away["counts_on"]) == earliest.replace(second=0)


@pytest.mark.parametrize(
    ("columns", "can_go", "restart"),
    [({"answer": "coming"}, True, False), ({"plex_sees": 1}, False, True)],
    ids=["coming back", "Plex reads it"],
)
def test_no_date_is_given_where_the_disk_will_not_count_as_gone_by_itself(
    client, conn, tmp_path, columns, can_go, restart
) -> None:
    _disk(conn, tmp_path, "Media")
    _disk(conn, tmp_path, "Passport", away_since=_ago(hours=2), away_seconds=7200, **columns)

    away = _listed(client)["Passport"]["away"]

    assert (away["counts_on"], away["can_go"], away["restart"]) == (None, can_go, restart)


@pytest.mark.parametrize("word", ["x", "y"], ids=["its-own", "of-another"])
def test_a_disk_that_is_away_says_that_another_is_in_its_place(client, conn, tmp_path, word):
    _disk(conn, tmp_path, "Media")
    _disk(conn, tmp_path, "Passport", away_since=_ago(hours=2))
    films = tmp_path / "Passport" / "films"
    (films / "Old Harbour").mkdir()
    conn.execute("INSERT INTO engine_meta VALUES (?, ?)", (f"library_seen:{films}", f"1:{word}"))
    conn.commit()

    assert _listed(client)["Passport"]["away"]["replaced"] is (word == "y")


def test_a_disk_has_the_figures_of_disk_space_and_names_the_folders_it_may_not_delete_in(
    client, conn, tmp_path, monkeypatch
) -> None:
    _disk(conn, tmp_path, "Media")

    found = _listed(client)["Media"]

    assert (found["total"], found["free"]) == (1000 * G, 400 * G)
    assert found["by_kind"]["other"] == {"bytes": 600 * G, "may_go": 0}
    assert (found["holds"], found["no_leave"], found["can_stop"]) == (["movie"], [], False)

    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path / "Archive"))
    assert _listed(client)["Media"]["no_leave"] == [str(tmp_path / "Media" / "films")]


def test_a_page_is_told_each_disks_speed_and_the_way_titles_go_by_it(
    client, conn, tmp_path, monkeypatch
) -> None:
    measured = _ago(hours=3)
    ids = {
        name: _disk(conn, tmp_path, name, speed=speed, measured_at=speed and measured, **more)
        for name, speed, more in [
            ("garage", 60_000_000, {}),
            ("flash", 2_500_000_000, {}),
            ("bolt", 2_000_000_000, {}),
            ("archive", 180_000_000, {}),
            ("new", None, {}),
            ("films only", 700_000_000, {"shared": 0}),
            ("drawer", 900_000_000, {"away_since": _ago(hours=1)}),
        ]
    }

    def told() -> dict:
        return client.get("/api/disks").json()

    answer = told()
    of = {d["name"]: (d["speed"], d["measured_at"]) for d in answer["disks"]}
    assert of["flash"] == (2_500_000_000, measured) and of["new"] == (None, None)
    assert of["drawer"] == (900_000_000, measured)
    ways = [["flash", "bolt"], ["archive"], ["garage"], ["new"]]
    assert answer["tiers"] == [[ids[name] for name in tier] for tier in ways]

    monkeypatch.setenv("MEDIAMAN_AUTO_MOVE", "off")
    assert told()["tiers"] == []


@pytest.mark.parametrize(
    ("speed", "more", "first"),
    [
        (2_500_000_000, {}, True),
        (600_000_000, {}, True),
        (200_000_000, {}, False),
        (2_500_000_000, {"away_since": "2026-01-01T00:00:00+00:00"}, False),
    ],
    ids=["fastest", "about as fast", "slower", "away"],
)
def test_a_page_is_told_where_a_kept_disk_takes_new_titles_before_the_shared_ones(
    client, conn, tmp_path, monkeypatch, speed, more, first
) -> None:
    _disk(conn, tmp_path, "Passport", speed=690_000_000)
    _disk(conn, tmp_path, "Archive", speed=180_000_000)
    _disk(conn, tmp_path, "Flash", shared=0, speed=speed, **more)

    assert client.get("/api/disks").json()["kept_first"] is first

    monkeypatch.setenv("MEDIAMAN_AUTO_MOVE", "off")
    assert client.get("/api/disks").json()["kept_first"] is False


def test_the_list_stands_while_no_figures_are_read_yet(client, conn, tmp_path, monkeypatch) -> None:
    from fastapi import HTTPException

    def reading(*_):
        raise HTTPException(503, {"reading": True})

    monkeypatch.setattr(disks, "kept_reading", reading)
    _disk(conn, tmp_path, "Media", away_since=_ago(minutes=2))

    assert _listed(client)["Media"]["state"] == "away"


def test_an_emptying_says_how_far_it_is_and_what_stays(client, conn, tmp_path, monkeypatch) -> None:
    media = _disk(conn, tmp_path, "Media", state="emptying", emptying_at="2026-01-01")
    film = store.add_movie(
        conn,
        tmdb_id=1,
        title="Night Ferry",
        now="x",
        plex_library_id="1",
        root_folder_id=conn.execute("SELECT id FROM engine_root_folders").fetchone()[0],
        path="Night Ferry",
    )
    file_id = store.add_movie_file(conn, film, "a.mkv", "x", size_bytes=30)
    conn.execute("UPDATE engine_movies SET file_id = ?", (file_id,))
    conn.execute(
        "INSERT INTO engine_moves (kind, title_id, from_disk, to_disk, why, state, asked_at,"
        " updated_at, bytes_total) VALUES ('movie', 9, ?, 9, 'emptying', 'done', 'x',"
        " '2026-02-01', 10)",
        (media,),
    )
    conn.commit()
    stays = [emptying.Stays("unread", ["Orbit Seven"], "can’t be read.", 1)]
    left = emptying.Left(stays, True)
    monkeypatch.setattr(emptying, "left", lambda conn, disk_id: left)

    found = _listed(client)["Media"]

    assert found["emptying"] == {
        "moved": 10,
        "of": 40,
        "percent": 25,
        "left": [
            {"code": "unread", "names": ["Orbit Seven"], "said": "can’t be read.", "titles": 1}
        ],
        "rest_moved": True,
        "silent": False,
    }

    left = left._replace(no_room_bytes=30)
    found = _listed(client)["Media"]["emptying"]
    assert (found["moved"], found["of"], found["percent"]) == (10, 10, 100)


@pytest.fixture
def garage(conn, tmp_path, monkeypatch):
    """A disk mediaman sees and does not use, and a Plex with one library of films."""
    insert_settings(conn, plex_libraries=json.dumps(["1"]))
    path = tmp_path / "disks" / "Garage"
    path.mkdir(parents=True)
    monkeypatch.setattr(mounts, "candidates", lambda: [str(path)])
    plex = SimpleNamespace(get_libraries=lambda: [{"id": "1", "type": "movie", "title": "Films"}])
    monkeypatch.setattr(adding, "_plex", lambda _conn: plex)
    return str(path)


def test_a_disk_is_offered_and_added(client, conn, garage) -> None:
    offered = client.get("/api/disks/candidates").json()

    assert offered["libraries"] == [{"id": "1", "name": "Films", "kind": "movie"}]
    [disk] = offered["disks"]
    assert (disk["path"], disk["why_not"], disk["disk_id"]) == (garage, None, None)
    assert disk["no_leave"] == []

    added = client.post("/api/disks", json={"path": garage, "name": "Garage"})

    assert added.status_code == 202
    state = client.get(f"/api/disks/{added.json()['id']}/setup").json()
    assert state["ready"] is False
    assert state["steps"]["folders"] == {"state": "todo", "code": None, "said": None}
    assert _listed(client) == {}
    assert client.get("/api/disks").json()["adding"] == [
        {
            "id": added.json()["id"],
            "name": "Garage",
            "path": garage,
            "total": 1000 * G,
            "free": 400 * G,
            "state": "working",
        }
    ]


@pytest.mark.parametrize(
    ("code", "state"), [("nzbget_busy", "waiting"), ("nzbget_paused", "needs_you")]
)
def test_a_disk_being_set_up_needs_somebody_where_nzbget_was_paused_by_hand(
    client, conn, garage, code, state
) -> None:
    step = {"state": "doing", "code": code, "said": "x"}
    conn.execute(
        "INSERT INTO engine_disks (name, path, state, setup, added_at)"
        " VALUES ('Garage', ?, 'adding', ?, 'x')",
        (garage, json.dumps({"nzbget": step})),
    )
    conn.commit()

    assert [d["state"] for d in client.get("/api/disks").json()["adding"]] == [state]


def test_adding_without_leave_to_delete_names_the_folders(
    client, conn, garage, monkeypatch
) -> None:
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", "/disks/elsewhere")

    [offered] = client.get("/api/disks/candidates").json()["disks"]
    refused = client.post("/api/disks", json={"path": garage, "name": "Garage"})

    assert offered["no_leave"] == [f"{garage}/films"]
    assert refused.status_code == 409
    assert refused.json()["said"].startswith("mediaman may not delete on Garage.")
    assert (refused.json()["error"], refused.json()["folders"]) == (
        "no_leave",
        [f"{garage}/films"],
    )

    conn.execute(
        "INSERT INTO engine_disks (id, name, path, state, setup, added_at)"
        " VALUES (7, 'Garage', ?, 'adding', ?, 'x')",
        (garage, json.dumps({"folders": {"state": "failed", "code": "no_leave", "said": "no"}})),
    )
    conn.commit()
    step = client.get("/api/disks/7/setup").json()["steps"]["folders"]
    assert step["folders"] == [f"{garage}/films"]
    line = f"MEDIAMAN_DELETE_ROOTS: /disks/elsewhere:{garage}/films"
    assert (step["line"], offered["delete_line"], refused.json()["line"]) == (line, line, line)
    assert client.get("/api/disks").json()["adding"][0]["state"] == "needs_you"


def test_a_disk_that_does_not_answer_is_not_waited_for(client, garage, monkeypatch) -> None:
    from mediaman.platform.storage import disk_reads

    held = threading.Event()
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.05)
    monkeypatch.setattr(adding, "candidates", lambda conn, client=None: held.wait(5) and [])

    looked = client.get("/api/disks/candidates")
    added = client.post("/api/disks", json={"path": garage, "name": "Garage"})
    held.set()

    assert (looked.status_code, added.status_code) == (503, 503)


def test_a_disk_is_renamed_to_a_name_no_other_has(client, conn, tmp_path) -> None:
    media = _disk(conn, tmp_path, "Media")
    _disk(conn, tmp_path, "Archive")

    taken = client.put(f"/api/disks/{media}", json={"name": "archive"})
    blank = client.put(f"/api/disks/{media}", json={"name": "  "})
    named = client.put(f"/api/disks/{media}", json={"name": " Attic "})

    assert (taken.status_code, taken.json()["error"]) == (409, "name_taken")
    assert blank.json()["error"] == "bad_name"
    assert named.status_code == 200
    assert set(_listed(client)) == {"Attic", "Archive"}


def test_stopping_a_disk_speaks_the_pages_codes(client, conn, tmp_path, monkeypatch) -> None:
    media = _disk(conn, tmp_path, "Media")

    only = client.post(f"/api/disks/{media}/stop", json={"evict": False, "seen": "s"})

    assert (only.status_code, only.json()["error"]) == (409, "last")
    real = client.get(f"/api/disks/{media}/stop").json()
    assert set(real) == {"ok", "fits", "short", "evicts", "kept_fit", "may_evict", "stays", "seen"}
    back = client.post(f"/api/disks/{media}/use").json()
    assert (back["error"], back["said"]) == (
        "not_now",
        "This disk can’t be taken back into use now.",
    )
    monkeypatch.setattr(
        emptying, "would", lambda conn, disk_id: emptying.Would(False, 5, 2, True, "s1")
    )
    assert client.get(f"/api/disks/{media}/stop").json() == {
        "ok": True,
        "fits": False,
        "short": 5,
        "evicts": 2,
        "kept_fit": True,
        "may_evict": True,
        "stays": 0,
        "seen": "s1",
    }


def test_gone_for_good_is_only_for_a_disk_that_can_go(client, conn, tmp_path, monkeypatch) -> None:
    media = _disk(conn, tmp_path, "Media")
    passport = _disk(conn, tmp_path, "Passport", away_since=_ago(minutes=3))
    counted = []
    monkeypatch.setattr(absence, "count_as_gone", lambda conn, disk_id, by: counted.append(by))

    assert client.get(f"/api/disks/{media}/gone").status_code == 409
    assert client.post(f"/api/disks/{media}/gone").status_code == 409
    assert client.get(f"/api/disks/{passport}/gone").json() == {
        "ok": True,
        "kept": 0,
        "partly": 0,
        "others": 0,
        "evicts": False,
    }
    insert_settings(conn, eviction_mode="on")
    assert client.get(f"/api/disks/{passport}/gone").json()["evicts"] is True
    assert client.post(f"/api/disks/{passport}/gone").status_code == 200
    assert counted == ["person"]

    client.post(f"/api/disks/{passport}/coming")
    assert _listed(client)["Passport"]["away"]["answer"] == "coming"


def test_only_a_disk_that_counts_as_gone_is_taken_off(client, conn, tmp_path, monkeypatch) -> None:
    empty = _disk(conn, tmp_path, "Flash", state="empty")
    gone = _disk(conn, tmp_path, "Shoebox", state="gone", gone_said="{}")
    taken = []
    monkeypatch.setattr(absence, "take_off", lambda conn, plex, disk_id: taken.append(disk_id))

    silent = client.delete(f"/api/disks/{gone}")
    monkeypatch.setattr(adding, "_plex", lambda _conn: object())
    refused = client.delete(f"/api/disks/{empty}")
    done = client.delete(f"/api/disks/{gone}")

    assert (silent.status_code, silent.json()["message"]) == (
        409,
        "Plex isn’t answering. Try again once it does.",
    )
    assert refused.status_code == 409
    assert done.status_code == 200
    assert taken == [gone]
    assert client.delete("/api/disks/99").status_code == 404


@pytest.mark.parametrize(
    ("press", "sent"),
    [("stop", {"evict": True, "seen": "s1"}), ("gone", None)],
    ids=["stop and evict", "gone for good"],
)
def test_a_press_that_takes_titles_away_asks_for_the_password_first(
    app, authed_client, conn, tmp_path, monkeypatch, press, sent
) -> None:
    _disk(conn, tmp_path, "Media")
    passport = _disk(conn, tmp_path, "Passport", away_since=_ago(minutes=3))
    done = []
    monkeypatch.setattr(emptying, "stop_using", lambda *a, **k: done.append("stop"))
    monkeypatch.setattr(absence, "count_as_gone", lambda *a, **k: done.append("gone"))
    client = authed_client(app, conn)

    answer = client.post(f"/api/disks/{passport}/{press}", json=sent)

    assert (answer.status_code, answer.json()["error"]) == (403, "reauth_required")
    assert done == []


def test_stopping_a_disk_that_evicts_nothing_asks_for_no_password(
    app, authed_client, conn, tmp_path, monkeypatch
) -> None:
    media = _disk(conn, tmp_path, "Media")
    done = []
    monkeypatch.setattr(emptying, "stop_using", lambda *a, **k: done.append(k["evict"]))

    answer = authed_client(app, conn).post(
        f"/api/disks/{media}/stop", json={"evict": False, "seen": "s1"}
    )

    assert answer.status_code == 200
    assert done == [False]


def test_with_downloads_off_there_are_no_disks_to_ask_about(client, monkeypatch) -> None:
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")

    answers = {(m, p): client.request(m, p, json={}).status_code for m, p in ROUTES}

    assert answers == dict.fromkeys(ROUTES, 404)


def test_a_stop_without_leave_to_evict_evicts_nothing_whatever_was_seen(
    client, conn, tmp_path, monkeypatch
) -> None:
    media = _disk(conn, tmp_path, "Media")
    _disk(conn, tmp_path, "Archive")
    over = emptying.Would(False, 100 * G, 1, True, "s1")
    monkeypatch.setattr(emptying, "_plan", lambda _conn, _disk_id: (over, ["7"]))

    answer = client.post(f"/api/disks/{media}/stop", json={"evict": False, "seen": "s1"})

    assert (answer.status_code, answer.json()["error"]) == (409, "changed")
    assert (
        conn.execute("SELECT state FROM engine_disks WHERE id = ?", (media,)).fetchone()[0]
        == "in_use"
    )


def test_an_emptying_that_waits_for_plex_says_so(client, conn, tmp_path) -> None:
    media = _disk(conn, tmp_path, "Media", state="emptying", emptying_at="2026-01-01")
    assert _listed(client)["Media"]["emptying"]["silent"] is False

    conn.execute(
        "INSERT INTO engine_moves (kind, title_id, from_disk, to_disk, why, state, error, asked_at)"
        " VALUES ('movie', 9, ?, 9, 'emptying', 'queued', 'plex_silent', 'x')",
        (media,),
    )
    conn.commit()

    assert _listed(client)["Media"]["emptying"]["silent"] is True


def test_a_disk_that_cannot_be_read_keeps_the_size_it_last_had(
    client, conn, tmp_path, monkeypatch
) -> None:
    media = _disk(conn, tmp_path, "Media")
    figures = {media: {"total_bytes": 5 * G, "free_bytes": G, "kinds": {}}}
    monkeypatch.setattr(disks, "_figures", lambda *a: figures)
    assert _listed(client)["Media"]["size"] == 5 * G
    monkeypatch.setattr(shutil, "disk_usage", lambda _: shutil._ntuple_diskusage(5 * G, 0, 0))
    measuring.note_sizes(conn)

    figures.clear()
    found = _listed(client)["Media"]

    assert (found["total"], found["size"]) == (0, 5 * G)


def test_a_disk_still_being_added_is_given_up_and_plexs_folders_stay(
    client, conn, garage, monkeypatch
) -> None:
    listed = {"1": ["/elsewhere/films"]}
    plex = SimpleNamespace(
        get_libraries=lambda: [{"id": "1", "type": "movie", "title": "Films"}],
        folders=lambda library: listed[library],
    )
    monkeypatch.setattr(adding, "_plex", lambda _conn: plex)
    added = client.post("/api/disks", json={"path": garage, "name": "Garage"}).json()["id"]
    assert client.get(f"/api/disks/{added}/setup").json()["can_cancel"] is True

    done = client.delete(f"/api/disks/{added}")

    assert done.status_code == 200, done.text
    assert client.get("/api/disks").json()["adding"] == []
    assert listed == {"1": ["/elsewhere/films"]}
    assert [d["path"] for d in client.get("/api/disks/candidates").json()["disks"]] == [garage]


def test_a_disk_that_is_in_use_is_not_given_up(client, conn, tmp_path, monkeypatch) -> None:
    ready = _disk(conn, tmp_path, "Flash")
    monkeypatch.setattr(adding, "_plex", lambda _conn: object())

    refused = client.delete(f"/api/disks/{ready}")

    assert refused.status_code == 409
    assert list(_listed(client)) == ["Flash"]
    assert client.get(f"/api/disks/{ready}/setup").json()["can_cancel"] is False


def test_a_disk_whose_sharing_has_not_ended_is_still_being_set_up(client, conn, tmp_path) -> None:
    """Every step is done and the disk's speed is still being measured."""
    _disk(conn, tmp_path, "Media")
    done = json.dumps({step: {"state": "done", "code": None} for step in ("folders", "plex")})
    garage = _disk(conn, tmp_path, "Garage", shared=0, setup=done)

    assert _listed(client)["Garage"]["can_share"] is False
    assert client.get(f"/api/disks/{garage}/setup").json()["ready"] is False
    [adding_now] = client.get("/api/disks").json()["adding"]
    assert (adding_now["id"], adding_now["state"]) == (garage, "working")
    offered = client.get("/api/disks/candidates").json()["disks"]
    assert garage not in [d["disk_id"] for d in offered]


def test_a_disk_stopped_meanwhile_is_no_longer_being_set_up(client, conn, tmp_path) -> None:
    done = json.dumps({"folders": {"state": "done", "code": None}})
    garage = _disk(conn, tmp_path, "Garage", shared=0, setup=done, state="emptying")

    assert client.get(f"/api/disks/{garage}/setup").status_code == 404
