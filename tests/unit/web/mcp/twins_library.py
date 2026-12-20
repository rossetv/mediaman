"""The web twin of each library tool, by tool name."""

TWINS: dict[str, str] = {
    "watch_library": "GET /api/watch/library/{kind}/row",
    "library_list": "GET /api/library",
    "keep": "POST /api/media/{media_id}/keep",
    "delete": "POST /api/media/{media_id}/delete",
    "fresh_copy": "POST /api/media/redownload",
}
