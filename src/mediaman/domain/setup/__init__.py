"""First-time setup: who may create the first account, the setup code, how far setup got, and
bringing a library in from Plex.

Allowed dependencies: ``mediaman.shared``, ``mediaman.platform``,
``mediaman.domain.mail``, ``mediaman.platform.rate_limit``, and for ``adopt_run`` only,
``mediaman.domain.engine`` and the Plex client's types. ``adopt_run`` may import
``mediaman.domain.library.scanner`` and ``mediaman.domain.eviction`` inside a function only:
they are heavy, and only a first run with nothing scanned needs them.

Forbidden patterns: do not import from ``mediaman.web``; do not import ``mediaman.domain.engine``
from any module here but ``adopt_run``, which the web layer itself imports only when it is used,
so an app with the engine off loads no engine code.
"""
