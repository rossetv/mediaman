"""The AI behind recommendations and search, from OpenAI or Anthropic.

Modules: ``call`` (``ask``, the one entry point, which reads ``ai_provider`` and hands the
call to that provider), ``claude`` (the Anthropic adapter, on the official ``anthropic``
SDK), ``models`` (the models each provider offers, with their prices) and ``usage`` (the
tokens and estimated cost of each call, logged). The OpenAI adapter is
``mediaman.domain.ai.client``.

Nothing is imported here: ``mediaman.domain.ai.client`` reads ``models``, and ``call``
reads ``mediaman.domain.ai.client``, so importing ``call`` from this package would
import it in a circle.
"""

from __future__ import annotations
