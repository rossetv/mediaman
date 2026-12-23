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

from mediaman.domain.engine.library import plex_match, store
from mediaman.domain.engine.library.plex_mend import mend
from mediaman.domain.library.metadata import _plex_session
from mediaman.domain.library.metadata import plex as plex_module
from mediaman.domain.library.metadata.plex import PlexClient
from mediaman.domain.library.scanner.repository.media_items import upsert_media_item
from mediaman.web.repository import activity
from mediaman.web.repository.history import Viewer
from mediaman.web.routes import history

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
        self.away_after: int | None = None
        self.asked = 0
        self.writes = 0

    def add(self, key: str, guid: str, *files: str, library: str = "1") -> None:
        self.items[key] = {
            "guid": guid, "ids": CATALOGUE[guid][2], "stale": 0, "files": list(files),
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
        if item["stale"]:
            item["stale"] -= 1
        else:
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
        item.update(guid=guid, stale=2)

    def request(self, _session, method, url, params=None, **_kwargs):
        self.asked += 1
        if self.away_after is not None and self.asked > self.away_after:
            raise requests.ConnectionError("away")
        split = urlsplit(url)
        status, root = self.answer(
            method.upper(), split.path, dict(parse_qsl(split.query, keep_blank_values=True))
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


def _run(conn, *, after=timedelta(0)) -> None:
    mend(
        conn, lambda: PlexClient("http://plex.test:32400", "token"), NOON + after,
        sleep=lambda _seconds: None,
    )  # fmt: skip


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


def test_a_wrong_match_is_put_right_by_id_and_said_once(conn, film):
    assert _told(conn) == [PROMISE]

    _run(conn)
    _run(conn)

    assert film.matched == [OURS]
    # Told by the same key, with what was watched of it as it was.
    item = film.items["300"]
    assert (item["guid"], item["viewCount"], item["viewOffset"]) == (OURS, "1", "90000")
    # The pages say so at once, before another sync.
    assert _told(conn) == []
    assert _said(conn) == ["Plex had this film under another title of the same name. Put right."]


def test_a_show_is_put_right_with_all_its_seasons(conn, plex):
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

    _run(conn)

    assert plex.matched == [SHOW]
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
def test_a_match_is_changed_only_where_an_id_leads_to_one(conn, film, found, taken):
    film.found = found

    _run(conn)

    assert film.matched == taken
    assert _told(conn) == ([] if taken else [FACT])


def test_a_title_that_could_not_be_put_right_is_tried_again_after_a_day_a_week_and_a_month(
    conn, film
):
    film.found = {}
    tried = []
    for day in range(80):
        before = film.asked
        _run(conn, after=timedelta(days=day))
        if film.asked != before:
            tried.append(day)

    assert tried == [0, 1, 8, 38, 68]


def test_a_match_plex_answers_to_but_does_not_take_changes_nothing(conn, film):
    film.takes = False

    _run(conn)

    assert (film.items["300"]["guid"], film.matched) == (THEIRS, [OURS])
    assert (_said(conn), _told(conn)) == ([], [FACT])


def test_a_match_that_turns_out_not_to_be_ours_is_put_back(conn, film):
    film.found = {"tmdb-31": [THIRD]}

    _run(conn)

    assert film.matched == [THIRD, THEIRS]
    assert film.items["300"]["guid"] == THEIRS
    assert (_said(conn), _told(conn)) == ([], [FACT])


def test_a_match_with_no_year_is_put_back_too(conn, film, monkeypatch):
    monkeypatch.setitem(CATALOGUE, THEIRS, ("Salt Road", "", ["tmdb://32"]))
    film.found = {"tmdb-31": [THIRD]}

    _run(conn)

    assert film.items["300"]["guid"] == THEIRS


def test_an_item_with_a_file_that_is_not_ours_is_left_alone(conn, film):
    film.items["300"]["files"].append("/films/Salt Road/another.mkv")

    _run(conn)

    assert film.matched == []


def test_a_file_only_plexs_word_gave_its_title_is_left_alone(conn, film):
    # The engine took it in as Plex had it, so the match may have been put right since.
    conn.execute("UPDATE engine_movie_files SET imported_from_grab_id = NULL")
    assert _told(conn) == [FACT]
    _run(conn)
    assert film.asked == 0

    # One an earlier app had is that app's word.
    conn.execute(
        "INSERT INTO arr_id_map (service, arr_kind, arr_id, engine_id)"
        " SELECT 'radarr', 'moviefile', 5, id FROM engine_movie_files"
    )
    _run(conn)
    assert film.matched == [OURS]


def test_an_item_that_would_be_merged_into_another_is_left_alone(conn, film):
    film.add("400", OURS, "/films/Salt Road 2/other.mkv")

    _run(conn)

    assert (film.matched, set(film.items)) == ([], {"300", "400"})


def test_an_item_merged_all_the_same_is_let_go(conn, film, monkeypatch):
    film.add("400", OURS, "/films/Salt Road 2/other.mkv")
    monkeypatch.setattr(PlexClient, "has_match", lambda *_: False)

    _run(conn)

    assert (set(film.items), _said(conn), plex_match.notes(conn)) == ({"400"}, [], {})


def test_an_item_plex_no_longer_has_is_passed_over(conn, film):
    del film.items["300"]

    _run(conn)

    assert (film.matched, _said(conn)) == ([], [])


@pytest.mark.parametrize("to", [THIRD, THEIRS], ids=["a third", "the one it had"])
def test_a_match_a_person_changes_after_ours_stays_for_good(conn, film, to):
    _run(conn)
    film.person("300", to)
    _synced(conn, "300", to, FILM)

    for day in (1, 100, 400):
        _run(conn, after=timedelta(days=day))

    assert (film.matched, film.items["300"]["guid"]) == ([OURS], to)
    assert _told(conn) == [FACT]


def test_an_item_plex_lists_anew_is_put_right_again(conn, film):
    _run(conn)
    # Its file was replaced, and Plex matched what it found by itself.
    del film.items["300"]
    conn.execute("DELETE FROM media_items")
    film.add("301", THEIRS, FILM)
    _synced(conn, "301", THEIRS, FILM)

    _run(conn)

    assert film.matched == [OURS, OURS]


@pytest.mark.parametrize("since", ["the last sync", "the first look"])
def test_a_match_a_person_changes_before_ours_is_left(conn, film, since):
    if since == "the first look":
        film.found = {}
        _run(conn)
        film.found = {"tmdb-31": [OURS]}
        _synced(conn, "300", THIRD, FILM)
    film.person("300", THIRD)

    _run(conn, after=timedelta(days=2))

    assert film.matched == []


def test_a_title_a_person_typed_in_plex_is_left(conn, film):
    film.items["300"]["typed"] = True

    _run(conn)

    assert film.matched == []


def test_one_put_right_by_someone_else_since_the_sync_is_neither_touched_nor_claimed(conn, film):
    film.person("300", OURS)

    _run(conn)

    assert (film.matched, _said(conn), _told(conn)) == ([], [], [])


@pytest.mark.parametrize("kept", [True, False], ids=["ours", "not ours"])
def test_plex_going_away_in_the_middle_is_seen_to_when_it_is_back(conn, film, kept):
    film.found = {"tmdb-31": [OURS if kept else THIRD]}
    known = film.request

    def cut(session, method, url, **kwargs):
        answer = known(session, method, url, **kwargs)
        if method == "PUT" and film.away_after is None:
            film.away_after = film.asked
        return answer

    film.request = cut
    _run(conn)
    assert _said(conn) == []

    film.away_after = 10_000
    # A sync may have stored the new match meanwhile, so that nothing looks wrong.
    guid = film.items["300"]["guid"]
    _synced(conn, "300", guid, FILM)
    _run(conn, after=timedelta(minutes=30))

    assert film.items["300"]["guid"] == (OURS if kept else THEIRS)
    assert len(_said(conn)) == int(kept)


def test_plex_away_from_the_start_costs_no_try(conn, film):
    film.away_after = 0
    _run(conn)
    film.away_after = None

    _run(conn, after=timedelta(minutes=30))

    assert film.matched == [OURS]


def test_a_library_with_nothing_wrong_connects_to_no_plex(conn, film):
    _synced(conn, "300", OURS, FILM)

    _run(conn)

    assert film.asked == 0


def test_activity_and_the_events_say_what_was_put_right(conn, film):
    _run(conn)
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
