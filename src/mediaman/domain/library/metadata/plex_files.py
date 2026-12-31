"""Which of an item's versions has its file, as Plex's metadata tells it."""

from __future__ import annotations

from xml.etree.ElementTree import Element


def there(node: Element) -> tuple[int, Element] | None:
    """The index and node of the first ``Media`` of *node* whose files are there, else of the
    first; None without any. Plex says which are there only when asked with ``checkFiles=1``."""
    versions = node.findall("Media")
    if not versions:
        return None
    for index, media in enumerate(versions):
        parts = media.findall("Part")
        if all(p.get("exists") != "0" and p.get("accessible") != "0" for p in parts):
            return index, media
    return 0, versions[0]
