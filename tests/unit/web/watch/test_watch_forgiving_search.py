"""Watch search forgives what people type: accents, a plural, a small typo, punctuation."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.repository.library_query import fetch_library
from mediaman.web.routes.watch import browse_api
from tests.helpers.factories import insert_admin_user, insert_media_item, insert_settings


@pytest.fixture
def client(app_factory, conn):
    insert_settings(conn, plex_url="http://plex.invalid:32400", plex_token="tok")
    insert_settings(conn, plex_libraries='["1"]')
    insert_admin_user(conn, username="aoife", role="viewer")
    test_client = TestClient(app_factory(browse_api.router, conn=conn))
    test_client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "aoife"))
    return test_client


def _show(conn, key: str, title: str) -> None:
    insert_media_item(
        conn,
        id=key,
        plex_rating_key=key,
        title=title,
        show_title=title,
        media_type="tv_season",
        season_number=1,
        show_rating_key=f"s{key}",
        plex_library_id=1,
    )


def _titles(client, q: str) -> list[str]:
    resp = client.get("/api/watch/search", params={"q": q})
    assert resp.status_code == 200
    return [i["title"] for i in resp.json()["items"]]


@pytest.mark.parametrize(
    ("typed", "title"),
    [
        ("90 days fiance", "90 Day Fiancé"),
        ("breking bad", "Breaking Bad"),
        ("the offices", "The Office"),
        ("greys anatomy", "Grey's Anatomy"),
        ("mission impossibel", "Mission: Impossible"),
        ("slat and ember", "Salt and Ember"),
    ],
)
def test_a_title_is_found_through_a_plural_a_typo_or_an_accent(client, conn, typed, title):
    _show(conn, "1", title)
    _show(conn, "2", "Something Else")

    assert _titles(client, typed) == [title]


# A year typed last is looked for with and without it, and neither may bring the swapped word.
@pytest.mark.parametrize("typed", ["form", "form 2022"])
def test_two_letters_are_not_swapped_while_a_title_holds_the_words_as_typed(client, conn, typed):
    _show(conn, "1", "A Form of Hope")
    _show(conn, "2", "From Here On")
    conn.execute("UPDATE media_items SET year = 2022 WHERE id = '2'")
    conn.commit()

    assert _titles(client, typed) == ["A Form of Hope"]


def test_two_letters_swapped_are_forgiven_where_no_title_holds_the_words(client, conn):
    _show(conn, "1", "Letters From Home")

    assert _titles(client, "form") == ["Letters From Home"]


def test_the_spin_offs_are_found_too(client, conn):
    _show(conn, "1", "90 Day Fiancé")
    _show(conn, "2", "90 Day Fiancé: Before the 90 Days")
    _show(conn, "3", "Love Island")

    assert _titles(client, "90 days fiance") == [
        "90 Day Fiancé",
        "90 Day Fiancé: Before the 90 Days",
    ]


def test_a_title_holding_what_was_typed_ranks_before_a_forgiven_one(client, conn):
    _show(conn, "1", "Bad Hair Days")
    _show(conn, "2", "Bad Hair Day")

    assert _titles(client, "bad hair days") == ["Bad Hair Days", "Bad Hair Day"]


# Another letter, a swap of letters apart, and a swap in a word of three.
@pytest.mark.parametrize("typed", ["dune", "cars", "tlas", "cta"])
def test_a_short_word_is_not_stretched_to_another(client, conn, typed):
    _show(conn, "1", "June")
    _show(conn, "2", "Bars")
    _show(conn, "3", "Salt")
    _show(conn, "4", "Cat")

    assert _titles(client, typed) == []


def test_a_near_miss_is_found_only_where_few_titles_hold_the_words(client, conn):
    _show(conn, "1", "War Horse")
    _show(conn, "2", "House")
    assert _titles(client, "house") == ["House", "War Horse"]

    _show(conn, "3", "Bleak House")
    _show(conn, "4", "House of Cards")
    assert "War Horse" not in _titles(client, "house")


def test_the_library_page_lists_only_titles_that_hold_the_words(conn):
    _show(conn, "1", "War Horse")
    _show(conn, "2", "House")

    rows, total = fetch_library(conn, q="house")
    assert ([r["title"] for r in rows], total) == (["House"], 1)


def test_an_admins_search_ranks_a_forgiven_title_after_the_rest(app_factory, conn):
    insert_settings(conn, plex_libraries='["1"]')
    insert_admin_user(conn, username="root", role="admin")
    admin = TestClient(app_factory(browse_api.router, conn=conn))
    admin.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "root"))
    _show(conn, "1", "War Horse")
    _show(conn, "2", "House")

    assert _titles(admin, "house") == ["House", "War Horse"]


def test_a_title_with_every_word_in_another_order_is_found_beside_many_phrase_hits(client, conn):
    for key, title in enumerate(
        ["The Harbour", "The Harbour Master", "The Harbour Lights", "The Northern Harbour"], 1
    ):
        _show(conn, str(key), title)
    _show(conn, "9", "Harbours Apart")

    found = _titles(client, "the harbour")

    assert found[:3] == ["The Harbour", "The Harbour Lights", "The Harbour Master"]
    assert "The Northern Harbour" in found
    assert "Harbours Apart" not in found


@pytest.mark.parametrize("role", ["admin", "viewer"])
@pytest.mark.parametrize(
    ("typed", "titles"),
    [
        ("harbour run 2049", ["Harbour Run", "Harbour Run 2049", "Harbour Run Returns"]),
        ("harbour run 2019", ["Harbour Run Returns", "Harbour Run", "Harbour Run 2049"]),
        ("harbour run 1999", ["Harbour Run", "Harbour Run 2049", "Harbour Run Returns"]),
    ],
    ids=["a year in a title", "a film's year", "no film's year"],
)
def test_a_search_ending_in_a_year_lists_the_films_of_that_year_first(
    app_factory, conn, role, typed, titles
):
    insert_settings(conn, plex_libraries='["1"]')
    insert_admin_user(conn, username="aoife", role=role)
    person = TestClient(app_factory(browse_api.router, conn=conn))
    person.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "aoife"))
    films = [("Harbour Run", 2015), ("Harbour Run 2049", 2017), ("Harbour Run Returns", 2019)]
    for key, (title, year) in enumerate(films, 1):
        insert_media_item(conn, id=str(key), plex_rating_key=str(key), title=title)
        conn.execute("UPDATE media_items SET year = ? WHERE id = ?", (year, str(key)))
    conn.commit()

    assert _titles(person, typed) == titles


@pytest.mark.parametrize(
    "held",
    [[("1", "Harbour Run", 2049)], [("1", "Harbour Run", 2049), ("2", "Harbour Run 2049", 2017)]],
    ids=["typed year", "year in the title"],
)
def test_the_exact_title_in_the_library_stands_above_one_that_cannot_be_opened(
    app_factory, conn, held
):
    insert_settings(conn, plex_libraries='["1"]')
    insert_admin_user(conn, username="root", role="admin")
    admin = TestClient(app_factory(browse_api.router, conn=conn))
    admin.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "root"))
    for key, title, year in held:
        insert_media_item(conn, id=key, plex_rating_key=key, title=title, plex_library_id=1)
        conn.execute("UPDATE media_items SET year = ? WHERE id = ?", (year, key))
    insert_media_item(
        conn, id="9", plex_rating_key="9", title="Harbour Run 2049 Diaries", plex_library_id=2
    )
    conn.commit()

    found = _titles(admin, "harbour run 2049")

    assert found[-1] == "Harbour Run 2049 Diaries" and len(found) == len(held) + 1
