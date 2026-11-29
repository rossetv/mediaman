"""Focused ASGI/HTTP middleware modules used by the FastAPI app.

Each sub-module owns a single, narrowly-scoped middleware class plus its
direct helpers. The orchestrator that wires them together lives in
`mediaman.web` so the app factory has a single import target.

Every middleware here is pure ASGI, never Starlette's ``BaseHTTPMiddleware``: that one
runs the app on a task of its own and ends a streamed body cleanly where the app broke it
off, so a player would take a segment cut short for the whole of it.
"""

from __future__ import annotations
