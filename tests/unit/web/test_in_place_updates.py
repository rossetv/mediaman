"""Pages update in place: All titles never reloads, and what comes and goes moves nothing else."""

from __future__ import annotations

from pathlib import Path

_WEB = Path(__file__).resolve().parents[3] / "src/mediaman/web"
_JS = _WEB / "static/js"


def test_the_scripts_of_all_titles_never_reload():
    for name in ("library.js", "admin.js"):
        src = (_JS / "watch" / name).read_text(encoding="utf-8")
        assert "location.reload" not in src, name


_CSS = _WEB / "static/css"


class TestToastPlacement:
    def test_desktop_toasts_sit_at_the_bottom_clear_of_page_header_controls(self):
        css = (_CSS / "_ui_feedback.css").read_text(encoding="utf-8")
        desktop = css[css.index("@media (min-width: 700px)") :]
        desktop = desktop[: desktop.index("/* Mobile")]
        assert "top: auto" in desktop
        assert "bottom: max(var(--toast-bottom), env(safe-area-inset-bottom, 0px))" in desktop
