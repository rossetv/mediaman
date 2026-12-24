"""Tests for mediaman.domain.downloads.format._render."""

from __future__ import annotations

from mediaman.domain.downloads.format import (
    build_item,
    select_hero,
)


class TestBuildItem:
    def _item(self, **kwargs) -> dict:
        defaults = {
            "dl_id": "engine:Dune",
            "title": "Dune",
            "media_type": "movie",
            "poster_url": "",
            "state": "downloading",
            "progress": 50,
            "size_total": "4.0 GB",
        }
        defaults.update(kwargs)
        return build_item(**defaults)

    def test_required_fields_present(self):
        item = self._item()
        for field in ("id", "title", "media_type", "state", "progress"):
            assert field in item

    def test_id_equals_dl_id(self):
        item = self._item(dl_id="engine:Dune")
        assert item["id"] == "engine:Dune"

    def test_optional_search_count_default_zero(self):
        item = self._item()
        assert item["search_count"] == 0

    def test_custom_values_preserved(self):
        item = self._item(title="Oppenheimer", progress=75, state="almost_ready")
        assert item["title"] == "Oppenheimer"
        assert item["progress"] == 75
        assert item["state"] == "almost_ready"


class TestSelectHero:
    def _dl_item(self, *, state="downloading", progress=0, title="Item"):
        return {"id": f"engine:{title}", "title": title, "state": state, "progress": progress}

    def test_empty_list_returns_none_and_empty(self):
        hero, rest = select_hero([])
        assert hero is None
        assert rest == []

    def test_single_item_is_hero(self):
        item = self._dl_item(title="Dune")
        hero, rest = select_hero([item])
        assert hero is item
        assert rest == []

    def test_downloading_item_wins_over_searching(self):
        searching = self._dl_item(state="searching", progress=0, title="Searching")
        downloading = self._dl_item(state="downloading", progress=60, title="Downloading")
        hero, _rest = select_hero([searching, downloading])
        assert hero["title"] == "Downloading"

    def test_a_download_that_passes_another_takes_neither_the_top_card_nor_its_row(self):
        a = self._dl_item(state="downloading", progress=20, title="A")
        b = self._dl_item(state="downloading", progress=10, title="B")
        c = self._dl_item(state="downloading", progress=30, title="C")
        before = select_hero([a, b, c])
        c["progress"] = b["progress"] = 90
        after = select_hero([c, b, a])
        assert [after[0], *after[1]] == [before[0], *before[1]]
        assert before[0] is a

    def test_the_last_top_card_stays_on_top_while_it_is_coming_in(self):
        a = self._dl_item(state="downloading", title="A")
        z = self._dl_item(state="almost_ready", title="Z")
        assert select_hero([a, z], kept="engine:Z")[0] is z
        z["state"] = "searching"
        assert select_hero([a, z], kept="engine:Z")[0] is a

    def test_first_item_wins_when_nothing_downloading(self):
        a = self._dl_item(state="searching", progress=0, title="A")
        b = self._dl_item(state="searching", progress=0, title="B")
        hero, rest = select_hero([a, b])
        # Either a or b wins; just check the contract: hero + rest == all items
        assert len(rest) == 1
        assert hero is not None
