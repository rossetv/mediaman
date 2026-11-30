"""The files under static/ a page loads, its bundles opened."""

from __future__ import annotations

import re

from mediaman.web.bundles import BUNDLES

_ASSET = re.compile(r'<(?:link rel="stylesheet" href|script src)="/static/([^"?]+)')


def loaded_files(html: str) -> list[str]:
    """Every file under static/ *html* loads, in order, a bundle as the files it joins."""
    files: list[str] = []
    for path in _ASSET.findall(html):
        files += BUNDLES.get(path.removeprefix("bundle/"), (path,))
    return files
