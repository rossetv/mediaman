"""The web twin of each tv tool, by tool name."""

TWINS: dict[str, str] = {
    "my_tvs": "GET /api/tvs",
    "play_on_tv": "POST /api/tvs/{tv_id}/play",
    "tv_control": "POST /api/tvs/{tv_id}/commands",
}
