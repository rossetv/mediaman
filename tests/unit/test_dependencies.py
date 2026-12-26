"""What the app imports at run time is declared, not borrowed from another package."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]


# zoneinfo needs tzdata wherever the system has no zone files, as in a slim image.
# webauthn is imported only inside functions, so a start-up would not miss it.
@pytest.mark.parametrize("package", ["tzdata", "webauthn"])
def test_a_run_time_package_is_declared_and_locked(package):
    deps = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["dependencies"]
    lock = (ROOT / "requirements.lock").read_text()

    assert any(re.match(rf"{package}\b", dep) for dep in deps)
    assert re.search(rf"^{package}==\S+ \\\n\s+--hash=sha256:", lock, re.M)
