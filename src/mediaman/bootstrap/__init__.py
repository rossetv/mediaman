"""Bootstrap sub-modules for the mediaman application.

Re-exports the public bootstrap API so callers can use either form:

.. code-block:: python

    from mediaman.bootstrap import bootstrap_db, bootstrap_crypto, ...
    from mediaman.bootstrap.db import DataDirNotWritableError

All names are re-exported unchanged from their canonical homes:

- mediaman.bootstrap.db — DB open, migrations, ``app.state``
- mediaman.platform.crypto.canary — AES canary, legacy-ciphertext migration
- mediaman.bootstrap.scan_jobs — scheduler start/stop
- mediaman.bootstrap.data_dir — data-dir writability probe
- mediaman.bootstrap.tls — startup log of the OpenSSL outbound TLS runs on
"""

from __future__ import annotations

from mediaman.bootstrap.db import bootstrap_db
from mediaman.bootstrap.scan_jobs import bootstrap_scheduling, shutdown_scheduling
from mediaman.platform.crypto.canary import bootstrap_crypto

__all__ = [
    "bootstrap_crypto",
    "bootstrap_db",
    "bootstrap_scheduling",
    "shutdown_scheduling",
]
