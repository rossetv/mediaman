"""GET /api/watch/library/library/row, All titles: its filters, orders, bar, and whose they are."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.engine import current
from mediaman.domain.engine.api import TitleKey
from mediaman.domain.library import catalog
from mediaman.domain.library.catalog import DownloadView, EngineView
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.repository import library_query
from mediaman.web.repository.watch_progress import MarkTarget, mark_watched
from mediaman.web.routes.watch import all_titles, library_row_api, pages
from tests.helpers.factories import (
    insert_admin_user,
    insert_media_item,
    insert_scheduled_action,
    insert_settings,
)
from tests.helpers.fake_engine import FakeEngine
from tests.unit.web.watch.list.conftest import ROW, tick_library
from tests.unit.web.watch.test_watch_catalog_api import Downloads

NOW = datetime.now(UTC)
_ADMIN_SORTS = ("size", "small", "seen", "stalest", "next")


def _movie(conn, key, title, *, days=1, size=1_000, watched=None, library=1):
    insert_media_item(
        conn,
        id=key,
        plex_rating_key=key,
        title=title,
        file_path=f"/media/{key}/Test Movie (2024)",
        added_at=NOW - timedelta(days=days),
        file_size_bytes=size,
        plex_library_id=library,
    )
    if watched is not None:
        conn.execute(
            "UPDATE media_items SET last_watched_at = ? WHERE id = ?",
            ((NOW - timedelta(days=watched)).isoformat(), key),
        )


def _season(conn, key, show, title, kind="tv_season", number=1):
    insert_media_item(
        conn,
        id=key,
        plex_rating_key=key,
        title=title,
        show_title=title,
        file_path=f"/media/{key}",
        media_type=kind,
        season_number=number,
        show_rating_key=show,
        plex_library_id=1,
        added_at=NOW - timedelta(days=200),
    )


@pytest.fixture
def titled(conn):
    _movie(conn, "101", "The Amber Garden", days=1, size=5_000_000_000, watched=3)
    _movie(conn, "102", "Brightwater", days=90, size=9_000_000_000)
    _movie(conn, "103", "Copperline", days=2, size=1_000_000_000, watched=40)
    _season(conn, "501", "500", "Dunmarrow")
    _season(conn, "601", "600", "Embers", "anime_season")
    _movie(conn, "900", "Forgotten Reel", days=3, size=2_000_000_000, library=9)
    until = (NOW + timedelta(days=9)).isoformat()
    insert_scheduled_action(
        conn, media_item_id="103", action="scheduled_deletion", execute_at=until
    )
    insert_scheduled_action(
        conn, media_item_id="102", action="protected_forever", execute_at=None, token="t2"
    )
    conn.commit()


@pytest.fixture
def viewer(app_factory, conn):
    tick_library(conn)
    insert_admin_user(conn, username="ivo", role="viewer")
    client = TestClient(app_factory(library_row_api.router, pages.router, conn=conn))
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "ivo"))
    return client


def _names(items):
    return [c["title"] for c in items]


@pytest.mark.parametrize(
    ("type_", "names"),
    [
        ("movies", ["The Amber Garden", "Copperline", "Forgotten Reel", "Brightwater"]),
        ("tv", ["Dunmarrow"]),
        ("anime", ["Embers"]),
        ("kept", ["Brightwater"]),
    ],
)
def test_each_filter_has_its_titles_and_the_bar_counts_them(titled, read, type_, names):
    got = read(f"type={type_}")

    assert _names(got["items"]) == names
    assert (got["total"], got["counts"][type_]) == (len(names), len(names))
    assert got["counts"][""] == 6


def test_not_watched_goes_by_the_person_s_own_marks(titled, read, conn):
    admin = conn.execute("SELECT username FROM admin_users").fetchone()[0]
    mark_watched(conn, admin, [MarkTarget("101", "101", None, 0)], NOW)

    got = read("type=unseen&sort=az")

    # What anyone watched says nothing of it.
    assert "The Amber Garden" not in _names(got["items"])
    assert "Copperline" in _names(got["items"])
    assert got["counts"]["unseen"] == 5


@pytest.mark.parametrize(
    ("sort", "names"),
    [
        ("size", ["Brightwater", "The Amber Garden", "Forgotten Reel", "Copperline"]),
        ("small", ["Copperline", "Forgotten Reel", "The Amber Garden", "Brightwater"]),
        ("seen", ["The Amber Garden", "Copperline", "Brightwater", "Forgotten Reel"]),
        ("stalest", ["Brightwater", "Forgotten Reel", "Copperline", "The Amber Garden"]),
        ("az", ["The Amber Garden", "Brightwater", "Copperline", "Forgotten Reel"]),
    ],
)
def test_every_order_is_whole_and_the_same_over_pages(titled, read, sort, names):
    assert _names(read(f"type=movies&sort={sort}")["items"]) == names
    paged, after = [], ""
    while after is not None:
        got = read(f"type=movies&sort={sort}&limit=1&after={after}")
        paged += _names(got["items"])
        after = got["next"]
    assert paged == names


def test_the_line_under_a_poster_says_what_the_order_goes_by(titled, cards):
    def said(sort):
        return {c["title"]: (c["subtitle"], c["tone"]) for c in cards(f"type=movies&sort={sort}")}

    assert said("size")["Brightwater"] == ("8.4 GB · Kept", None)
    assert said("stalest")["Brightwater"] == ("Never watched", "bad")
    assert said("seen")["The Amber Garden"] == ("Watched 3 days ago", None)
    assert said("added")["The Amber Garden"] == ("Movie · 2024", None)


def test_the_bar_says_the_disk_and_how_much_of_it_is_reclaimable(titled, read, monkeypatch):
    assert read("type=movies")["fact"] == "15.8 GB of titles on disk"
    monkeypatch.setattr(
        all_titles, "_line", lambda _conn: ({"id:103": NOW.isoformat()}, {"id:103": 1024**3})
    )
    assert read("type=movies")["fact"] == "15.8 GB of titles on disk · 1 GB of it reclaimable"
    assert "never evicted" in read("type=kept")["fact"]


def test_a_total_of_a_terabyte_or_more_reads_to_two_places():
    assert all_titles._big(int(1.456 * 1024**4)) == "1.46 TB"
    assert all_titles._big(24 * 1024**3) == "24 GB"


def test_a_total_past_a_thousand_terabytes_is_said_in_petabytes():
    assert all_titles._big(int(4.5 * 1024**5)) == "4.50 PB"


def test_kept_titles_are_listed_in_next_to_go_order_though_none_is_in_the_line(
    titled, read, monkeypatch
):
    monkeypatch.setattr(all_titles, "_line", lambda _conn: ({}, {}))

    assert _names(read("type=kept&sort=next")["items"]) == ["Brightwater"]


def test_stale_and_the_leaving_order_are_gone(titled, client):
    assert client.get(f"{ROW}?type=stale").status_code == 400
    assert client.get(f"{ROW}?sort=leaving").status_code == 422


def test_next_to_go_is_the_eviction_line_with_how_long_each_was_untouched(
    titled, read, monkeypatch
):
    line = {
        "id:103": (NOW - timedelta(days=800)).isoformat(),
        "id:101": (NOW - timedelta(days=20)).isoformat(),
        "show:500": (NOW - timedelta(days=200)).isoformat(),
    }
    monkeypatch.setattr(all_titles, "_line", lambda _conn: (line, {}))

    got = read("sort=next")

    said = [(c["title"], c["subtitle"]) for c in got["items"]]
    assert said == [
        ("Copperline", "Untouched 2 years"),
        ("Dunmarrow", "Never watched"),
        ("The Amber Garden", "Untouched 2 weeks"),
    ]
    assert got["total"] == 3
    assert "Kept titles are not in it" in got["fact"]


@pytest.fixture
def part_stale(conn):
    """A show of three seasons, one of them stale, between two stale films in size."""
    for number, (days, size) in enumerate(((200, 3), (2, 9), (2, 9)), 1):
        insert_media_item(
            conn,
            id=f"70{number}",
            plex_rating_key=f"70{number}",
            title="Harrow",
            show_title="Harrow",
            media_type="tv_season",
            season_number=number,
            show_rating_key="700",
            plex_library_id=1,
            added_at=NOW - timedelta(days=days),
            file_size_bytes=size * 1024**3,
        )
    _movie(conn, "801", "Large", days=90, size=5 * 1024**3)
    _movie(conn, "802", "Small", days=90, size=2 * 1024**3)
    conn.commit()


def test_a_show_is_the_size_of_all_its_seasons(part_stale, read):
    def sizes(query):
        return [(c["title"], c["subtitle"]) for c in read(query)["items"]]

    (harrow,) = [c for c in read("type=tv")["items"] if c["title"] == "Harrow"]
    assert (harrow["admin"]["seasons"], harrow["admin"]["delete"]) == (3, {"show_rk": "700"})
    assert read()["fact"].startswith("28 GB of titles on disk")
    assert sizes("type=tv&sort=size") == [("Harrow", "21 GB")]


def test_shows_with_no_key_are_each_a_title_of_their_own(conn, read):
    _season(conn, "41", "", "Larkrise")
    # Its newest season is not the one with the lowest id.
    insert_media_item(
        conn,
        id="40",
        plex_rating_key="40",
        title="Larkrise",
        show_title="Larkrise",
        media_type="tv_season",
        season_number=2,
        show_rating_key="",
        plex_library_id=1,
        added_at=NOW,
    )
    _season(conn, "51", "", "Marrow")
    conn.execute("UPDATE media_items SET show_rating_key = NULL, show_title = NULL WHERE id = '51'")
    conn.commit()

    cards = read("sort=az")["items"]

    assert [(c["key"], c["admin"]["seasons"]) for c in cards] == [("id:40", 2), ("id:51", 1)]
    assert [c["key"] for c in read("only=id:51")["items"]] == ["id:51"]


def test_the_delete_of_a_show_of_one_season_names_it_while_more_of_it_is_fetched(
    conn, read, monkeypatch
):
    today = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
    engine = FakeEngine(now=today)
    to_come = today.date() + timedelta(days=9)
    engine.know_show(601, "Dunmarrow", tvdb_id=9701, seasons={2: [to_come]})
    engine.add_title(TitleKey("tv", 601))
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])
    _season(conn, "501", "500", "Dunmarrow", number=2)
    conn.execute("UPDATE media_items SET tmdb_id = 601")
    conn.commit()

    (card,) = read("sort=az")["items"]

    assert card["admin"]["delete"]["ends"] == [2]


def test_a_title_only_a_scan_knows_is_an_admin_s_with_what_can_be_done_of_it(titled, cards):
    (reel,) = [c for c in cards() if c["title"] == "Forgotten Reel"]

    assert (reel["href"], reel["mark_key"]) == (None, None)
    assert reel["admin"]["delete"]["id"] == "900"


def test_one_title_is_read_alone_with_the_bar_though_the_filter_does_not_hold_it(titled, read):
    got = read("type=kept&only=id:101")
    assert (_names(got["items"]), got["total"]) == (["The Amber Garden"], 1)
    assert read("only=id:gone")["items"] == []


def test_a_viewer_gets_what_watch_holds_and_nothing_of_an_admin_s(titled, viewer):
    got = viewer.get(ROW).json()

    assert "Forgotten Reel" not in _names(got["items"])
    assert (got["fact"], got["total"]) == (None, 5)
    assert set(got["counts"]) == {"", "movies", "tv", "anime", "unseen", "evicted"}
    for card in got["items"]:
        assert not {"admin", "tone"} & set(card)
        assert "GB" not in card["subtitle"]


@pytest.mark.parametrize(
    "query",
    [*(f"sort={s}" for s in _ADMIN_SORTS), "type=kept", "type=kept&only=id:102"],
)
def test_a_viewer_is_refused_an_admin_s_filters_and_orders(titled, viewer, query):
    assert viewer.get(f"{ROW}?{query}").status_code == 403


def test_a_viewer_s_link_to_an_admin_s_filter_and_order_shows_the_usual_one(
    titled, viewer, monkeypatch, app_factory, conn, templates_stub
):
    monkeypatch.setattr(pages, "plex_is_configured", lambda _conn: True)
    app = app_factory(pages.router, conn=conn, state_extras={"templates": templates_stub})
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "ivo"))

    ctx = client.get("/?all=library&type=kept&sort=next").json()

    assert (ctx["grid"]["type"], ctx["grid"]["sort"], ctx["grid"]["fact"]) == ("", "added", None)
    assert [t[0] for t in ctx["library_types"]] == [
        "",
        "movies",
        "tv",
        "anime",
        "unseen",
        "evicted",
    ]
    assert all("admin" not in card for card in ctx["grid"]["items"])


@pytest.mark.parametrize("kind", ["movies", "tv", "anime", "recent"])
@pytest.mark.parametrize("sort", _ADMIN_SORTS)
def test_a_row_has_none_of_an_admin_s_orders(client, kind, sort):
    resp = client.get(f"/api/watch/library/{kind}/row?sort={sort}")
    assert resp.status_code == 400


@pytest.mark.parametrize("query", ["type=films", "after=nonsense"])
def test_a_filter_or_place_that_is_none_is_refused(client, query):
    assert client.get(f"{ROW}?{query}").status_code == 400


def test_signed_out_it_is_refused(app_factory, conn):
    assert TestClient(app_factory(library_row_api.router, conn=conn)).get(ROW).status_code == 401


def test_an_empty_library_says_what_comes_next(read, conn):
    assert read()["empty"]["title"] == "Connect Plex to get started"
    insert_settings(conn, plex_url="http://plex.invalid:32400", plex_token="tok")
    assert read()["empty"]["href"] == "/settings/libraries"
    assert read("type=kept")["empty"] == {
        "title": "Nothing is kept",
        "link": "Show all titles",
        "href": "/all/library",
        "filter": "",
    }


def test_a_card_is_given_the_keep_it_shows_though_another_is_made_as_it_is_read(
    cards, conn, db_path, monkeypatch
):
    until = (NOW + timedelta(days=20)).isoformat()
    _movie(conn, "42", "Dune")
    insert_scheduled_action(conn, media_item_id="42", action="snoozed", execute_at=until)
    conn.commit()
    shape = library_query.shape_display_rows

    def then_kept_forever(*args):
        found = shape(*args)
        with sqlite3.connect(db_path) as other:
            other.execute("UPDATE scheduled_actions SET action = 'protected_forever'")
        return found

    monkeypatch.setattr(all_titles, "shape_display_rows", then_kept_forever)

    (card,) = cards()

    assert card["admin"]["kept"] is True
    assert card["admin"]["keep"]["action"] == "snoozed"


def test_the_all_titles_page_reads_what_a_person_has_seen_once(
    titled, viewer, monkeypatch, app_factory, conn, templates_stub
):
    monkeypatch.setattr(pages, "plex_is_configured", lambda _conn: True)
    app = app_factory(pages.router, conn=conn, state_extras={"templates": templates_stub})
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "ivo"))
    reads = {"shows": 0, "films": 0}
    real_shows, real_films = pages.lib.show_seen, pages.seen_titles.seen_films

    def shows(*args):
        reads["shows"] += 1
        return real_shows(*args)

    def films(*args):
        reads["films"] += 1
        return real_films(*args)

    monkeypatch.setattr(pages.lib, "show_seen", shows)
    monkeypatch.setattr(pages.seen_titles, "seen_films", films)

    assert client.get("/?all=library").status_code == 200
    assert reads == {"shows": 1, "films": 1}


def _evict(conn, key, title, *, action="evicted", tmdb_id=None, tvdb_id=None, season=None):
    audit_id = log_audit(conn, key, action, "keep_free:/media/movies", space_bytes=20 << 30)
    record_deleted_media(
        conn,
        audit_id,
        media_type="movie" if season is None else "tv_season",
        tmdb_id=tmdb_id,
        tvdb_id=tvdb_id,
        season_number=season,
        title=title,
    )
    conn.commit()


def test_the_card_of_an_evicted_season_counts_the_seasons_its_shows_page_lists(
    titled, viewer, conn, monkeypatch
):
    insert_media_item(
        conn, id="81", plex_rating_key="81", title="Season 2", show_title="Northern Line",
        media_type="tv_season", season_number=2, show_rating_key="80",
    )  # fmt: skip
    conn.execute("UPDATE media_items SET tvdb_id = 90, tmdb_id = 9 WHERE id = '81'")
    conn.execute(
        "INSERT INTO engine_series (id, tmdb_id, tvdb_id, title, added_at)"
        " VALUES (7, 9, 90, 'Northern Line', '2026-01-01')"
    )
    conn.execute("INSERT INTO engine_seasons (series_id, season_number) VALUES (7, 1), (7, 2)")
    _evict(conn, "72", "Northern Line", tmdb_id=9, tvdb_id=90, season=1)
    [card] = viewer.get(f"{ROW}?type=evicted").json()["items"]
    assert card["subtitle"] == "TV · 2 seasons"

    seasons = [{"number": n} for n in (1, 2, 3)]
    monkeypatch.setattr(catalog, "held_details", lambda *_a: {"tmdb_seasons": seasons})
    [card] = viewer.get(f"{ROW}?type=evicted").json()["items"]
    assert card["subtitle"] == "TV · 3 seasons"


def test_anyone_finds_what_was_evicted_as_ordinary_cards_that_open_its_title(titled, viewer, conn):
    _evict(conn, "70", "Windward", tmdb_id=44)
    _evict(conn, "71", "Hand Picked", action="deleted", tmdb_id=45)
    _evict(conn, "72", "Northern Line", tmdb_id=9, tvdb_id=90, season=1)
    _evict(conn, "73", "Northern Line", tmdb_id=9, tvdb_id=90, season=2)

    got = viewer.get(f"{ROW}?type=evicted").json()

    said = [(c["title"], c["subtitle"]) for c in got["items"]]
    assert said == [("Northern Line", "TV · 2 seasons"), ("Windward", "Movie")]
    assert (got["total"], got["counts"]["evicted"]) == (2, 2)
    assert "Anyone can download one again" in got["fact"]
    # Some of what is listed may have left with a disk, not been evicted.
    assert "Evicted" not in got["fact"]
    show, film = got["items"]
    # Nothing marks a card evicted: it is drawn as any title not on disk is.
    assert "evicted" not in film and "evicted" not in show
    assert (film["download_state"], film["in_library"]) == (None, False)
    assert film["href"] == "/movie/windward-tmdb44"
    assert show["href"] == "/show/northern-line-tmdb9"


def test_an_evicted_film_s_card_says_its_year_as_any_film_s_does(titled, viewer, conn):
    _movie(conn, "70", "Windward", days=30)
    conn.execute("UPDATE media_items SET year = 1989 WHERE id = '70'")
    _evict(conn, "70", "Windward", tmdb_id=44)

    (film,) = viewer.get(f"{ROW}?type=evicted").json()["items"]

    assert film["subtitle"] == "Movie · 1989"


def test_an_evicted_film_s_card_keeps_its_year_once_a_scan_has_pruned_its_library_row(
    titled, viewer, conn, monkeypatch
):
    _evict(conn, "70", "Windward", tmdb_id=44)
    told = {44: {"year": 2019}}
    monkeypatch.setattr(all_titles, "held_details", lambda _kind, tmdb_id: told.get(tmdb_id))

    (film,) = viewer.get(f"{ROW}?type=evicted").json()["items"]

    assert film["subtitle"] == "Movie · 2019"


def test_no_card_names_the_disk_an_eviction_kept_free(titled, read, conn):
    _evict(conn, "70", "Windward", tmdb_id=44)

    (film,) = read("type=evicted")["items"]

    assert "/media/movies" not in json.dumps(film)


class _FilmState:
    """A view that knows one thing of a film: its download state and percent."""

    off = False

    def __init__(self, state, pct=None):
        self.answer = (state, pct)

    def prime(self, _keys):
        pass

    def state(self, _kind, _tmdb_id):
        return self.answer

    def show_seasons(self, *_args):
        return None

    def says(self, *_args, **_kwargs):
        return None


@pytest.mark.parametrize(
    ("state", "pct", "badge"),
    [(None, None, (None, None)), ("queued", 0, ("queued", None)),
     ("downloading", 40, ("downloading", 40)), ("in_library", None, ("downloading", None))],
)  # fmt: skip
def test_an_evicted_card_says_how_its_download_stands_as_any_title_s_does(
    titled, viewer, conn, monkeypatch, state, pct, badge
):
    _evict(conn, "70", "Windward", tmdb_id=44)
    monkeypatch.setattr(
        library_row_api.catalog, "download_view", lambda *_a, **_k: _FilmState(state, pct)
    )

    (card,) = viewer.get(f"{ROW}?type=evicted").json()["items"]

    assert (card["download_state"], card["download_pct"]) == badge


def test_an_evicted_film_asked_back_with_downloads_off_is_not_said_to_be_up_next(
    titled, viewer, conn, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    _evict(conn, "70", "Windward", tmdb_id=44)
    log_audit(conn, "tmdb:44", "re_downloaded", "Re-downloaded 'Windward'")
    conn.commit()

    (card,) = viewer.get(f"{ROW}?type=evicted").json()["items"]

    assert (card["download_state"], card["download_says"]) == (None, None)


def test_a_film_evicted_before_the_next_scan_is_no_longer_on_disk(titled, read, viewer, conn):
    before = read("type=movies")
    _evict(conn, "101", "The Amber Garden", tmdb_id=101)

    after = read("type=movies")

    assert "The Amber Garden" not in _names(after["items"])
    assert (after["counts"]["movies"], after["counts"][""]) == (
        before["counts"]["movies"] - 1,
        before["counts"][""] - 1,
    )
    assert after["fact"].startswith("11.2 GB of titles on disk")
    assert library_query.count_titles(conn)["movies"] == 3
    movies = viewer.get("/api/watch/library/movies/row").json()["items"]
    assert "The Amber Garden" not in _names(movies)
    assert _names(viewer.get(f"{ROW}?type=evicted").json()["items"]) == ["The Amber Garden"]


def test_a_film_back_under_its_old_key_after_its_eviction_is_on_disk_again(titled, read, conn):
    _evict(conn, "101", "The Amber Garden", tmdb_id=101)
    conn.execute("UPDATE media_items SET added_at = '2999-01-01T00:00:00+00:00' WHERE id = '101'")
    conn.commit()

    assert "The Amber Garden" in _names(read("type=movies")["items"])


def _tracking_view(*, downloading: bool) -> DownloadView:
    """The engine tracking Northern Line (TMDB 9, TVDB 90): Season 2 on disk, Season 1 not, and
    with *downloading* coming in, 40% done."""
    engine = Downloads()
    engine.show(9, tvdb_id=90, seasons={1: "downloading" if downloading else "asked", 2: "held"},
                pct=40)  # fmt: skip
    return EngineView(engine=engine)


def test_a_season_evicted_under_its_tvdb_id_alone_opens_its_show_through_the_engine(
    titled, viewer, conn, monkeypatch
):
    _evict(conn, "72", "Northern Line", tvdb_id=90, season=1)
    view = _tracking_view(downloading=False)
    monkeypatch.setattr(library_row_api.catalog, "download_view", lambda *_a, **_k: view)

    (card,) = viewer.get(f"{ROW}?type=evicted").json()["items"]

    assert (card["ref"], card["tmdb_ref"]) == ("tmdb-tv-9", "tmdb-tv-9")
    assert card["href"] == "/show/northern-line-tmdb9"


def test_a_season_on_its_way_back_says_how_far_its_download_is(titled, viewer, conn, monkeypatch):
    _evict(conn, "72", "Northern Line", tvdb_id=90, season=1)
    view = _tracking_view(downloading=True)
    monkeypatch.setattr(library_row_api.catalog, "download_view", lambda *_a, **_k: view)

    (card,) = viewer.get(f"{ROW}?type=evicted").json()["items"]

    assert (card["download_state"], card["download_pct"]) == ("downloading", 40)


def test_a_season_coming_back_under_another_number_shows_the_engine_s_download(
    titled, viewer, conn, monkeypatch
):
    # Plex filed the show under 8; the engine holds it, by the same TVDB id, under 9.
    _evict(conn, "72", "Northern Line", tmdb_id=8, tvdb_id=90, season=1)
    view = _tracking_view(downloading=True)
    monkeypatch.setattr(library_row_api.catalog, "download_view", lambda *_a, **_k: view)

    (card,) = viewer.get(f"{ROW}?type=evicted").json()["items"]

    assert (card["ref"], card["download_state"], card["download_pct"]) == (
        "tmdb-tv-9",
        "downloading",
        40,
    )


def test_a_season_of_a_show_the_library_still_holds_opens_the_show_it_holds(
    titled, viewer, conn, monkeypatch
):
    _season(conn, "502", "500", "Dunmarrow", number=2)
    conn.execute("UPDATE media_items SET tvdb_id = 90, tmdb_id = 9 WHERE show_rating_key = '500'")
    _evict(conn, "72", "Dunmarrow", tvdb_id=90, season=3)
    empty = DownloadView()
    monkeypatch.setattr(library_row_api.catalog, "download_view", lambda *_a, **_k: empty)

    (card,) = viewer.get(f"{ROW}?type=evicted").json()["items"]

    assert card["ref"] == "show-500"


def _set_aside_watch(conn, who, days, *, tmdb_id, position_s=2460):
    conn.commit()
    insert_admin_user(conn, username=who, role="viewer")
    conn.execute(
        "INSERT INTO pruned_progress (username, rating_key, media_item_id, position_s, duration_s,"
        " watched, updated_at, file_path, pruned_at, tmdb_id) VALUES"
        " (?, 'old', 'old-1', ?, 6720, 0, ?, '/f', '2026-12-11T03:00:00+00:00', ?)",
        (who, position_s, (NOW - timedelta(days=days)).isoformat(), tmdb_id),
    )
    conn.commit()


def test_a_returned_film_counts_the_watch_set_aside_while_it_was_away(titled, cards, conn):
    conn.execute("UPDATE media_items SET tmdb_id = 77 WHERE id = '102'")
    _set_aside_watch(conn, "bob", 21, tmdb_id=77)

    said = {c["title"]: c["subtitle"] for c in cards("type=movies&sort=stalest")}
    facts = {c["title"]: c["admin"]["facts"] for c in cards("type=movies")}

    assert said["Brightwater"] == "Watched 21 days ago"
    assert facts["Brightwater"].endswith("Watched 21 days ago by anyone · Kept forever")
    assert "Never watched" not in facts["Brightwater"]


def test_a_real_watch_after_the_set_aside_one_is_the_last_of_a_returned_film(titled, cards, conn):
    conn.execute("UPDATE media_items SET tmdb_id = 77 WHERE id = '101'")
    _set_aside_watch(conn, "bob", 21, tmdb_id=77)

    said = {c["title"]: c["subtitle"] for c in cards("type=movies&sort=seen")}

    assert said["The Amber Garden"] == "Watched 3 days ago"


def test_a_place_set_aside_for_another_film_does_not_touch_a_film_never_watched(
    titled, cards, conn
):
    conn.execute("UPDATE media_items SET tmdb_id = 77 WHERE id = '102'")
    _set_aside_watch(conn, "bob", 21, tmdb_id=78)

    said = {c["title"]: c["subtitle"] for c in cards("type=movies&sort=stalest")}

    assert said["Brightwater"] == "Never watched"
