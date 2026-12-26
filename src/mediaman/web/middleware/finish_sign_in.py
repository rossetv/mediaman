"""Hold a sign-in that still has a step to finish to the pages that finish it."""

from __future__ import annotations

from starlette.requests import Request
from starlette.responses import Response

from mediaman.web.middleware._asgi import AnswerFirstMiddleware


class FinishSignInMiddleware(AnswerFirstMiddleware):
    """Lets every request through."""

    async def answer(self, request: Request) -> Response | None:
        return None
