"""Entity decoding of release names."""

from __future__ import annotations

from mediaman.domain.engine.release.entities import unescape_entities


def test_three_layers_of_encoding_are_decoded():
    assert unescape_entities("a&amp;amp;amp;b") == "a&b"


def test_a_fourth_layer_is_left_alone():
    assert unescape_entities("a&amp;amp;amp;amp;b") == "a&amp;b"
