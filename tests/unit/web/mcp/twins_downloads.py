"""The web twin of each downloads tool, by tool name."""

TWINS: dict[str, str] = {
    "request": "POST /api/search/download",
    "queue": "GET /api/downloads",
    "coming_up": "GET /api/downloads",
    "cancel_download": "POST /api/downloads/{key}/stop",
    "retry_download": "POST /api/downloads/{key}/another",
}
