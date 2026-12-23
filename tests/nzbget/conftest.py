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
