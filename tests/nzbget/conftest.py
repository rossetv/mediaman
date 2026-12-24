from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.nzbget.rig import Rig


@pytest.fixture(scope="session")
def rig(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Rig]:
    folder: Path = tmp_path_factory.mktemp("rig")
    made = Rig(folder)
    try:
        made.set_up()
        yield made
    finally:
        made.close()
        print(made.app.log.read_text())


@pytest.fixture(autouse=True)
def _as_new(rig: Rig) -> None:
    """Put right what a test that failed may have left."""
    rig.nzbget.hold.unlink(missing_ok=True)
    for post in rig.usenet.posts.values():
        post.slow = 0.0
    rig.plex.watching.clear()
    rig.nzbget.call("resumedownload")
    if rig.app.process.poll() is None and rig.app.how:
        rig.app.kill()
    if rig.app.process.poll() is not None:
        rig.app.start()
