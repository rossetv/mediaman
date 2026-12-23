"""Plain-text rendering of an HTML mail, for the text/plain part of a message."""

from __future__ import annotations

import re
from html.parser import HTMLParser

_BLOCK_TAGS = frozenset(
    {"p", "div", "br", "tr", "td", "th", "table", "h1", "h2", "h3", "li", "ul", "ol"}
)
#: A blank line goes before each of these, so that the mail's parts stand apart as they are drawn.
_PARTED_TAGS = frozenset({"h1", "h2", "td"})
#: The classes _mail_base.html gives a button's cell, which stays with the words above it, and its
#: link, which has a blank line after it.
_BUTTON_CELL = "bc"
_BUTTON_LINKS = frozenset({"bt", "sb"})
#: Stands for a blank line until the text is whole; taken out of the mail itself first.
_BLANK = "\0"
_SKIPPED_TAGS = frozenset({"style", "script", "head", "title"})
# They have no end tag, so nothing can be hidden inside one.
_VOID_TAGS = frozenset({"br", "hr", "img", "input", "wbr"})


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_depth = 0
        # The tag of the aria-hidden element being read, and how many of that tag are open.
        self._hidden_tag = ""
        self._hidden_depth = 0
        # Open links as (href, its label for readers, index in _parts where its text starts,
        # whether it is a button).
        self._links: list[tuple[str, str, int, bool]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._hidden_depth:
            self._hidden_depth += tag == self._hidden_tag
        elif dict(attrs).get("aria-hidden") == "true" and tag not in _VOID_TAGS:
            self._hidden_tag, self._hidden_depth = tag, 1
        elif tag in _SKIPPED_TAGS:
            self._skip_depth += 1
        else:
            given = dict(attrs)
            classes = (given.get("class") or "").split()
            if tag in _PARTED_TAGS and _BUTTON_CELL not in classes:
                self._parts.append(f"\n{_BLANK}\n")
            elif tag in _BLOCK_TAGS:
                self._parts.append("\n")
            elif tag == "a":
                button = not _BUTTON_LINKS.isdisjoint(classes)
                label = given.get("aria-label") or ""
                self._links.append((given.get("href") or "", label, len(self._parts), button))

    def handle_endtag(self, tag: str) -> None:
        if self._hidden_depth:
            self._hidden_depth -= tag == self._hidden_tag
        elif tag in _SKIPPED_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif tag in _BLOCK_TAGS:
            self._parts.append("\n")
        elif tag == "a" and self._links:
            href, named, start, button = self._links.pop()
            if named:
                self._parts[start:] = [named]
            label = " ".join("".join(self._parts[start:]).split())
            if href.startswith(("http://", "https://")) and href != label:
                self._parts.append(f" ({href})")
            if button:
                self._parts.append(f"\n{_BLANK}\n")

    def handle_data(self, data: str) -> None:
        if not (self._skip_depth or self._hidden_depth):
            self._parts.append(data)

    def text(self) -> str:
        lines = (" ".join(line.split()) for line in "".join(self._parts).split("\n"))
        text = "\n".join(line for line in lines if line)
        return re.sub(rf"\n?{_BLANK}(\n{_BLANK})*\n?", "\n\n", text).strip() + "\n"


def html_to_text(html: str) -> str:
    """Return *html* as readable plain text, with each link shown as ``label (url)`` (its
    aria-label, where it has one) and what is aria-hidden left out.
    """
    parser = _TextExtractor()
    parser.feed(html.replace(_BLANK, ""))
    parser.close()
    return parser.text()
