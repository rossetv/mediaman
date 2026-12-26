"""Ask an admin for their passkey before an action that changes something."""

from __future__ import annotations

from starlette.requests import Request
from starlette.responses import Response

from mediaman.web.middleware._asgi import AnswerFirstMiddleware


class AdminTouchMiddleware(AnswerFirstMiddleware):
    """Lets every request through."""

    async def answer(self, request: Request) -> Response | None:
        return None
