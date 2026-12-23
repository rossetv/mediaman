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
def test_a_folder_not_writable_is_called_by_the_library_that_keeps_it(
    conn, tmp_path, kinds, folder
):
    path = tmp_path / "shows"
    path.mkdir()
    root = store.add_root_folder(conn, "tv", str(path), NOW)
    for number, kind in enumerate(kinds, 1):
        config_store.set_library_settings(conn, str(number), kind=kind, root_folder_id=root)

    presence.choose(conn, lambda _: False, [str(path)])

    page = f"settings/files/library-{len(kinds)}"
    assert asking.pages(conn) == {str(path): Asks(folder, page, unwritable=True)}
