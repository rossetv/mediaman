"""The Disk space pane's own markup."""

from __future__ import annotations

import re
from pathlib import Path

TEMPLATE = (Path(__file__).parents[3] / "src/mediaman/web/templates/panes/_p_disk.html").read_text(
    encoding="utf-8"
)


def test_the_space_to_keep_free_waits_for_its_save_and_both_rest_with_the_server_silent() -> None:
    (form,) = re.findall(r"<form[^>]*data-dk=\"keep\".*?</form>", TEMPLATE, flags=re.S)
    (save,) = re.findall(r"<button[^>]*>", form)
    (field,) = re.findall(r"<input[^>]*>", form)

    assert 'type="submit"' in save and "hidden" in save
    assert "data-changes" in save
    assert "data-changes" in field
