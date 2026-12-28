"""The rules kept from the former sheets ship in place of those sheets, unchanged."""

from __future__ import annotations

import re

from mediaman.web.bundles import BUNDLES
from tests.unit.web._css import CSS_DIR, Rule, rules

KEPT = "_panel_kept.css"
# The former sheets, in the order a page loaded them.
FORMER = (
    "_settings.css",
    "_settings_pg.css",
    "_settings_pg_panels.css",
    "_settings_ai.css",
    "_settings_ai_options.css",
    "_setup_checklist.css",
    "_profile.css",
    "_history.css",
    "_profile_plex.css",
    "_profile_picture.css",
    "_dl_panel.css",
    "_dl_copies.css",
    "_password.css",
    "_settings_downloading.css",
    "_settings_groups.css",
    "_settings_disks.css",
    "_settings_files.css",
    "_settings_files_lists.css",
    "_settings_downloading_forms.css",
)


def test_the_former_sheets_are_in_no_bundle() -> None:
    bundled = {f.removeprefix("css/") for files in BUNDLES.values() for f in files}
    assert bundled.isdisjoint(FORMER)
    # The top bar's meter is still drawn with this one.
    assert "css/_watch_space.css" in BUNDLES["watch-admin.css"]


def test_every_kept_rule_is_a_former_one_word_for_word_and_in_its_order() -> None:
    # The cascade between rules of one weight rests on the order they stand in.
    former = iter([rule for sheet in FORMER for rule in rules(sheet)])

    def follows(rule: Rule) -> bool:
        return any(rule == other for other in former)

    assert [rule[:2] for rule in rules(KEPT) if not follows(rule)] == []


def test_setup_links_the_former_sheets_it_draws_with_before_the_sheets_that_follow_them() -> None:
    page = (CSS_DIR.parents[1] / "templates" / "setup_list.html").read_text(encoding="utf-8")
    linked = re.findall(r'<link rel="stylesheet" href="/static/(?:css|bundle)/([\w.]+)', page)
    start, end = linked.index("app.css"), linked.index("watch.css")
    assert linked[start + 1 : end] == [
        "_settings.css",
        "_settings_pg.css",
        "_settings_pg_panels.css",
        "_settings_ai.css",
        "_setup_checklist.css",
    ]
