"""An answer as the page gets it: its rows and best few by the place of each card, whether the
asker is too new for it to follow them, other ways to ask, and each card's kind. An answer kept
in an older shape is not served again, and one that is anyway draws as before."""

# ruff: noqa: F811

from __future__ import annotations

import pytest

from mediaman.web.routes.search import assist
from tests.helpers.factories import insert_media_item
from tests.unit.web.test_search_assist import (  # noqa: F401  (fixtures)
    _ask,
    _id,
    _own,
    _rate,
    _world,
    amy,
    model,
    people,
    tmdb,
)


def _title(name, row=1, hero=0, kind="movie"):
    return {
        "kind": "title",
        "title": name,
        "year": None,
        "media_type": kind,
        "reason": "It fits well",
        "row": row,
        "hero": hero,
    }


def _row(number, title, fresh=False):
    return {"kind": "row", "row": number, "title": title, "like": [], "fresh": fresh}


def _shaped(model):
    model.items = [
        _row(1, "Quiet heists"),
        _row(2, "Something new: caper comedies", fresh=True),
        _title("Orchard", row=1, hero=1),
        _title("Alibi", row=1, hero=2),
        _title("Harbour", row=2),
        {"kind": "chip", "text": "Funnier"},
        {"kind": "reword", "text": "a robbery gone bad"},
    ]


def test_rows_and_hero_name_cards_by_their_place_in_owned_then_others(amy, model, conn):
    _own(conn, 2)
    _shaped(model)
    found = _ask(amy)

    listed = [t["title"] for t in [*found["owned"], *found["others"]]]
    assert listed == ["Alibi", "Orchard", "Harbour"]
    assert [(r["title"], r["fresh"], r["refs"]) for r in found["rows"]] == [
        ("Quiet heists", False, [1, 0]),
        ("Something new: caper comedies", True, [2]),
    ]
    assert found["hero"] == [1, 0]
    assert (found["thin"], found["rewordings"]) == (False, ["a robbery gone bad"])


def test_a_title_they_rated_down_is_never_one_of_the_best(amy, model, conn):
    _rate(conn, 6, -1)
    _shaped(model)
    found = _ask(amy)

    assert [t["title"] for t in found["others"]][-1] == "Orchard"
    assert found["hero"] == [0]


def test_only_in_your_library_leaves_out_the_rows_of_none_it_holds(amy, model, conn):
    _own(conn, 2)
    _shaped(model)
    _ask(amy)
    found = _ask(amy, refine="Only in your library")

    assert [(r["title"], r["refs"]) for r in found["rows"]] == [("Quiet heists", [0])]
    assert found["hero"] == [0]


def test_a_narrowed_answer_offers_the_rewordings_of_the_question_as_first_asked(amy, model):
    _shaped(model)
    _ask(amy)
    model.items = [_title("Kestrel"), {"kind": "reword", "text": "funny heists"}]
    assert _ask(amy, refine="Funnier")["rewordings"] == ["a robbery gone bad"]


def test_an_answer_kept_in_an_older_shape_is_asked_afresh(amy, model, monkeypatch):
    _shaped(model)
    _ask(amy)
    _ask(amy)
    assert len(model.prompts) == 1

    monkeypatch.setattr(assist, "_ANSWER_SHAPE", "rows-0")
    _ask(amy)
    assert len(model.prompts) == 2


def test_an_answer_without_rows_is_still_served_as_its_cards(amy, model, conn):
    _shaped(model)
    _ask(amy)
    for field in ("rows", "hero", "thin", "rewordings"):
        conn.execute(f"UPDATE user_ai_answers SET answer = json_remove(answer, '$.{field}')")
    conn.execute("UPDATE user_ai_answers SET answer = json_remove(answer, '$.titles[0].anime')")
    conn.commit()

    found = _ask(amy)

    assert len(model.prompts) == 1
    assert [t["title"] for t in found["others"]] == ["Orchard", "Alibi", "Harbour"]
    assert (found["rows"], found["hero"], found["thin"], found["rewordings"]) == (
        [],
        [],
        False,
        [],
    )


def _library_show(conn, key, tmdb_id, name, media_type):
    insert_media_item(
        conn,
        id=f"{key}01",
        title="Season 1",
        show_title=name,
        media_type=media_type,
        season_number=1,
        show_rating_key=key,
        plex_library_id=1,
    )
    conn.execute("UPDATE media_items SET tmdb_id = ? WHERE id = ?", (tmdb_id, f"{key}01"))
    conn.commit()


@pytest.fixture
def shows(tmdb, monkeypatch, conn):
    """TMDB's shows: two the library holds, one as anime; and two it does not, one an
    animated Japanese show."""
    tmdb.shows = {
        40: ("Iron Petal", 24),
        41: ("Dockside", 45),
        42: ("Cloud Baker", 24),
        43: ("Signal Fires", 45),
    }
    tv_fields = {
        42: {"genre_ids": [16], "origin_country": ["JP"]},
        43: {"genre_ids": [16], "origin_country": ["US"]},
    }
    films = tmdb.search_results_or_raise

    def search(title, *, year=None, media_type="movie"):
        if media_type == "movie":
            return films(title, year=year, media_type=media_type)
        return [
            {"id": tmdb_id, "name": name, **tv_fields.get(tmdb_id, {})}
            for tmdb_id, (name, _) in tmdb.shows.items()
            if name == title
        ]

    monkeypatch.setattr(tmdb, "search_results_or_raise", search)
    _library_show(conn, "700", 40, "Iron Petal", "anime_season")
    _library_show(conn, "701", 41, "Dockside", "tv_season")


def test_each_card_says_whether_it_is_a_movie_tv_or_anime(amy, model, conn, shows):
    _own(conn, 2)
    model.items = [
        _title("Alibi"),
        _title("Orchard"),
        *[_title(n, kind="tv") for n in ("Iron Petal", "Dockside", "Cloud Baker", "Signal Fires")],
    ]
    found = _ask(amy)

    kinds = {t["title"]: t["media_kind"] for t in [*found["owned"], *found["others"]]}
    assert kinds == {
        "Alibi": "movie",
        "Orchard": "movie",
        "Iron Petal": "anime",
        "Dockside": "tv",
        "Cloud Baker": "anime",
        "Signal Fires": "tv",
    }
    # The card's own kind, which its actions go by, is as it was.
    assert {t["kind"] for t in found["others"] if t["title"] == "Cloud Baker"} == {"show"}


def _choose(conn, key, choice, at=""):
    if choice:
        conn.execute(
            "INSERT INTO user_style_choices (user_id, key, name, anchors, choice, chosen_at)"
            " VALUES (?, ?, 'A style', '[]', ?, ?) ON CONFLICT (user_id, key)"
            " DO UPDATE SET choice = excluded.choice, chosen_at = excluded.chosen_at",
            (_id(conn), key, choice, at),
        )
    else:
        conn.execute("DELETE FROM user_style_choices WHERE key = ?", (key,))
    conn.commit()


def test_a_question_about_them_is_asked_afresh_as_their_styles_chosen_change(amy, model, conn):
    _shaped(model)
    q = "heist films I would like"
    asked = []
    for key, choice, at in [
        ("", 0, ""),
        ("slow-burn", 1, "2026-06-01T10:00"),
        ("capers", -1, "2026-06-01T11:00"),
        ("slow-burn", 0, ""),
        ("capers", 0, ""),
    ]:
        if key:
            _choose(conn, key, choice, at)
        _ask(amy, q=q)
        asked.append(len(model.prompts))

    # "capers" alone was never chosen before, though its time is the latest of both; with
    # none left, the choices are those of the first answer.
    assert asked == [1, 2, 3, 4, 4]
