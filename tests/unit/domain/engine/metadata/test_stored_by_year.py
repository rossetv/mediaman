"""A nightly show stored with its seasons by the year, as TVmaze numbers it, which TMDB numbers by
the season: its new nights are added under TVmaze's number, or for a person to look at."""

from __future__ import annotations

import logging
from datetime import date, timedelta

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.library import store
from mediaman.domain.engine.metadata.numbering import plan_refresh
from mediaman.domain.engine.metadata.refresh import RefreshSources, refresh_title
from mediaman.domain.engine.metadata.tvmaze import TvmazeShow
from mediaman.domain.engine.metadata.types import EpisodeInfo, SeasonInfo, SeriesInfo

DAY = timedelta(days=1)
NOW = "2026-12-23T12:00:00+00:00"
#: Weeknights from the first of December into the new year.
NIGHTS = [night for n in range(50) if (night := date(2026, 12, 1) + n * DAY).weekday() < 5]


class _Show:
    """What the two sources list, by night, and the store's rows of it."""

    def __init__(self, conn, **fields) -> None:
        self.conn = conn
        self.ours = [(night, f"Guest {night:%j}") for night in NIGHTS]
        self.theirs = list(self.ours)
        self.specials: list[date] = []
        self.unfetched: set[int] = set()
        #: How much higher TVmaze numbers than what is stored.
        self.off = 0
        #: What TVmaze lacks though its numbers go on past it, and what TMDB dates otherwise.
        self.skipped: set[tuple[date, str]] = set()
        self.dated: dict[tuple[date, str], date] = {}
        self.id = store.add_series(
            conn, tmdb_id=1, title="Made Up Tonight", now=NOW, numbering_source="frozen",
            tvdb_id=4242, **fields,
        )  # fmt: skip

    def tmdb(self) -> SeriesInfo:
        eps = tuple(
            EpisodeInfo(12, n, title=title, tmdb_episode_id=self._id(night, title),
                        air_date_utc=str(self.dated.get((night, title), night)))
            for n, (night, title) in enumerate(self.ours, 1)
        )  # fmt: skip
        extra = tuple(
            EpisodeInfo(0, n, title=f"Best of {n}", tmdb_episode_id=900 + n,
                        air_date_utc=str(night))
            for n, night in enumerate(self.specials, 1)
        )  # fmt: skip
        return SeriesInfo(1, "Made Up Tonight", tvdb_id=4242, seasons=(
            *([SeasonInfo(0, extra)] if extra else []), SeasonInfo(12, eps),
        ))  # fmt: skip

    @staticmethod
    def _id(night: date, title: str) -> int:
        return (night - NIGHTS[0]).days * 2 + 1 + title.startswith("Second")

    def tvmaze(self) -> tuple[SeasonInfo, ...]:
        years: dict[int, list[EpisodeInfo]] = {}
        for night, title in self.theirs:
            held = years.setdefault(night.year, [])
            held.append(
                EpisodeInfo(
                    night.year, len(held) + 1 + self.off, title=title, aired_on=str(night),
                    air_date_utc=f"{night + DAY}T04:35:00+00:00",
                )
            )  # fmt: skip
        lacked = {title for _, title in self.skipped}
        return tuple(
            SeasonInfo(year, tuple(e for e in eps if e.title not in lacked))
            for year, eps in years.items()
        )

    def adopt(self, count: int) -> None:
        """Take the first nights as they were stored elsewhere, by the year."""
        numbers: dict[int, int] = {}
        for night, title in self.ours[:count]:
            numbers[night.year] = numbers.get(night.year, 0) + 1
            store.add_episode(
                self.conn, self.id, night.year, numbers[night.year], title=title,
                air_date_utc=str(night), tmdb_episode_id=self._id(night, title),
            )  # fmt: skip
        self.conn.commit()

    def refresh(self, *, answers: bool = True):
        plan = self.plan(answers=answers)
        store.refresh_episodes(self.conn, self.id, plan.episodes, NOW)
        return plan

    def plan(self, *, answers: bool = True):
        tmdb = self.tmdb()
        fetched = {
            (s.season_number, e.episode_number): None
            for s in tmdb.seasons for e in s.episodes
            if e.tmdb_episode_id not in self.unfetched
        }  # fmt: skip
        return plan_refresh(
            tmdb, "frozen", tvmaze=self.tvmaze() if answers else None, tvdb_ids=fetched,
            stored=store.list_episodes(self.conn, self.id),
            downloading=store.held_episodes(self.conn, self.id),
        )  # fmt: skip

    def rows(self) -> dict[tuple[date, str], tuple[int, int, bool]]:
        """Each regular row's place and whether it is up for review, by its night and title."""
        return {
            (date.fromisoformat((r["aired_on"] or r["air_date_utc"])[:10]), r["title"]): (
                r["season_number"], r["episode_number"], bool(r["numbering_review"]),
            )
            for r in store.list_episodes(self.conn, self.id)
            if r["season_number"]
        }  # fmt: skip

    def expected(self) -> dict[tuple[date, str], tuple[int, int, bool]]:
        return {
            (date.fromisoformat(e.aired_on), e.title): (*(e.season_number, e.episode_number), False)
            for s in self.tvmaze() for e in s.episodes
        }  # fmt: skip


@pytest.fixture
def show(conn):
    return _Show(conn)


def test_new_nights_are_added_under_the_number_of_the_year_over_new_year_too(show):
    show.adopt(8)
    plan = show.refresh()
    assert plan.unmatched == ()
    assert show.rows() == show.expected()
    assert (2027, 1, False) in show.rows().values()


def test_the_first_night_of_a_year_with_none_stored_opens_its_season(show):
    show.adopt(sum(night.year == 2026 for night in NIGHTS))
    show.refresh()
    assert show.rows() == show.expected()


def test_nights_whose_ids_come_with_a_later_refresh_are_added_then_in_their_place(show):
    """The ids are read the latest first, a few at a time."""
    show.adopt(8)
    show.unfetched = {show._id(*of) for of in show.ours[8:20]}
    assert len(show.refresh().unmatched) == 12
    show.unfetched = set()
    show.refresh()
    assert show.rows() == show.expected()


def test_a_night_tvmaze_does_not_have_yet_is_reviewed_until_it_has(show):
    show.adopt(8)
    show.ours, listed = show.ours[:10], show.theirs
    show.theirs = listed[:9]
    show.refresh()
    assert show.rows()[show.ours[9]] == (2026, 10, True)
    show.theirs = listed[:10]
    show.refresh()
    assert show.rows() == show.expected()


def test_a_night_tvmaze_never_lists_takes_the_number_of_no_other(show):
    show.adopt(8)
    everything = show.ours
    alone = (date(2026, 12, 13), "A rerun")
    show.ours, show.theirs = [*everything[:9], alone], everything[:9]
    show.refresh()
    assert show.rows()[alone] == (2026, 10, True)
    show.ours, show.theirs = sorted([*everything, alone]), everything
    show.refresh()
    show.refresh()
    rows = show.rows()
    place = rows.pop(alone)
    assert place[2] and place[:2] not in {of[:2] for of in rows.values()}
    assert rows == show.expected()


def test_while_tvmaze_is_silent_a_new_night_is_reviewed_and_settled_by_the_next_refresh(show):
    show.adopt(8)
    show.refresh(answers=False)
    assert {row[2] for row in list(show.rows().values())[8:]} == {True}
    show.refresh()
    assert show.rows() == show.expected()


def test_two_episodes_of_one_night_are_told_by_their_titles_or_reviewed(show):
    show.adopt(8)
    double = show.ours[9][0]
    show.ours.insert(10, (double, "Second helping"))
    show.theirs = list(show.ours)
    show.refresh()
    assert show.rows() == show.expected()


def test_two_episodes_of_one_night_that_nothing_tells_apart_are_reviewed_for_good(show):
    show.adopt(8)
    double = show.ours[9][0]
    show.ours.insert(10, (double, "Second helping"))
    show.theirs = [*show.ours[:9], (double, "One"), (double, "Two"), *show.ours[11:]]
    for _ in range(2):
        show.refresh()
        rows = show.rows()
        assert [rows[of][2] for of in show.ours[9:11]] == [True, True]
        assert [rows[of] for of in show.ours[11:]] == [show.expected()[of] for of in show.ours[11:]]


def test_where_tvmaze_numbers_what_is_stored_otherwise_new_nights_are_reviewed(show):
    show.adopt(8)
    show.off = 3
    show.refresh()
    assert [show.rows()[of] for of in show.ours[8:10]] == [(2026, 9, True), (2026, 10, True)]


def test_a_special_is_never_numbered_as_a_night(show):
    show.adopt(8)
    show.specials = [show.ours[9][0]]
    plan = show.refresh()
    assert show.rows() == show.expected()
    assert [e.season_number for e in plan.unmatched] == [0]


@pytest.mark.parametrize("policy", ["all", "future"])
def test_nights_missed_since_are_wanted_as_the_show_wishes(conn, policy):
    show = _Show(conn, monitor_new=policy)
    show.adopt(8)
    show.refresh()
    wanted = {r["aired_on"] for r in store.list_episodes(conn, show.id) if r["monitored"]} - {
        str(night) for night in NIGHTS[:8]
    }
    assert wanted == {str(n) for n in NIGHTS[8:] if policy == "all" or n >= date(2026, 12, 23)}


def test_a_night_with_a_file_or_that_a_person_settled_keeps_its_number(show):
    show.adopt(8)
    listed = show.theirs
    show.ours = show.ours[:11]
    show.theirs = listed[:8]
    show.refresh()
    filed, settled = (r for r in store.list_episodes(show.conn, show.id)[8:10])
    store.add_episode_file(show.conn, filed["id"], "night.mkv", NOW)
    show.conn.execute(
        "UPDATE engine_episodes SET numbering_review = 0, numbering_settled = 1 WHERE id = ?",
        (settled["id"],),
    )
    show.conn.commit()
    # TVmaze has one more night before them.
    show.theirs = [*listed[:8], (date(2026, 12, 12), "Extra"), *listed[8:11]]
    show.refresh()
    rows = {r["id"]: r for r in store.list_episodes(show.conn, show.id)}
    assert [rows[r["id"]]["episode_number"] for r in (filed, settled)] == [9, 10]


def _show_only(show, numbers) -> dict[int, int]:
    """Put nights up for review as a refresh does that cannot place them: under TMDB's number, in
    a season the show does not have. Returns the row of each."""
    for number in numbers:
        night, title = show.ours[number - 1]
        store.show_unplaced(
            show.conn, show.id, 12, number, NOW, title=title, air_date_utc=str(night),
            tmdb_episode_id=show._id(night, title),
        )  # fmt: skip
    rows = store.list_episodes(show.conn, show.id)
    return {r["episode_number"]: r["id"] for r in rows if r["season_number"] == 12}


def _seasons(show) -> list[int]:
    rows = show.conn.execute("SELECT season_number FROM engine_seasons ORDER BY 1").fetchall()
    return [n for (n,) in rows]


def test_nights_a_refresh_before_could_only_show_get_their_place(show):
    show.adopt(8)
    _show_only(show, range(9, 15))
    show.refresh()
    assert show.rows() == show.expected()
    assert _seasons(show) == [2026, 2027]
    assert all(r["monitored"] for r in store.list_episodes(show.conn, show.id))


def test_nights_only_shown_that_a_show_of_new_ones_alone_did_not_ask_for_stay_in_review(conn):
    show = _Show(conn, monitor_new="future")
    show.adopt(8)
    _show_only(show, range(9, 20))
    for _ in range(2):
        show.refresh()
        listed = {r["aired_on"] for r in store.episodes_for_review(conn, show.id)}
        # The nights before the day of the refresh.
        assert listed == {str(night) for night in NIGHTS[8:19] if night < date(2026, 12, 23)}
        assert {of: row[:2] for of, row in show.rows().items()} == {
            of: row[:2] for of, row in show.expected().items()
        }


@pytest.mark.parametrize("whole", [False, True], ids=["one night", "the season"])
def test_what_a_person_stopped_wanting_stays_so_when_it_gets_its_place(show, whole):
    show.adopt(8)
    ids = _show_only(show, range(9, 13))
    if whole:
        show.conn.execute(
            "UPDATE engine_seasons SET monitored = 0 WHERE series_id = ? AND season_number = 12",
            (show.id,),
        )
        show.conn.commit()
    else:
        store.set_episodes_monitored(show.conn, [ids[9]], False)
    for _ in range(2):
        show.refresh()
        assert show.rows() == show.expected()
        off = {r["id"] for r in store.list_episodes(show.conn, show.id) if not r["monitored"]}
        assert off == (set(ids.values()) if whole else {ids[9]})


@pytest.mark.parametrize("kept", [9, 12])
def test_a_night_a_person_keeps_where_it_was_shown_holds_no_other_back(show, kept):
    show.adopt(8)
    ids = _show_only(show, range(9, 13))
    store.accept_source_numbering(show.conn, ids[kept])
    for _ in range(2):
        show.refresh()
        rows = show.rows()
        assert rows.pop(show.ours[kept - 1]) == (12, kept, False)
        expected = show.expected()
        del expected[show.ours[kept - 1]]
        assert rows == expected


def test_a_number_a_person_settles_while_a_refresh_reads_is_not_moved(show):
    show.adopt(8)
    ids = _show_only(show, range(9, 13))
    plan = show.plan()
    store.accept_source_numbering(show.conn, ids[9])
    store.refresh_episodes(show.conn, show.id, plan.episodes, NOW)
    row = store.get_episode(show.conn, ids[9])
    assert (row["season_number"], row["episode_number"], row["numbering_settled"]) == (12, 9, 1)
    places = [row[:2] for row in show.rows().values()]
    assert len(places) == len(set(places))


def _refresh_from_the_sources(show) -> None:
    class Tmdb:
        def series(self, _id):
            return show.tmdb()

        def named(self, _name):
            return ()

        def tvdb_episode_ids(self, _id, episodes):
            return dict.fromkeys(episodes)

    class Tvmaze:
        def lookup(self, **_ids):
            return TvmazeShow(tvmaze_id=77, title="Made Up Tonight")

        def episodes(self, _id):
            return show.tvmaze()

    sources = RefreshSources(tmdb=Tmdb(), tvmaze=Tvmaze())
    assert refresh_title(show.conn, "series", show.id, NOW, sources) is not None


def test_what_is_left_out_is_told_in_one_line_for_a_show(show, caplog):
    show.adopt(8)
    show.specials = [show.ours[9][0], show.ours[12][0]]

    with caplog.at_level(logging.INFO, "mediaman.domain.engine.metadata.refresh"):
        _refresh_from_the_sources(show)
    [line] = [r.getMessage() for r in caplog.records if "left out" in r.getMessage()]
    assert "2 " in line and "Made Up Tonight" in line
    assert show.rows() == show.expected()


FRIDAY, MONDAY = date(2026, 12, 11), date(2026, 12, 14)


def _on_mondays_number(show) -> list[tuple[str, bool]]:
    """The nights at the number Monday's was downloaded under, and whether they are in review."""
    return [
        (r["aired_on"], bool(r["numbering_review"]))
        for r in store.list_episodes(show.conn, show.id)
        if (r["season_number"], r["episode_number"]) == (2026, 9)
    ]


@pytest.mark.parametrize("upto", ["sending", "completed", "held"])
def test_the_number_of_a_night_being_downloaded_is_given_to_no_other(show, upto):
    """TVmaze lacks the Friday at first, so the Monday after it is numbered as the Friday is."""
    show.adopt(8)
    everything = show.theirs
    show.theirs = [of for of in everything if of[0] != FRIDAY]
    show.ours = [of for of in show.ours if of[0] <= date(2026, 12, 18)]
    show.refresh()
    [monday] = [r for r in store.list_episodes(show.conn, show.id) if r["aired_on"] == str(MONDAY)]
    assert (monday["episode_number"], monday["numbering_review"]) == (9, 0)
    grab = state.begin_grab(
        show.conn, tracking_id="t", kind="tv", title_id=show.id, release_title="x",
        origin="backlog", now=NOW, episode_ids=[monday["id"]],
    )  # fmt: skip
    if upto != "sending":
        state.set_grab_state(show.conn, grab, upto, NOW)

    show.theirs = everything
    for _ in range(3):
        _refresh_from_the_sources(show)
        assert [night for night, _ in _on_mondays_number(show)] == [str(MONDAY)]
    if upto != "completed":
        state.set_grab_state(show.conn, grab, "completed", NOW)
    state.set_grab_state(show.conn, grab, "importing", NOW)
    store.add_episode_file(show.conn, monday["id"], "monday.mkv", NOW)
    state.set_grab_state(show.conn, grab, "imported", NOW)
    show.refresh()
    assert [night for night, _ in _on_mondays_number(show)] == [str(MONDAY)]
    assert show.rows()[FRIDAY, "Guest 345"][2]


def test_a_download_begun_while_a_refresh_reads_keeps_its_number(show):
    show.adopt(8)
    everything = show.theirs
    show.theirs = [of for of in everything if of[0] != FRIDAY]
    show.refresh()
    [monday] = [r for r in store.list_episodes(show.conn, show.id) if r["aired_on"] == str(MONDAY)]
    show.theirs = everything
    plan = show.plan()
    state.begin_grab(
        show.conn, tracking_id="t", kind="tv", title_id=show.id, release_title="x",
        origin="backlog", now=NOW, episode_ids=[monday["id"]],
    )  # fmt: skip
    store.refresh_episodes(show.conn, show.id, plan.episodes, NOW)
    for _ in range(2):
        assert [night for night, _ in _on_mondays_number(show)] == [str(MONDAY)]
        places = [row[:2] for row in show.rows().values()]
        assert len(places) == len(set(places))
        show.refresh()


def test_a_night_numbered_as_its_neighbour_is_put_right_once_the_neighbour_is_listed(show):
    """One night apart is no slip of the clocks for a show on every night."""
    show.adopt(8)
    everything = show.theirs
    show.theirs = [of for of in everything if of[0] != date(2026, 12, 15)]
    show.refresh()
    show.theirs = everything
    show.refresh()
    assert show.rows() == show.expected()


@pytest.mark.parametrize("bad", ["lacked", "a day late"])
@pytest.mark.parametrize("at", [3, 14, 19], ids=["long ago", "lately", "the last"])
def test_one_stored_night_the_sources_differ_on_keeps_no_new_one_back(show, bad, at):
    show.adopt(20)
    night, title = show.ours[at]
    expected = {of: row for of, row in show.expected().items() if of not in show.ours[:20]}
    if bad == "lacked":
        show.skipped = {(night, title)}
    else:
        show.dated = {(night, title): night + DAY}
    show.refresh()
    rows = show.rows()
    assert {of: rows[of] for of in expected} == expected


@pytest.mark.parametrize("extra", [True, False], ids=["one more", "one fewer"])
@pytest.mark.parametrize("at", [12, 18, 19])
def test_where_tvmaze_counts_one_night_more_or_fewer_no_new_one_gets_anothers_number(
    show, extra, at
):
    show.adopt(20)
    right = {of: row[:2] for of, row in show.expected().items()}
    if extra:
        show.theirs.insert(at, (show.ours[at][0] - DAY, "Extra"))
    else:
        del show.theirs[at]
    show.refresh()
    rows = show.rows()
    assert all(rows[of][2] or rows[of][:2] == right[of] for of in show.ours[20:])
