"""Email — the provider clients, newsletter rendering, recipient management, and dispatch.

Modules: ``provider`` (which provider sends, and its client built from the
settings), ``mailgun``, ``ses`` (Amazon SES v2, signed by ``sigv4``) and
``smtp`` (the clients), ``sending`` (what they share), ``links`` (what every
mail to a person ends with), and ``newsletter``
(HTML rendering, per-recipient token minting, and bulk dispatch). The
unsubscribe-token flow is threaded through from ``mediaman.platform.crypto`` so PII
never appears in server logs or query strings.

Allowed dependencies: ``mediaman.platform.http``, ``mediaman.platform.crypto``,
``mediaman.platform.db``; may use Jinja2 templates located in
``domain/mail/templates`` and ``domain/mail/newsletter/templates``.

Forbidden patterns: do not import from ``mediaman.web`` — mail dispatch runs as
a background step inside the scanner pipeline.
"""

from __future__ import annotations
