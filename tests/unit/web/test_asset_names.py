"""Every asset a template names by a literal is one the app can give a digest."""

from __future__ import annotations

import re
from pathlib import Path

import mediaman.web
from mediaman.web.bundles import BUNDLES

_WEB = Path(mediaman.web.__file__).parent


def test_every_asset_a_template_names_exists() -> None:
    named = {
        name
        for template in (_WEB / "templates").rglob("*.html")
        for name in re.findall(r"""asset_v\(\s*['"]([^'"]+)['"]""", template.read_text())
    }
    assert named
    known = {f"bundle/{bundle}" for bundle in BUNDLES}
    assert sorted(n for n in named if n not in known and not (_WEB / "static" / n).is_file()) == []
