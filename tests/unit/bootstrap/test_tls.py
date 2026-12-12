"""Tests for mediaman.bootstrap.tls.

The version tuple is always passed in or patched, so the tests do not depend
on the OpenSSL of the machine running them.
"""

from __future__ import annotations

import logging

import pytest

from mediaman.bootstrap import tls
from mediaman.bootstrap.tls import log_openssl_version, openssl_report


class TestOpensslReport:
    @pytest.mark.parametrize(
        "version_info",
        [(3, 5, 0, 0, 0), (3, 5, 0, 7, 0), (3, 6, 0, 0, 0), (4, 0, 0, 0, 0)],
    )
    def test_post_quantum_capable_is_info(self, version_info):
        level, message = openssl_report(version_info, "OpenSSL 3.5.7 9 Jun 2026")

        assert level == logging.INFO
        assert message == "Outbound TLS uses OpenSSL 3.5.7 9 Jun 2026"

    @pytest.mark.parametrize(
        ("version_info", "version"),
        [
            ((3, 4, 0, 1, 0), "OpenSSL 3.4.1 11 Feb 2025"),
            ((3, 0, 0, 13, 0), "OpenSSL 3.0.13 30 Jan 2024"),
            ((1, 1, 1, 23, 15), "OpenSSL 1.1.1w  11 Sep 2023"),
        ],
    )
    def test_older_is_a_warning(self, version_info, version):
        level, message = openssl_report(version_info, version)

        assert level == logging.WARNING
        assert message.startswith(f"Outbound TLS uses {version},")
        assert "post-quantum" in message

    def test_libressl_is_a_warning(self):
        # LibreSSL reports 0x20000000 whatever its release, which CPython reads as 2.0.0.
        level, message = openssl_report((2, 0, 0, 0, 0), "LibreSSL 3.9.2")

        assert level == logging.WARNING
        assert message.startswith("Outbound TLS uses LibreSSL 3.9.2,")


class TestLogOpensslVersion:
    def test_logs_one_info_line_on_a_new_openssl(self, monkeypatch, caplog):
        monkeypatch.setattr(tls.ssl, "OPENSSL_VERSION_INFO", (3, 5, 0, 7, 0))
        monkeypatch.setattr(tls.ssl, "OPENSSL_VERSION", "OpenSSL 3.5.7 9 Jun 2026")

        with caplog.at_level(logging.INFO, logger="mediaman.bootstrap.tls"):
            log_openssl_version()

        assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
            (logging.INFO, "Outbound TLS uses OpenSSL 3.5.7 9 Jun 2026")
        ]

    def test_logs_one_warning_on_an_old_openssl(self, monkeypatch, caplog):
        monkeypatch.setattr(tls.ssl, "OPENSSL_VERSION_INFO", (3, 0, 0, 13, 0))
        monkeypatch.setattr(tls.ssl, "OPENSSL_VERSION", "OpenSSL 3.0.13 30 Jan 2024")

        with caplog.at_level(logging.INFO, logger="mediaman.bootstrap.tls"):
            log_openssl_version()

        assert len(caplog.records) == 1
        assert caplog.records[0].levelno == logging.WARNING
        assert "older than OpenSSL 3.5" in caplog.records[0].getMessage()
