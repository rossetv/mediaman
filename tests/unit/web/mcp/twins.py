"""Every tool's web twin, gathered from one file per tool module.

A tool task adds its rows to the file of its own module, ``twins_<module>.py``: the tool's
name, and the web route that does the same thing as ``"<METHOD> <path template>"``.
"""

from __future__ import annotations

from tests.unit.web.mcp import twins_discover, twins_downloads, twins_library, twins_tv

TWINS: dict[str, str] = {
    **twins_discover.TWINS,
    **twins_downloads.TWINS,
    **twins_library.TWINS,
    **twins_tv.TWINS,
}
