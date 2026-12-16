"""An answer groups its titles in rows by style, names its best few, says when a question about
the asker cannot follow them yet, offers other ways to ask, and knows an anime show from TMDB."""

# ruff: noqa: F811

from __future__ import annotations

import pytest

from mediaman.services.openai.search_assist import Question, Taste, answers
from tests.unit.services.openai.test_search_answers import (  # noqa: F401  (fixtures)
    NAMES,
    _answer,
    _check_with,
    _found,
    _item,
    model,
)

PERSONAL = Question(text="films I would like")
HISTORY = Taste(liked=["Alibi", "Harbour"], played=["Orchard", "Kestrel"])


def _titled(row, hero=0, name=None, at=0):
    return {**_item(name or NAMES[at]), "row": row, "hero": hero}


def _row(number, title, like=(), fresh=False):
    return {"kind": "row", "row": number, "title": title, "like": list(like), "fresh": fresh}


@pytest.fixture
def checked(monkeypatch):
    _check_with(monkeypatch, lambda item, at: _found(item, at + 1))


def test_titles_are_grouped_in_the_models_rows_with_the_new_row_last(model, checked):
    model["items"] = [
        _row(3, "Something new: Nordic crime dramas", fresh=True),
        _row(1, "Slow-burn space thrillers"),
        _row(2, "Heists that go wrong"),
        *[_titled(1 + at % 3, at=at) for at in range(6)],
    ]
    found = _answer()

    rows = [(r["title"], r["fresh"], len(r["titles"])) for r in found["rows"]]
    assert rows == [
        ("Slow-burn space thrillers", False, 2),
        ("Heists that go wrong", False, 2),
        ("Something new: Nordic crime dramas", True, 2),
    ]
    assert found["rows"][0]["titles"] == ["tmdb-movie-1", "tmdb-movie-4"]


@pytest.mark.parametrize(
    "named",
    [
        "More like Alibi",
        "Because you watched Alibi",
        "For fans of Alibi",
        "In the spirit of Alibi",
        "If you liked Alibi",
    ],
)
def test_a_row_named_after_one_title_is_refused_and_its_titles_stand_in_a_last_row(
    model, checked, named
):
    model["items"] = [
        _row(1, "Slow-burn space thrillers"),
        _row(2, named),
        _titled(1, at=0),
        _titled(2, at=1),
        _titled(9, at=2),
    ]
    found = _answer()

    assert [(r["title"], r["titles"]) for r in found["rows"]] == [
        ("Slow-burn space thrillers", ["tmdb-movie-1"]),
        (answers.LEFTOVER_ROW, ["tmdb-movie-2", "tmdb-movie-3"]),
    ]


def test_no_more_than_five_style_rows_and_one_new_one_are_kept(model, checked):
    model["items"] = [
        *[_row(n, f"Style number {n}") for n in range(1, 8)],
        _row(8, "Something new: one", fresh=True),
        _row(9, "Something new: two", fresh=True),
        *[_titled(1 + at, at=at) for at in range(9)],
    ]
    found = _answer()

    assert [r["title"] for r in found["rows"]] == [
        *[f"Style number {n}" for n in range(1, 6)],
        answers.LEFTOVER_ROW,
        "Something new: one",
    ]
    assert sum(len(r["titles"]) for r in found["rows"]) == 9


@pytest.mark.parametrize(
    "rows",
    [[], [_row(1, "Slow-burn space thrillers")]],
    ids=["no-rows", "rows-no-title-is-in"],
)
def test_an_answer_the_model_grouped_not_at_all_has_no_rows(model, checked, rows):
    model["items"] = [*rows, *[_titled(4, at=at) for at in range(3)]]
    assert _answer()["rows"] == []


def test_the_hero_is_the_titles_ranked_best_first_and_five_at_most(model, checked):
    ranks = [0, 3, 1, 0, 2, 5, 4, 6]
    model["items"] = [_titled(1, hero=r, at=at) for at, r in enumerate(ranks)]
    found = _answer()

    assert found["hero"] == [f"tmdb-movie-{n}" for n in (3, 5, 2, 7, 6)]


def test_a_personal_row_says_which_of_their_own_titles_it_follows(model, checked):
    model["items"] = [
        _row(1, "Quiet heists", like=["Alibi", "Made Up", "Orchard", "Harbour"]),
        _titled(1, at=0),
    ]
    assert _answer(PERSONAL, HISTORY)["rows"][0]["sub"] == "Like Alibi and Orchard"


def test_a_row_of_a_question_not_about_the_asker_names_none_of_theirs(model, checked):
    model["items"] = [_row(1, "Quiet heists", like=["Alibi"]), _titled(1, at=0)]
    assert _answer(taste=HISTORY)["rows"][0]["sub"] == ""


@pytest.mark.parametrize(
    ("question", "taste", "thin"),
    [
        (PERSONAL, Taste(played=["Orchard", "Orchard"], liked=["Alibi"]), True),
        (PERSONAL, Taste(), True),
        (PERSONAL, HISTORY, False),
        (PERSONAL, Taste(portrait="<portrait>"), False),
        (Question(text="a heist that goes wrong"), Taste(), False),
    ],
    ids=["two-own-titles", "no-history", "four-own-titles", "a-portrait", "not-about-them"],
)
def test_a_question_about_an_asker_of_too_little_history_is_thin(
    model, checked, question, taste, thin
):
    assert _answer(question, taste)["thin"] is thin


@pytest.mark.parametrize(
    "said",
    [
        ("A Heist That Goes Wrong", "x" * 61, "a robbery gone bad", "heist films with a twist"),
        ("a robbery gone bad", "heist films with a twist", "caper comedies", "x" * 61),
    ],
    ids=["the-question-first", "the-question-not-said"],
)
def test_at_most_three_rewordings_of_at_most_sixty_characters_and_never_the_question(
    model, checked, said
):
    more = ("caper comedies", "crime thrillers set in one night")
    model["items"] = [_item(NAMES[0]), *[{"kind": "reword", "text": t} for t in (*said, *more)]]
    found = _answer()["rewordings"]

    assert found == ["a robbery gone bad", "heist films with a twist", "caper comedies"]


def test_rewordings_come_with_an_answer_of_no_titles_too(model, checked):
    model["items"] = [{"kind": "reword", "text": "a robbery gone bad"}]
    assert _answer()["rewordings"] == ["a robbery gone bad"]


class _Tmdb:
    def __init__(self, result):
        self.result = result

    def search_results_or_raise(self, title, *, year=None, media_type="movie"):
        return [{**self.result, "id": 7, "name": title, "title": title}]


@pytest.mark.parametrize(
    ("media_type", "result", "genres", "anime"),
    [
        ("tv", {"genre_ids": [16], "origin_country": ["JP"]}, [], True),
        ("tv", {"original_language": "ja"}, ["Animation"], True),
        ("tv", {"genre_ids": [16], "origin_country": ["US"]}, [], False),
        ("tv", {"genre_ids": [18], "origin_country": ["JP"]}, ["Drama"], False),
        ("movie", {"genre_ids": [16], "origin_country": ["JP"]}, ["Animation"], False),
    ],
    ids=["japanese-animated-show", "by-language", "western-cartoon", "japanese-drama", "film"],
)
def test_a_show_is_anime_when_tmdb_has_it_animated_and_japanese(
    monkeypatch, media_type, result, genres, anime
):
    meta = {"runtime_min": None, "season_count": 1, "genres": genres}
    monkeypatch.setattr(answers, "details", lambda *_a, **_k: meta)
    item = {**_item("Paper Moon"), "media_type": media_type, "year": None}

    found = answers._checked(_Tmdb(result), item, Question(text="x"))

    assert found is not None and found["anime"] is anime
