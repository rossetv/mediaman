"""A stop ends the ask of whoever pressed it: no ready mail follows for what was in before.
Anybody else who waited is told once what is there, if anything is, and whoever asks again is
mailed as ever. By the presses of the pages."""

# ruff: noqa: F811 - the fixtures shared from test_downloads_presses are taken as arguments

from __future__ import annotations

from datetime import date, timedelta
from unittest.mock import MagicMock

import pytest

from mediaman.domain.downloads import requested
from mediaman.domain.downloads.notifications import check_download_notifications
from mediaman.domain.downloads.titles import forget_built
from mediaman.domain.engine.api import EpisodeRef
from mediaman.domain.media_actions import jobs
from mediaman.shared.time import now_utc
from tests.helpers.factories import insert_download_notification
from tests.unit.web.test_downloads_presses import (  # noqa: F401 - fixtures
    FILM,
    SHOW,
    _downloading,
    _keys,
    _press,
    _release,
    client,
    fake,
    page,
)


@pytest.fixture
def mails(conn, monkeypatch):
    """Runs the check of what is ready; gives whom it mailed, each with the subject."""
    mailer = MagicMock()
    monkeypatch.setattr("mediaman.domain.mail.provider.load_mailer", lambda *a, **k: mailer)
    monkeypatch.setattr(
        "mediaman.domain.downloads._notification_email._tmdb_meta", lambda *a, **k: None
    )
    # The pause between two looks at one title is not what is tested.
    monkeypatch.setattr(
        "mediaman.domain.downloads.notifications._is_backed_off", lambda *a, **k: False
    )

    def check() -> list[tuple[str, str]]:
        mailer.reset_mock()
        check_download_notifications(conn, "0" * 64)
        said = [c.kwargs for c in mailer.send.call_args_list]
        return [(s["to"].partition("@")[0], s["subject"]) for s in said]

    return check


def _ask(conn, name: str, season: int | None = 1, *, film: bool = False) -> int:
    return insert_download_notification(
        conn,
        email=f"{name}@example.com",
        username=name,
        title="Ember Coast" if film else "Salt Road",
        media_type="movie" if film else "tv",
        service="radarr" if film else "sonarr",
        tmdb_id=(FILM if film else SHOW).tmdb_id,
        season_number=None if film else season,
    )


def _one_in_one_coming(fake, seasons=frozenset({1})) -> str:
    """Season 1 with its first episode in and the second downloading; the ref of that one."""
    fake.add_title(SHOW, seasons)
    fake.finish(_downloading(fake, _release(SHOW, "one", EpisodeRef(1, 1))))
    return _downloading(fake, _release(SHOW, "two", EpisodeRef(1, 2)))


def _by_downloads(admin):
    return _press(admin, "tv-601", "stop", seasons=[1])


def _switch_off(admin, **what: int):
    said = admin.post("/api/watch/manage/tmdb-tv-601/wanted", json={"wanted": False, **what})
    assert said.status_code == 200
    return said


def _by_the_title_page(admin):
    return _switch_off(admin, season=1)


@pytest.mark.parametrize("stop", [_by_downloads, _by_the_title_page])
@pytest.mark.parametrize("season", [1, None], ids=["season", "show"])
def test_a_stop_with_some_of_it_in_mails_what_is_there_to_the_others_and_not_to_who_pressed(
    fake, page, conn, mails, stop, season
):
    _one_in_one_coming(fake)
    _ask(conn, "alex", season)
    _ask(conn, "sam", season)

    assert stop(page("alex")).status_code == 200

    of = "Salt Road" if season is None else "Salt Road, season 1"
    assert mails() == [("sam", f"1 of 2 episodes ready: {of}")]
    assert mails() == []


@pytest.mark.parametrize("stop", [_by_downloads, _by_the_title_page])
def test_a_stop_with_nothing_in_mails_nobody_whatever_comes_later(fake, page, conn, mails, stop):
    fake.add_title(SHOW, frozenset({1}))
    _downloading(fake, _release(SHOW, "one", EpisodeRef(1, 1), EpisodeRef(1, 2)))
    _ask(conn, "alex")
    _ask(conn, "sam")

    assert stop(page("alex")).status_code == 200
    assert mails() == []

    # As somebody else's own ask brings it, long after.
    fake.set_wanted(SHOW, True, frozenset({1}))
    fake.finish(_downloading(fake, _release(SHOW, "two", EpisodeRef(1, 1), EpisodeRef(1, 2))))
    assert mails() == []


@pytest.mark.parametrize("name", ["alex", "sam"])
def test_a_better_copy_cancelled_ends_no_ask_of_a_show_that_is_all_here(
    fake, page, conn, mails, name
):
    fake.add_title(SHOW, frozenset({1}))
    fake.finish(_downloading(fake, _release(SHOW, "all", EpisodeRef(1, 1), EpisodeRef(1, 2))))
    # Season 2 nobody asked for.
    _ask(conn, name, None)
    copy = _release(SHOW, "better", EpisodeRef(1, 2))
    fake.offer(copy)
    fake.grab(copy, replace_existing=True)

    _keys(_press(page("alex"), "tv-601", "stop", seasons=[1]))

    assert mails() == [(name, "Ready: Salt Road")]


def _by_the_assistant(admin, conn) -> None:
    (row,) = jobs.queue(conn, "0" * 64, user="alex", role="admin")["items"]
    jobs.cancel(conn, "0" * 64, row["job_ref"], user="alex", role="admin", via="assistant")


@pytest.mark.parametrize(
    "stop",
    [
        lambda admin, _: _keys(_press(admin, "tv-601", "stop", seasons=[2])),
        lambda admin, _: _switch_off(admin, season=2),
        lambda admin, _: _switch_off(admin),
        _by_the_assistant,
    ],
    ids=["downloads", "title page, season", "title page, show", "assistant"],
)
def test_who_asked_for_the_show_is_told_that_a_season_stopped_is_not_here(
    fake, page, conn, mails, stop
):
    past = date(2025, 1, 1)
    fake.know_show(
        SHOW.tmdb_id, "Salt Road", tvdb_id=901, seasons={1: [past] * 2, 2: [past] * 2, 3: [past]}
    )
    # Long enough looked for to be the assistant's to cancel.
    fake.advance(-timedelta(hours=11))
    # Nobody asked for season 3.
    fake.add_title(SHOW, frozenset({1, 2}))
    fake.finish(_downloading(fake, _release(SHOW, "all", EpisodeRef(1, 1), EpisodeRef(1, 2))))
    if stop is not _by_the_assistant:
        _downloading(fake, _release(SHOW, "two", EpisodeRef(2, 1), EpisodeRef(2, 2)))
    _ask(conn, "sam", None)

    stop(page("alex"), conn)

    assert mails() == [("sam", "2 of 4 episodes ready: Salt Road")]
    assert mails() == []


def test_a_season_stopped_beside_one_that_is_all_in_mails_nobody(fake, page, conn, mails):
    fake.add_title(SHOW)
    fake.finish(_downloading(fake, _release(SHOW, "all", EpisodeRef(2, 1), EpisodeRef(2, 2))))
    _ask(conn, "alex", None)

    _keys(_press(page("alex"), "tv-601", "stop", seasons=[1]))

    assert mails() == []


def test_an_episode_that_lands_after_the_stop_is_not_mailed(fake, page, conn, mails):
    fake.add_title(SHOW, frozenset({1}))
    late = _downloading(fake, _release(SHOW, "one", EpisodeRef(1, 1)))
    _downloading(fake, _release(SHOW, "two", EpisodeRef(1, 2)))
    fake.downloaded(late)
    _ask(conn, "sam")

    _keys(_press(page("alex"), "tv-601", "stop", seasons=[1]))
    fake.finish(late)

    assert mails() == []


def test_a_season_that_goes_on_without_one_episode_is_mailed_when_the_rest_is_in(
    fake, page, conn, mails
):
    fake.add_title(SHOW, frozenset({1}))
    rest = _downloading(fake, _release(SHOW, "one", EpisodeRef(1, 1)))
    _ask(conn, "sam")

    said = page("alex").post(
        "/api/watch/manage/tmdb-tv-601/wanted",
        json={"wanted": False, "season": 1, "episodes": [2]},
    )
    assert said.status_code == 200 and mails() == []
    fake.finish(rest)

    assert mails() == [("sam", "1 of 2 episodes ready: Salt Road, season 1")]
    assert mails() == []


def test_a_season_all_in_before_another_is_stopped_is_still_mailed(fake, page, conn, mails):
    fake.add_title(SHOW)
    fake.finish(_downloading(fake, _release(SHOW, "all", EpisodeRef(2, 1), EpisodeRef(2, 2))))
    _ask(conn, "sam", 2)

    _keys(_press(page("alex"), "tv-601", "stop", seasons=[1]))

    assert mails() == [("sam", "Ready: Salt Road, season 2")]


@pytest.mark.parametrize("film", [False, True])
def test_a_stop_undone_mails_each_who_waited_once(fake, page, conn, mails, film):
    if film:
        fake.add_title(FILM)
        _downloading(fake, _release(FILM, "one"))
    else:
        _one_in_one_coming(fake)
    _ask(conn, "alex", film=film)
    _ask(conn, "sam", film=film)
    key = "movie-501" if film else "tv-601"
    admin = page("alex")

    said = _press(admin, key, "stop", **({} if film else {"seasons": [1]})).json()
    for again in said["again"]:
        body = {"wanted": True, **again}
        assert admin.post(f"/api/watch/manage/tmdb-{key}/wanted", json=body).status_code == 200
    assert mails() == []
    for number, item in enumerate(fake.queue()):
        wanted = _release(item.key, f"again{number}", *item.episodes)
        fake.finish(_downloading(fake, wanted))

    assert sorted(name for name, _ in mails()) == ["alex", "sam"]
    assert mails() == []


def test_who_was_told_of_a_part_hears_nothing_twice_when_the_stop_is_undone(
    fake, page, conn, mails
):
    _one_in_one_coming(fake)
    _ask(conn, "alex")
    _ask(conn, "sam")
    admin = page("alex")
    _keys(_by_downloads(admin))
    assert [name for name, _ in mails()] == ["sam"]

    again = {"wanted": True, "season": 1, "episodes": [2]}
    assert admin.post("/api/watch/manage/tmdb-tv-601/wanted", json=again).status_code == 200
    fake.finish(_downloading(fake, _release(SHOW, "again", EpisodeRef(1, 2))))

    assert mails() == [("alex", "Ready: Salt Road, season 1")]
    assert mails() == []


def test_an_undo_opens_neither_an_older_ask_nor_one_made_again(fake, page, conn, mails):
    admin = page("alex")
    fake.add_title(SHOW, frozenset({1}))
    _ask(conn, "maya")
    _keys(_by_downloads(admin))
    again = {"wanted": True, "season": 1}
    fake.set_wanted(SHOW, True, frozenset({1}))
    forget_built()
    closed = _ask(conn, "sam")
    _keys(_by_downloads(admin))
    asked_again = _ask(conn, "sam")

    assert admin.post("/api/watch/manage/tmdb-tv-601/wanted", json=again).status_code == 200

    waiting = conn.execute("SELECT id FROM download_notifications WHERE notified = 0").fetchall()
    assert [r[0] for r in waiting] == [asked_again] and closed != asked_again


def test_one_who_takes_their_request_back_is_not_mailed_and_the_other_who_asked_is(
    fake, page, conn, mails
):
    last = _one_in_one_coming(fake)
    for name in ("sam", "maya"):
        _ask(conn, name)
        requested.record(
            conn, name, "tv", SHOW.tmdb_id, now_utc(),
            started=name == "sam", seasons=frozenset({1}), asked_for=frozenset({1}),
        )  # fmt: skip

    _keys(_press(page("sam"), "tv-601", "forget"))
    assert mails() == []
    fake.finish(last)

    assert mails() == [("maya", "Ready: Salt Road, season 1")]
    _ask(conn, "sam")
    assert mails() == [("sam", "Ready: Salt Road, season 1")]
