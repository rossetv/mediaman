"""The Anthropic and MCP libraries cost tens of megabytes; they load when first used, not at import."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import mediaman

_SRC = Path(mediaman.__file__).parent.parent

_PROBE = """
import sys
import mediaman.domain.ai.call
import mediaman.web.models.settings
from fastapi import FastAPI
from mediaman.web.mcp import server

server.mount(FastAPI())
print(sorted(m for m in ("anthropic", "mcp") if m in sys.modules))
"""


def test_importing_the_settings_model_and_mounting_mcp_loads_neither_library() -> None:
    out = subprocess.run(
        [sys.executable, "-c", _PROBE],
        cwd=_SRC,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert out.strip() == "[]"
