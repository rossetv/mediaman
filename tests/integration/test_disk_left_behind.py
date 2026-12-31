"""Deleting a title whose old copy a disk that lets nothing be deleted still holds."""

from __future__ import annotations

import os
import threading

import pytest

from mediaman.domain.disks import emptying
from mediaman.domain.media_actions.deletion import DeletePlan, DeleteRefused, delete_confirm
from tests.helpers.disks import KEY, World


@pytest.fixture
def world(conn, tmp_path, monkeypatch, fake_http, fake_response):
    made = World(conn, tmp_path, monkeypatch, fake_http, fake_response)
    yield made
    # A delete's files go on a thread, which removes folders under the walk below.
    for thread in threading.enumerate():
        if thread.name == "delete-aside":
            thread.join(20)
    for disk in made.disks.values():
        set_mode(disk.shelf if not disk.path.exists() else disk.path, 0o755)
    made.close()


def set_mode(top, mode: int) -> None:
    for folder, _, _ in os.walk(top):
        if folder != str(top):
            os.chmod(folder, mode)


def delete(world: World, name: str):
    return delete_confirm(
        world.conn, DeletePlan((world.media_id(name),), None), user="ann", role="admin",
        via="web", reauthed=True, even_if_playing=False, secret_key=KEY,
    )  # fmt: skip


@pytest.mark.parametrize("kind", ["film", "show"])
def test_a_title_is_deleted_once_the_disk_with_its_old_copy_is_unplugged(world, kind):
    world.mount("passport", 200, 500)
    world.mount("archive", 200, 100)
    world.as_it_was(films="passport", tv="archive")
    world.share("passport")
    world.share("archive")
    getattr(world, kind)("Old Harbour", "archive")
    set_mode(world.disks["archive"].path, 0o555)
    emptying.stop_using(world.conn, world.disk_id("archive"))
    world.run(12)
    assert sorted(world.disks_with("Old Harbour")) == ["archive", "passport"]

    with pytest.raises(DeleteRefused) as refused:
        delete(world, "Old Harbour")
    assert refused.value.message == (
        "An old copy of it is still on archive and can’t be deleted from there; unplug archive, "
        "and it can be deleted; nothing was deleted"
    )

    world.unplug("archive")
    world.run(12)
    delete(world, "Old Harbour")
    assert world.disks_with("Old Harbour") == ["archive"]
