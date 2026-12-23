from __future__ import annotations

import pytest

from mediaman.domain.engine import config_store
from mediaman.domain.engine.api import Asks
from mediaman.domain.engine.library import asking, presence, store

NOW = "2026-03-05T12:00:00+00:00"


@pytest.mark.parametrize(
    ("kinds", "folder"),
    [(("anime",), "anime"), (("anime", "tv"), "TV")],
    ids=["its-own", "shared-with-tv"],
)
def test_a_waiting_folder_is_called_by_the_library_that_keeps_it(conn, tmp_path, kinds, folder):
    path = tmp_path / "shows"
    path.mkdir()
    root = store.add_root_folder(conn, "tv", str(path), NOW)
    for number, kind in enumerate(kinds, 1):
        config_store.set_library_settings(conn, str(number), kind=kind, root_folder_id=root)

    page = f"settings/files/library-{len(kinds)}"
    assert asking.pages(conn) == {str(path): Asks(folder, page)}


def test_a_folder_that_could_not_be_written_to_after_the_yes_is_not_called_empty(conn, tmp_path):
    path = tmp_path / "films"
    path.mkdir()
    store.add_root_folder(conn, "movie", str(path), NOW)
    presence.say_connected(conn, str(path), lambda _: False)

    [asks] = asking.pages(conn).values()

    assert asking.words(asks) == "mediaman can’t write to the films folder. Check its permissions."
    assert asking.viewer_words(asks.folder) == "The films folder is empty. It waits for an admin."
