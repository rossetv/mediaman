"""A wrong match in Plex put right by itself, over a stand-in that answers as a real server was seen
to: the match changes at once and its ids a moment later, the key and what was watched stay, and
an item that gets the match of another one of its library is merged into it and gone."""

from __future__ import annotations

import io
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qsl, urlsplit

import pytest
import requests

from mediaman.domain.engine import config_store
from mediaman.domain.engine.library import plex_match, store
from mediaman.domain.engine.library.plex_mend import mend
from mediaman.domain.library.metadata import _plex_session
from mediaman.domain.library.metadata import plex as plex_module
from mediaman.domain.library.metadata.plex import PlexClient
from mediaman.domain.library.scanner.repository.media_items import upsert_media_item
from mediaman.web.repository import activity
from mediaman.web.repository.history import Viewer
from mediaman.web.routes import history
from tests.helpers.factories import insert_settings

NOON = datetime(2026, 3, 1, 12, tzinfo=UTC)
STAMP = NOON.isoformat()
OURS, THEIRS, THIRD = "plex://movie/ours", "plex://movie/theirs", "plex://movie/third"
SHOW, OTHER_SHOW = "plex://show/ours", "plex://show/theirs"
#: What Plex's own catalogue knows: name, year and ids by guid.
CATALOGUE = {
    OURS: ("Salt Road", "2020", ["imdb://tt0000031", "tmdb://31"]),
    THEIRS: ("Salt Road", "2020", ["imdb://tt0000032", "tmdb://32"]),
    THIRD: ("Salt Road Again", "2021", ["tmdb://33"]),
    SHOW: ("Harbour Lights", "2001", ["tmdb://7001", "tvdb://9001"]),
    OTHER_SHOW: ("Harbour Lights", "2020", ["tmdb://7002", "tvdb://9002"]),
}
FILM = "/films/Salt Road (2020)/Salt Road.mkv"


class StandIn:
    def __init__(self) -> None:
        self.items: dict[str, dict] = {}
        self.found = {"tmdb-31": [OURS], "tt0000031": [OURS], "tmdb-7001": [SHOW]}
        self.matched: list[str] = []
        #: What Plex does with a match it is told of: take it, or answer and keep the old one.
        self.takes = True
        #: What it answers, by the method and the item, instead of doing it: a status, or nothing.
        self.refuses: dict[tuple[str, str], int | None] = {}
        #: Its clock, and how long after a change of a match its ids come.
        self.time = 0.0
        self.ids_take = 2.0
        self.away_after: int | None = None
        self.asked = 0
        self.writes = 0

    def add(self, key: str, guid: str, *files: str, library: str = "1") -> None:
        self.items[key] = {
            "guid": guid, "ids": CATALOGUE[guid][2], "ids_at": 0.0, "files": list(files),
            "library": library, "viewCount": "1", "viewOffset": "90000", "typed": False,
        }  # fmt: skip

    def person(self, key: str, guid: str) -> None:
        self.items[key].update(guid=guid, ids=CATALOGUE[guid][2])

    def _xml(self, key: str, *, whole: bool = True) -> ET.Element:
        item = self.items[key]
        name, year, _ = CATALOGUE[item["guid"]]
        show = "/show/" in item["guid"]
        node = ET.Element(
            "Directory" if show else "Video", ratingKey=key, type="show" if show else "movie",
            guid=item["guid"], title=name, year=year,
        )  # fmt: skip
        if self.time >= item["ids_at"]:
            item["ids"] = CATALOGUE[item["guid"]][2]
        for i in item["ids"]:
            ET.SubElement(node, "Guid", id=i)
        if item["typed"]:
            ET.SubElement(node, "Field", name="title", locked="1")
        if whole and not show:
            self._parts(node, item)
        return node

    def _parts(self, node: ET.Element, item: dict) -> None:
        for path in item["files"]:
            ET.SubElement(ET.SubElement(node, "Media"), "Part", file=path)

    def answer(
        self, method: str, path: str, asked: dict[str, str]
    ) -> tuple[int, ET.Element | None]:
        root = ET.Element("MediaContainer", machineIdentifier="m1")
        parts = path.strip("/").split("/")
        if path.startswith("/library/sections/"):
            for key, item in self.items.items():
                if item["library"] == parts[2] and item["guid"] == asked["guid"]:
                    root.append(self._xml(key))
        elif path.startswith("/library/metadata/"):
            key, what = parts[2], parts[3] if len(parts) > 3 else ""
            if key not in self.items:
                return 404, None
            if method == "PUT":
                if asked.get("year") == "":
                    return 400, None
                self._match(key, asked["guid"])
                return 200, None
            if what == "matches":
                assert asked["manual"] == "1"
                for guid in self.found.get(asked["title"], []):
                    name, year, _ = CATALOGUE[guid]
                    ET.SubElement(root, "SearchResult", guid=guid, name=name, year=year)
            elif what == "allLeaves":
                self._parts(ET.SubElement(root, "Video"), self.items[key])
            else:
                root.append(self._xml(key))
        return 200, root

    def _match(self, key: str, guid: str) -> None:
        self.writes += 1
        self.matched.append(guid)
        if not self.takes:
            return
        item = self.items[key]
        for other, there in self.items.items():
            if other != key and there["guid"] == guid and there["library"] == item["library"]:
                there["files"] += item["files"]
                del self.items[key]
                return
        item.update(guid=guid, ids_at=self.time + self.ids_take)

    def request(self, _session, method, url, params=None, **_kwargs):
        self.asked += 1
        if self.away_after is not None and self.asked > self.away_after:
            raise requests.ConnectionError("away")
        split = urlsplit(url)
        asked_of = (method.upper(), split.path.removeprefix("/library/metadata/").split("/")[0])
        refused = self.refuses.get(asked_of, 200)
        if refused is None:
            raise requests.ReadTimeout("slow")
        status, root = (
            self.answer(
                method.upper(), split.path, dict(parse_qsl(split.query, keep_blank_values=True))
            )
            if refused == 200
            else (refused, None)
        )
        answer = requests.Response()
        answer.status_code = status
        answer.raw = io.BytesIO(b"" if root is None else ET.tostring(root))
        answer.url = url
        answer.encoding = "utf-8"
        return answer


@pytest.fixture
def plex(monkeypatch) -> StandIn:
    standin = StandIn()
    monkeypatch.setattr(
        requests.Session, "request", lambda s, m, u, **k: standin.request(s, m, u, **k)
    )
    for module in (plex_module, _plex_session):
        monkeypatch.setattr(
            module, "resolve_safe_outbound_url", lambda url, **k: (True, None, None)
        )
    return standin


@pytest.fixture
def run(conn, plex):
    def run(*, after=timedelta(0)) -> None:
        def sleep(seconds: float) -> None:
            plex.time += seconds

        plex.time += 1800
        mend(
            conn, lambda: PlexClient("http://plex.test:32400", "token"), NOON + after,
            sleep=sleep, clock=lambda: plex.time,
        )  # fmt: skip

    return run


def _fetched(conn) -> None:
    """The files were downloaded for their title."""
    conn.execute("PRAGMA foreign_keys = OFF")
    for table in ("engine_movie_files", "engine_episode_files"):
        conn.execute(f"UPDATE {table} SET imported_from_grab_id = 1")
    conn.commit()


def _synced(conn, key, guid, *paths, library="1", season=None):
    """What a sync stores of what Plex has."""
    name, year, ids = CATALOGUE[guid]
    of = {i.split("://")[0]: int(i.split("://")[1]) for i in ids if not i.startswith("imdb")}
    upsert_media_item(
        conn,
        item={
            "plex_rating_key": key, "title": name, "year": int(year), "tmdb_id": of["tmdb"],
            "tvdb_id": of.get("tvdb"), "file_path": paths[0],
            "tracked_files": [{"path": p, "size": 1} for p in paths],
            **({"show_title": name, "season_number": 1, "show_rating_key": season} if season else {}),
        },
        library_id=library, media_type="tv" if season else "movie", import_date=STAMP,
    )  # fmt: skip
    conn.commit()


@pytest.fixture
def film(conn, plex) -> StandIn:
    """Our film, which Plex has under another of the same name and year."""
    root = store.add_root_folder(conn, "movie", "/films", STAMP)
    movie = store.add_movie(
        conn, tmdb_id=31, imdb_id="tt0000031", title="Salt Road", now=STAMP, year=2020,
        root_folder_id=root, path="Salt Road (2020)",
    )  # fmt: skip
    store.add_movie_file(conn, movie, "Salt Road.mkv", STAMP)
    _fetched(conn)
    plex.add("300", THEIRS, FILM)
    _synced(conn, "300", THEIRS, FILM)
    return plex


def _told(conn) -> list[str]:
    return [plex_match.told(m) for m in plex_match.mismatches(conn)]


def _said(conn) -> list[str]:
    return [
        row[0]
        for row in conn.execute("SELECT detail FROM audit_log WHERE action = 'plex_match_mended'")
    ]


FACT = "Plex has this under another title."
PROMISE = f"{FACT} mediaman is putting it right."


def test_a_wrong_match_is_put_right_by_id_and_said_once(conn, film, run):
    assert _told(conn) == [PROMISE]

    run()
    run()

    assert film.matched == [OURS]
    # Told by the same key, with what was watched of it as it was.
    item = film.items["300"]
    assert (item["guid"], item["viewCount"], item["viewOffset"]) == (OURS, "1", "90000")
    # The pages say so at once, before another sync.
    assert _told(conn) == []
    assert _said(conn) == ["Plex had this film under another title of the same name. Put right."]


@pytest.fixture
def show(conn, plex) -> StandIn:
    """Our show, of two seasons, which Plex has under a newer one of its name."""
    root = store.add_root_folder(conn, "tv", "/tv", STAMP)
    show = store.add_series(
        conn, tmdb_id=7001, tvdb_id=9001, title="Harbour Lights", now=STAMP, year=2001,
        root_folder_id=root, path="Harbour Lights",
    )  # fmt: skip
    files = [f"/tv/Harbour Lights/{n}.mkv" for n in ("one", "two")]
    for number, name in enumerate(("one", "two"), 1):
        store.add_episode_file(conn, store.add_episode(conn, show, number, 1), f"{name}.mkv", STAMP)
    _fetched(conn)
    plex.add("20", OTHER_SHOW, *files, library="2")
    _synced(conn, "200", OTHER_SHOW, files[0], library="2", season="20")
    _synced(conn, "201", OTHER_SHOW, files[1], library="2", season="20")
    return plex


def test_a_show_is_put_right_with_all_its_seasons(conn, show, run):
    run()

    assert show.matched == [SHOW]
    assert _told(conn) == []
    assert _said(conn) == ["Plex had this show as Harbour Lights (2020). Put right."]


@pytest.mark.parametrize(
    ("found", "taken"),
    [
        ({}, []),
        ({"tmdb-31": [OURS, THIRD]}, []),
        ({"tmdb-31": [OURS, THIRD], "tt0000031": [THIRD, THEIRS, OURS]}, []),
        ({"tmdb-31": [OURS, THIRD], "tt0000031": [THEIRS, OURS]}, [OURS]),
        ({"tt0000031": [OURS]}, [OURS]),
        ({"tmdb-31": [SHOW]}, []),
    ],
    ids=["none", "two", "two shared", "one shared", "by the second id", "a show for a film"],
)
def test_a_match_is_changed_only_where_an_id_leads_to_one(conn, film, found, taken, run):
    film.found = found

    run()

    assert film.matched == taken
    assert _told(conn) == ([] if taken else [FACT])


def test_a_title_that_could_not_be_put_right_is_tried_again_after_a_day_a_week_and_a_month(
    conn, film, run
):
    film.found = {}
    tried = []
    for day in range(80):
        before = film.asked
        run(after=timedelta(days=day))
        if film.asked != before:
            tried.append(day)

    assert tried == [0, 1, 8, 38, 68]


def test_a_match_plex_answers_to_but_does_not_take_changes_nothing(conn, film, run):
    film.takes = False

    run()

    assert (film.items["300"]["guid"], film.matched) == (THEIRS, [OURS])
    assert (_said(conn), _told(conn)) == ([], [FACT])


def test_a_match_that_turns_out_not_to_be_ours_is_put_back(conn, film, run):
    film.found = {"tmdb-31": [THIRD]}

    run()

    assert film.matched == [THIRD, THEIRS]
    assert film.items["300"]["guid"] == THEIRS
    assert (_said(conn), _told(conn)) == ([], [FACT])


def test_a_match_with_no_year_is_put_back_too(conn, film, monkeypatch, run):
    monkeypatch.setitem(CATALOGUE, THEIRS, ("Salt Road", "", ["tmdb://32"]))
    film.found = {"tmdb-31": [THIRD]}

    run()

    assert film.items["300"]["guid"] == THEIRS


def test_an_item_with_a_file_that_is_not_ours_is_left_alone(conn, film, run):
    film.items["300"]["files"].append("/films/Salt Road/another.mkv")

    run()

    assert film.matched == []


def test_a_file_only_plexs_word_gave_its_title_is_left_alone(conn, film, run):
    # The engine took it in as Plex had it, so the match may have been put right since.
    conn.execute("UPDATE engine_movie_files SET imported_from_grab_id = NULL")
    assert _told(conn) == [FACT]
    run()
    assert film.asked == 0

    # One an earlier app had is that app's word.
    conn.execute(
        "INSERT INTO arr_id_map (service, arr_kind, arr_id, engine_id)"
        " SELECT 'radarr', 'moviefile', 5, id FROM engine_movie_files"
    )
    run()
    assert film.matched == [OURS]


def test_an_item_that_would_be_merged_into_another_is_left_alone(conn, film, run):
    film.add("400", OURS, "/films/Salt Road 2/other.mkv")

    run()

    assert (film.matched, set(film.items)) == ([], {"300", "400"})


def test_an_item_merged_all_the_same_is_let_go(conn, film, monkeypatch, run):
    film.add("400", OURS, "/films/Salt Road 2/other.mkv")
    monkeypatch.setattr(PlexClient, "has_match", lambda *_, **__: False)

    run()

    assert (set(film.items), _said(conn), plex_match.notes(conn)) == ({"400"}, [], {})


def test_an_item_plex_no_longer_has_is_passed_over(conn, film, run):
    del film.items["300"]

    run()

    assert (film.matched, _said(conn)) == ([], [])


@pytest.mark.parametrize("to", [THIRD, THEIRS], ids=["a third", "the one it had"])
def test_a_match_a_person_changes_after_ours_stays_for_good(conn, film, to, run):
    run()
    film.person("300", to)
    _synced(conn, "300", to, FILM)

    for day in (1, 100, 400):
        run(after=timedelta(days=day))

    assert (film.matched, film.items["300"]["guid"]) == ([OURS], to)
    assert _told(conn) == [FACT]


def test_an_item_plex_lists_anew_is_put_right_again(conn, film, run):
    run()
    # Its file was replaced, and Plex matched what it found by itself.
    del film.items["300"]
    conn.execute("DELETE FROM media_items")
    film.add("301", THEIRS, FILM)
    _synced(conn, "301", THEIRS, FILM)

    run()

    assert film.matched == [OURS, OURS]


@pytest.mark.parametrize("since", ["the last sync", "the first look"])
def test_a_match_a_person_changes_before_ours_is_left(conn, film, since, run):
    if since == "the first look":
        film.found = {}
        run()
        film.found = {"tmdb-31": [OURS]}
        _synced(conn, "300", THIRD, FILM)
    film.person("300", THIRD)

    run(after=timedelta(days=2))

    assert film.matched == []


def test_a_title_a_person_typed_in_plex_is_left(conn, film, run):
    film.items["300"]["typed"] = True

    run()

    assert film.matched == []


def test_one_put_right_by_someone_else_since_the_sync_is_neither_touched_nor_claimed(
    conn, film, run
):
    film.person("300", OURS)

    run()

    assert (film.matched, _said(conn), _told(conn)) == ([], [], [])

    # It was right, so what comes after is a person's too.
    film.person("300", THEIRS)
    _synced(conn, "300", THEIRS, FILM)
    run()
    assert film.matched == []


@pytest.mark.parametrize("kept", [True, False], ids=["ours", "not ours"])
def test_plex_going_away_in_the_middle_is_seen_to_when_it_is_back(conn, film, kept, run):
    film.found = {"tmdb-31": [OURS if kept else THIRD]}
    known = film.request

    def cut(session, method, url, **kwargs):
        answer = known(session, method, url, **kwargs)
        if method == "PUT" and film.away_after is None:
            film.away_after = film.asked
        return answer

    film.request = cut
    run()
    assert _said(conn) == []

    film.away_after = 10_000
    # A sync may have stored the new match meanwhile, so that nothing looks wrong.
    guid = film.items["300"]["guid"]
    _synced(conn, "300", guid, FILM)
    run(after=timedelta(minutes=30))

    assert film.items["300"]["guid"] == (OURS if kept else THEIRS)
    assert len(_said(conn)) == int(kept)


def test_plex_away_from_the_start_costs_no_try(conn, film, run):
    film.away_after = 0
    with pytest.raises(requests.ConnectionError):
        run()
    film.away_after = None

    run(after=timedelta(minutes=30))

    assert film.matched == [OURS]


def test_a_library_with_nothing_wrong_connects_to_no_plex(conn, film, run):
    _synced(conn, "300", OURS, FILM)

    run()

    assert film.asked == 0


def test_activity_and_the_events_say_what_was_put_right(conn, film, run):
    run()
    row = conn.execute("SELECT * FROM audit_log WHERE action = 'plex_match_mended'").fetchone()

    viewer = Viewer(1, "ann", STAMP, is_admin=True)
    [day] = activity.days(conn, viewer, datetime.now(UTC), UTC)
    [line] = day.lines
    assert f"{line.before} {line.title} {line.after}" == (
        "Plex had Salt Road under another title. Put right."
    )
    said = history.describe(
        event_id=row["id"], action=row["action"], detail=row["detail"], actor=None,
        action_label=history.ACTION_LABELS[row["action"]], created_at=row["created_at"],
        is_security=False, title="Salt Road", media_item_id=row["media_item_id"],
        plex_rating_key="300", space_impact="",
    )  # fmt: skip
    assert said.summary == _said(conn)[0]


def _seen_right_then_changed(conn, film, run, to):
    _synced(conn, "300", OURS, FILM)
    run()
    film.person("300", to)
    _synced(conn, "300", to, FILM)


@pytest.mark.parametrize("to", [THIRD, THEIRS], ids=["a third", "one of the same name"])
def test_a_match_plex_had_right_by_itself_and_a_person_changed_stays_for_good(conn, film, run, to):
    _seen_right_then_changed(conn, film, run, to)

    for day in (0, 100, 400):
        run(after=timedelta(days=day))

    assert (film.matched, _told(conn)) == ([], [FACT])


def test_a_show_seen_right_and_changed_by_a_person_stays(conn, show, run):
    wrong = [tuple(r) for r in conn.execute("SELECT id, tmdb_id, tvdb_id FROM media_items")]
    conn.execute("UPDATE media_items SET tmdb_id = 7001, tvdb_id = 9001")
    conn.commit()
    run()
    conn.executemany("UPDATE media_items SET tmdb_id = ?2, tvdb_id = ?3 WHERE id = ?1", wrong)
    conn.commit()

    run()

    assert (show.matched, _told(conn)) == ([], [FACT, FACT])


def test_one_a_person_puts_right_between_two_tries_and_changes_again_stays(conn, film, run):
    film.found = {}
    run()
    film.found = {"tmdb-31": [OURS]}
    _seen_right_then_changed(conn, film, run, THEIRS)

    run(after=timedelta(days=100))

    assert film.matched == []


def test_a_match_another_item_has_too_is_never_left(conn, film, run):
    # Put back, it would merge the two.
    film.add("400", THEIRS, "/films/Salt Road 2/other.mkv")

    run()

    assert (film.matched, set(film.items)) == ([], {"300", "400"})


def test_an_old_match_another_item_got_meanwhile_is_not_put_back(conn, film, run, caplog):
    film.found = {"tmdb-31": [THIRD]}
    known = film._match

    def match(key, guid):
        known(key, guid)
        film.add("400", THEIRS, "/films/Salt Road 2/other.mkv")

    film._match = match

    for day in (0, 100):
        run(after=timedelta(days=day))

    assert (film.matched, set(film.items)) == ([THIRD], {"300", "400"})
    assert _said(conn) == []
    assert "another item has its old match" in caplog.text


def test_a_shows_wrong_tvdb_id_leads_nowhere_by_itself(conn, show, run, monkeypatch):
    wrong = "plex://show/wrong"
    monkeypatch.setitem(CATALOGUE, wrong, ("Harbour", "1990", ["tmdb://7009", "tvdb://9001"]))
    show.found = {"tvdb-9001": [wrong]}

    run()

    assert (show.matched, _said(conn)) == ([], [])


@pytest.mark.parametrize(
    "ids",
    [["tmdb://7001", "tvdb://9009"], ["tmdb://7009", "tvdb://9001"], ["tvdb://9001"]],
    ids=["another tvdb id", "another tmdb id", "no tmdb id"],
)
def test_a_match_with_an_id_that_says_otherwise_is_put_back(conn, show, run, monkeypatch, ids):
    monkeypatch.setitem(CATALOGUE, SHOW, ("Harbour Lights", "2001", ids))

    run()
    run()

    assert (show.matched, show.items["20"]["guid"]) == ([SHOW, OTHER_SHOW], OTHER_SHOW)
    assert _said(conn) == []


def _more_films(conn, plex, count) -> list[str]:
    """That many more of our films, each under another title in Plex."""
    root = conn.execute("SELECT id FROM engine_root_folders").fetchone()[0]
    keys = []
    for n in range(count):
        path, key, wrong = f"Tide {n}", f"50{n}", f"plex://movie/wrong{n}"
        movie = store.add_movie(
            conn, tmdb_id=500 + n, title=path, now=STAMP, year=2020, root_folder_id=root, path=path
        )
        store.add_movie_file(conn, movie, "it.mkv", STAMP)
        CATALOGUE[wrong] = (f"Ebb {n}", "2020", [f"tmdb://{600 + n}"])
        CATALOGUE[f"plex://movie/right{n}"] = (path, "2020", [f"tmdb://{500 + n}"])
        plex.found[f"tmdb-{500 + n}"] = [f"plex://movie/right{n}"]
        plex.add(key, wrong, f"/films/{path}/it.mkv")
        _synced(conn, key, wrong, f"/films/{path}/it.mkv")
        keys.append(key)
    _fetched(conn)
    return keys


@pytest.fixture
def catalogue(monkeypatch):
    """Lets a test add to it."""
    monkeypatch.setitem(globals(), "CATALOGUE", dict(CATALOGUE))


@pytest.mark.parametrize("answer", [None, 500], ids=["too slow", "an error"])
def test_titles_plex_has_trouble_with_do_not_keep_the_others_waiting(
    conn, film, run, catalogue, answer
):
    # They come first, and are as many as one run takes on.
    _more_films(conn, film, 3)
    film.refuses = {("GET", key): answer for key in ("300", "500", "501")}

    run()
    run()

    assert film.matched == ["plex://movie/right2"]
    film.refuses = {}
    run(after=timedelta(days=1))
    assert set(film.matched) == {OURS, *(f"plex://movie/right{n}" for n in range(3))}


def test_a_match_plex_refuses_to_change_is_tried_again_later_and_promises_nothing(conn, film, run):
    film.refuses = {("PUT", "300"): 400}
    run()
    run()
    assert (_told(conn), _said(conn)) == ([FACT], [])

    film.refuses = {}
    run()
    assert film.matched == []
    run(after=timedelta(days=1))
    assert film.matched == [OURS]


def test_ids_that_come_after_the_run_has_ended_are_seen_at_the_next(conn, film, run):
    film.ids_take = 600
    began = film.time

    run()
    assert film.time - began - 1800 <= 61
    assert (film.matched, _said(conn)) == ([OURS], [])

    run()
    assert film.matched == [OURS]
    assert len(_said(conn)) == 1


def test_a_run_begins_no_other_title_once_its_time_is_up(conn, film, run, catalogue):
    _more_films(conn, film, 1)
    film.ids_take = 600

    run()

    assert len(film.matched) == 1


def test_an_item_that_changes_while_plex_is_asked_is_not_written_to(conn, film, run):
    known = film.answer

    def answer(method, path, asked):
        if path.endswith("/matches"):
            film.person("300", THIRD)
        return known(method, path, asked)

    film.answer = answer
    run()
    _synced(conn, "300", THIRD, FILM)
    run()
    run(after=timedelta(days=100))

    assert film.matched == []


def test_a_film_with_two_versions_is_put_right_if_both_are_ours(conn, film, run):
    second = FILM.replace(".mkv", " 4K.mkv")
    film.items["300"]["files"].append(second)
    _synced(conn, "300", THEIRS, FILM, second)
    movie = conn.execute("SELECT id FROM engine_movies").fetchone()[0]
    store.add_movie_file(conn, movie, "Salt Road 4K.mkv", STAMP)
    _fetched(conn)

    run()

    assert (film.matched, _told(conn)) == ([OURS], [])


def test_a_film_plex_sees_at_a_path_of_its_own_is_put_right(conn, film, run):
    root = conn.execute("SELECT id FROM engine_root_folders").fetchone()[0]
    config_store.set_library_settings(conn, "1", kind="movie", root_folder_id=root)
    insert_settings(conn, setup_plex_locations='{"1": ["/data/films"]}')
    film.items["300"]["files"] = [f"/data{FILM}"]
    _synced(conn, "300", THEIRS, FILM)

    run()

    assert film.matched == [OURS]


@pytest.mark.parametrize("ours_first", [True, False], ids=["seen right", "tried"])
def test_a_persons_match_stays_when_its_item_was_missing_from_a_scan(conn, film, run, ours_first):
    if ours_first:
        _synced(conn, "300", OURS, FILM)
    run()
    conn.execute("DELETE FROM media_items")
    conn.commit()
    for day in (1, 200):
        run(after=timedelta(days=day))
    film.person("300", THEIRS)
    _synced(conn, "300", THEIRS, FILM)

    run(after=timedelta(days=201))

    assert film.items["300"]["guid"] == THEIRS


def test_notes_of_items_missing_for_more_than_a_year_are_dropped(conn, film, run):
    _synced(conn, "300", OURS, FILM)
    run()
    run(after=timedelta(days=300))
    conn.execute("DELETE FROM media_items")
    conn.commit()

    run(after=timedelta(days=600))
    assert len(plex_match.notes(conn)) == 1
    run(after=timedelta(days=700))
    assert plex_match.notes(conn) == {}


def test_a_sync_with_nothing_new_opens_no_write(conn, film, run):
    _synced(conn, "300", OURS, FILM)
    run()
    asked: list[str] = []
    conn.set_trace_callback(asked.append)

    run()

    conn.set_trace_callback(None)
    assert asked
    assert [sql for sql in asked if sql.startswith("BEGIN")] == []


def test_what_a_sync_costs_grows_with_the_library_and_not_with_its_square(conn, film, run):
    def steps_with(films: range) -> int:
        conn.executemany(
            "INSERT INTO engine_movies (tmdb_id, title, added_at) VALUES (?, 'x', '')",
            [(1000 + n,) for n in films],
        )
        conn.executemany(
            "INSERT INTO media_items (id, title, media_type, plex_library_id, plex_rating_key,"
            " added_at, file_path, file_size_bytes, tmdb_id)"
            " VALUES (?1, 'x', 'movie', 1, ?1, '', '', 1, ?1)",
            [(1000 + n,) for n in films],
        )
        conn.commit()
        steps = 0

        def step() -> int:
            nonlocal steps
            steps += 1
            return 0

        conn.set_progress_handler(step, 100)
        run()
        conn.set_progress_handler(None, 0)
        return steps

    _synced(conn, "300", OURS, FILM)
    small = steps_with(range(200))
    assert steps_with(range(200, 1600)) < small * 16


def test_an_old_match_a_person_puts_back_before_our_ids_came_stays(conn, film, run):
    film.ids_take = 600
    run()
    film.person("300", THEIRS)

    for day in (0, 1, 30, 300):
        run(after=timedelta(days=day))

    assert (film.matched, film.items["300"]["guid"]) == ([OURS], THEIRS)


@pytest.mark.parametrize("found", [[OURS], []], ids=["a match", "none yet"])
def test_a_match_a_person_changes_a_second_before_the_first_look_stays(conn, film, run, found):
    film.found = {"tmdb-31": found}
    # The new match is there, with the ids of the old one still.
    film.items["300"].update(guid=THIRD, ids_at=film.time + 1801)
    run()
    _synced(conn, "300", THIRD, FILM)
    film.found = {"tmdb-31": [OURS]}

    for day in (0, 1, 100):
        run(after=timedelta(days=day))

    assert film.matched == []


def test_an_item_whose_ids_plex_does_not_say_yet_waits(conn, film, run):
    film.items["300"].update(ids=[], ids_at=film.time + 5000)
    run()
    assert film.matched == []

    film.time += 5000
    run(after=timedelta(days=1))

    assert film.matched == [OURS]


def test_what_the_wrong_match_was_is_not_kept_as_an_id_it_once_had(conn, film, run):
    run()

    row = conn.execute("SELECT tmdb_id, last_tmdb_id, last_tvdb_id FROM media_items").fetchone()
    assert tuple(row) == (31, 31, None)


def _over_a_year(run):
    for day in range(0, 400, 5):
        run(after=timedelta(days=day))


@pytest.mark.parametrize("cut", [False, True], ids=["answered", "Plex slow to put it back"])
def test_a_match_that_contradicts_our_ids_is_written_and_put_back_once(
    conn, show, run, monkeypatch, caplog, cut
):
    monkeypatch.setitem(CATALOGUE, SHOW, ("Harbour Lights", "2001", ["tmdb://7001", "tvdb://9009"]))
    known = show._match

    def match(key, guid):
        known(key, guid)
        if cut and guid == OTHER_SHOW:
            raise requests.ReadTimeout("slow")

    show._match = match

    _over_a_year(run)

    assert (show.matched, _said(conn)) == ([SHOW, OTHER_SHOW], [])
    assert caplog.text.count("not tried again") == 1


@pytest.mark.parametrize("ids", ["never come", "hold no TMDB id"])
def test_a_match_whose_ids_do_not_come_is_put_back_twice_at_most(conn, show, run, monkeypatch, ids):
    if ids == "never come":
        show.ids_take = 1e12
    else:
        monkeypatch.setitem(CATALOGUE, SHOW, ("Harbour Lights", "2001", ["tvdb://9001"]))

    _over_a_year(run)

    assert (show.matched, _said(conn)) == ([SHOW, OTHER_SHOW] * 2, [])


def _since_1970() -> timedelta:
    return datetime(1970, 1, 1, tzinfo=UTC) - NOON


@pytest.mark.parametrize(
    "syncs",
    [[_since_1970(), timedelta(0)], [timedelta(days=500), timedelta(0)], [timedelta(days=430)]],
    ids=["a clock far behind for one sync", "a clock far ahead for one", "no sync for 14 months"],
)
def test_the_note_of_an_item_a_sync_finds_is_never_dropped(conn, film, run, syncs):
    _synced(conn, "300", OURS, FILM)
    run()
    film.person("300", THEIRS)
    _synced(conn, "300", THEIRS, FILM)

    for after in syncs:
        run(after=after)

    assert film.matched == []


def test_a_new_note_is_dropped_a_year_after_it_was_made(conn, film, run):
    film.found = {}
    run()
    conn.execute("DELETE FROM media_items")
    conn.commit()

    run(after=timedelta(days=430))

    assert plex_match.notes(conn) == {}


def _at_the_second_look(film, happens) -> None:
    """*happens* in Plex while mediaman waits to look at the item again."""
    known = film.answer
    looks = []

    def answer(method, path, asked):
        if method == "GET" and path == "/library/metadata/300":
            looks.append(path)
            if len(looks) == 2:
                happens()
        return known(method, path, asked)

    film.answer = answer


@pytest.mark.parametrize("guid", [OURS, THEIRS], ids=["the new match", "the old one"])
def test_an_item_plex_matches_during_the_wait_is_never_merged(conn, film, run, guid):
    _at_the_second_look(film, lambda: film.add("400", guid, "/films/Salt Road 2/other.mkv"))

    run()

    assert (film.matched, set(film.items)) == ([], {"300", "400"})


def test_a_persons_change_whose_ids_have_not_come_is_not_forgotten(conn, film, run):
    _at_the_second_look(
        film, lambda: film.items["300"].update(guid=THIRD, ids=[], ids_at=film.time + 5)
    )
    run()
    _synced(conn, "300", THIRD, FILM)

    run(after=timedelta(days=100))

    assert film.matched == []


def test_an_old_match_a_person_puts_back_after_a_lost_answer_stays(conn, film, run):
    known = film._match

    def match(key, guid):
        known(key, guid)
        raise requests.ReadTimeout("slow")

    film._match = match
    run()
    film.person("300", THEIRS)

    for day in (0, 1, 30):
        run(after=timedelta(days=day))

    assert (film.matched, film.items["300"]["guid"]) == ([OURS], THEIRS)
