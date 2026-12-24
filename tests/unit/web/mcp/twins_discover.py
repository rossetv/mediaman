"""The web twin of each discover tool, by tool name."""

TWINS: dict[str, str] = {
    "search": "GET /search",
    "discover": "GET /search",
    "title_detail": "GET /search",
    "my_taste": "GET /api/account/taste/portrait",
    "my_recommendations": "GET /api/watch/recommended",
    "history": "GET /api/history",
}
