"""POST /api/downloads/{key}/stop with the key of a copy mediaman fetches by itself."""

from __future__ import annotations

from dataclasses import replace

import pytest

from mediaman.domain.downloads import titles
from mediaman.domain.engine.api import EpisodeRef, QueueStatus
from mediaman.domain.engine.fake import FakeEngine
from tests.unit.web.test_downloads_presses import (
    FILM,
    SHOW,
    _downloading,
    _press,
    _release,
    _still_wanted,
    admin,
    client,
    fake,
)

__all__ = ["admin", "client", "fake"]


@pytest.fixture
def seen(conn):
    """The keys of the rows and of what is fetched by itself, as an admin is told them now."""

    def keys() -> tuple[list[str], list[str]]:
        titles.forget_built()
        told = titles.glance(conn, "0" * 64, "alex", admin=True)
        return [r["key"] for r in told["rows"]], [q["key"] for q in told["quiet"]]

    return keys


def test_the_stop_of_a_better_file_of_a_film_ends_that_copy_alone(fake, admin, seen):
    fake.add_title(FILM)
    fake.finish(_downloading(fake, _release(FILM, "first")))
    better = _release(FILM, "better")
    fake.offer(better)
    fake._start(better, replace_existing=True)
    (key,) = seen()[1]

    replies = [_press(admin, key, "stop"), _press(admin, key, "stop")]

    assert [r.status_code for r in replies] == [200, 200]
    assert key == "movie-501:better:copy"
    assert fake.queue() == () and fake.files_of(FILM)
    assert _still_wanted(fake)


def test_the_stop_of_a_copy_leaves_the_other_episodes_of_its_show_coming(
    fake, admin, seen, monkeypatch
):
    there, coming = EpisodeRef(1, 1), EpisodeRef(1, 2)
    fake.add_title(SHOW, frozenset({1}))
    fake.finish(_downloading(fake, _release(SHOW, "e1", there)))
    _downloading(fake, _release(SHOW, "e2", coming))
    better = _release(SHOW, "e1-again", there)
    fake.offer(better)
    ref = fake._start(better, replace_existing=True, asked=True)
    listed = FakeEngine.queue
    # Asked for, and waiting for whoever watches the old file.
    monkeypatch.setattr(
        FakeEngine,
        "queue",
        lambda self: tuple(replace(q, waits=q.ref == ref) for q in listed(self)),
    )
    rows, quiet = seen()
    assert (rows, quiet) == (["tv-601"], ["tv-601:copy"])

    reply = _press(admin, quiet[0], "stop")

    assert reply.status_code == 200
    going = [q.episodes for q in fake.queue() if q.status is not QueueStatus.SEARCHING]
    assert going == [(coming,)]
    assert [f.episodes for f in fake.files_of(SHOW)] == [(there,)]
    assert there in {e.episode for e in fake.episodes(SHOW) if e.wanted}
