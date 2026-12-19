"""Pure functions, stdlib only, never imports from other parts of mediaman/.

Anything in here is safe to import from anywhere in the application —
routes, domain packages, background tasks, tests.  Modules in this package must
keep to three rules:

1. **No I/O.** No network calls, no file-system reads, no database queries,
   no subprocess invocations.
2. **No mediaman imports.** ``from mediaman.shared import …`` is the only
   intra-package import ever permitted.  Cross-imports from
   ``mediaman.domain``, ``mediaman.web``, etc. are forbidden.
3. **No shared mutable state.**  Module-level singletons are fine only when
   they are effectively constant (compiled regexes, frozen sets, etc.).

The practical consequence is that you can ``import mediaman.shared.anything``
at the top of any file without worrying about circular imports, missing
config, or slow start-up side-effects.
"""

from __future__ import annotations
