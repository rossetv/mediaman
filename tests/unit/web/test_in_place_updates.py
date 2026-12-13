"""Pages update in place: All titles never reloads, and what comes and goes moves nothing else."""

from __future__ import annotations

import re
from pathlib import Path

_WEB = Path(__file__).resolve().parents[3] / "src/mediaman/web"
_JS = _WEB / "static/js"


def test_the_scripts_of_all_titles_never_reload():
    for name in ("library.js", "admin.js"):
        src = (_JS / "watch" / name).read_text(encoding="utf-8")
        assert "location.reload" not in src, name


_CSS = _WEB / "static/css"


def _blocks(name: str, selector: str) -> list[str]:
    """Every declaration block whose selector list contains `selector`."""
    css = re.sub(r"/\*.*?\*/", "", (_CSS / name).read_text(encoding="utf-8"), flags=re.S)
    return [
        m.group(2)
        for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css)
        if selector in [part.strip() for part in m.group(1).split(",")]
    ]


class TestRuleLineAndToastPlacement:
    def test_the_rule_line_takes_the_room_that_is_left_so_it_cannot_move_the_settings_button(self):
        rule = " ".join(_blocks("_watch_space.css", ".space__rule"))
        assert "flex: 1" in rule and "min-width: 0" in rule
        assert "flex: none" in " ".join(_blocks("_watch_space.css", ".space__settings"))

    def test_desktop_toasts_sit_at_the_bottom_clear_of_page_header_controls(self):
        css = (_CSS / "_ui_feedback.css").read_text(encoding="utf-8")
        desktop = css[css.index("@media (min-width: 700px)") :]
        desktop = desktop[: desktop.index("/* Mobile")]
        assert "top: auto" in desktop
        assert "bottom: max(var(--toast-bottom), env(safe-area-inset-bottom, 0px))" in desktop


class TestAbandonDialogCss:
    def test_abandon_dialog_stacks_its_buttons_full_width_on_phones_the_danger_on_top(self):
        css = re.sub(r"/\*.*?\*/", "", (_CSS / "_dl.css").read_text(encoding="utf-8"), flags=re.S)
        phone = css[css.index("@media (max-width: 699.98px)") :]
        assert re.search(r"\.abandon-modal-actions \{ flex-direction: column-reverse; \}", phone)
        assert re.search(
            r"\.abandon-modal-actions \.btn \{[^}]*width: 100%[^}]*min-height: 44px", phone
        )
        assert re.search(r"\.abandon-modal-body h2 \{ font-size: 18px; \}", phone)
