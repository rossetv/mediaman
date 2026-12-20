"""The web twin of each downloads tool, by tool name."""

TWINS: dict[str, str] = {
    "request": "POST /api/search/download",
    "queue": "GET /api/downloads",
    "coming_up": "GET /api/downloads/coming-up",
    "cancel_download": "POST /api/downloads/{dl_id}/abandon",
    "retry_download": "POST /api/downloads/{dl_id}/try-again",
}
