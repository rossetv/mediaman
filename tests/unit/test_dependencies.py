"""What the app imports at run time is declared, not borrowed from another package."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).parents[2]


def test_the_time_zone_database_is_declared_and_locked():
    # zoneinfo needs it wherever the system has no zone files, as in a slim image.
    deps = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["dependencies"]
    lock = (ROOT / "requirements.lock").read_text()

    assert any(re.match(r"tzdata\b", dep) for dep in deps)
    assert re.search(r"^tzdata==\S+ \\\n\s+--hash=sha256:", lock, re.M)
