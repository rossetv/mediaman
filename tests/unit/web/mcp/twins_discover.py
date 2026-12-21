"""The web twin of each discover tool, by tool name."""

TWINS: dict[str, str] = {
    "search": "GET /api/search",
    "discover": "GET /api/search/discover",
    "title_detail": "GET /api/search/detail/{media_type}/{tmdb_id}",
    "my_taste": "GET /api/account/taste/portrait",
    "my_recommendations": "GET /api/watch/recommended",
    "history": "GET /api/history",
}
