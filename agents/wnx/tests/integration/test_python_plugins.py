#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""The agent's Python plugins, run by the interpreter that python-3.cab ships."""

import base64
import hashlib
import json
import re
import socket
from pathlib import Path

from .utils import http_server, run_python


def test_cab_python_is_the_pinned_version(
    cab_python: Path, repo_root: Path, tmp_path: Path
) -> None:
    (pinned,) = re.findall(
        r"(?m)^PYTHON_VERSION_WINDOWS := (.+)$", (repo_root / "defines.make").read_text()
    )

    result = run_python(
        cab_python, ["-c", "import platform; print(platform.python_version())"], conf_dir=tmp_path
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == pinned


def test_cab_python_openssl_is_at_least_3_5_10(cab_python: Path, tmp_path: Path) -> None:
    result = run_python(
        cab_python, ["-c", "import ssl; print(ssl.OPENSSL_VERSION.split()[1])"], conf_dir=tmp_path
    )

    assert result.returncode == 0, result.stderr
    assert tuple(int(part) for part in result.stdout.strip().split(".")) >= (3, 5, 10)


def test_cab_cryptography_uses_the_python_openssl(cab_python: Path, tmp_path: Path) -> None:
    result = run_python(
        cab_python,
        [
            "-c",
            "from cryptography.hazmat.backends.openssl import backend; import ssl;"
            " print(backend.openssl_version_text()); print(ssl.OPENSSL_VERSION)",
        ],
        conf_dir=tmp_path,
    )

    assert result.returncode == 0, result.stderr
    cryptography_openssl, python_openssl = result.stdout.splitlines()
    assert cryptography_openssl == python_openssl


def test_logwatch_reports_a_matching_line(
    cab_python: Path, repo_root: Path, tmp_path: Path
) -> None:
    logfile = tmp_path / "app.log"
    logfile.write_text("an error occurred\n")
    (tmp_path / "logwatch.cfg").write_text(f'"{logfile.as_posix()}" fromstart=true\n C error\n')

    result = run_python(
        cab_python, [repo_root / "agents/plugins/mk_logwatch.py"], conf_dir=tmp_path
    )

    assert result.returncode == 0, result.stderr
    assert "C an error occurred" in result.stdout.splitlines()


def test_jolokia_reports_the_server_product(
    cab_python: Path, repo_root: Path, tmp_path: Path
) -> None:
    with http_server(
        lambda request: (
            {
                "status": 200,
                "value": {"agent": "1.7.2", "info": {"product": "tomcat", "version": "9.0.98"}},
            }
            if json.loads(request)["type"] == "version"
            else {"status": 404, "error": "not found"}
        )
    ) as port:
        (tmp_path / "jolokia.cfg").write_text(
            f'server = "127.0.0.1"\nport = {port}\ninstance = "test"\nmode = None\ntimeout = 5.0\n'
        )

        result = run_python(
            cab_python, [repo_root / "agents/plugins/mk_jolokia.py"], conf_dir=tmp_path
        )

    assert result.returncode == 0, result.stderr
    assert "test\x00tomcat\x009.0.98\x001.7.2" in result.stdout.splitlines()


def test_jolokia_https_trusts_cas_beyond_certifi(
    cab_python: Path, repo_root: Path, tmp_path: Path
) -> None:
    # create_default_context() reads SSL_CERT_FILE; only TrustStoreAdapter uses that context.
    (tmp_path / "ca.pem").write_text(
        """\
-----BEGIN CERTIFICATE-----
MIIBiDCCAS6gAwIBAgIBATAKBggqhkjOPQQDAjAaMRgwFgYDVQQDDA9Kb2xva2lh
IHRlc3QgQ0EwIBcNMjYxMTI3MTQxMTE0WhgPMjEyNjExMDMxNDExMTRaMBoxGDAW
BgNVBAMMD0pvbG9raWEgdGVzdCBDQTBZMBMGByqGSM49AgEGCCqGSM49AwEHA0IA
BJl6Piod/hzNQVTWP2tOtqDP8efQOD8XGMyixJ6k4vBecsq+nCKZUW1IQDMLTl1G
1pLu+kqB9OdBbH+gMY94ZZCjYzBhMB8GA1UdIwQYMBaAFEsPgijR1z9iXse6fj2/
9Wfds39HMA8GA1UdEwEB/wQFMAMBAf8wDgYDVR0PAQH/BAQDAgIEMB0GA1UdDgQW
BBRLD4Io0dc/Yl7Hun49v/Vn3bN/RzAKBggqhkjOPQQDAgNIADBFAiBu8pPD7eKO
y5gxDTRLYxPJwcL/RHaoO4W0YCDl2yMMfwIhALw4FO/ZeyV1XwyBBBht5Fpvgckg
DO/rco8xEEzL8eqU
-----END CERTIFICATE-----
"""
    )
    (tmp_path / "server.pem").write_text(
        """\
-----BEGIN CERTIFICATE-----
MIIBlTCCATugAwIBAgIBAjAKBggqhkjOPQQDAjAaMRgwFgYDVQQDDA9Kb2xva2lh
IHRlc3QgQ0EwIBcNMjYxMTI3MTQxMTE0WhgPMjEyNjExMDMxNDExMTRaMBQxEjAQ
BgNVBAMMCTEyNy4wLjAuMTBZMBMGByqGSM49AgEGCCqGSM49AwEHA0IABC5wiCIR
4C1YP4o0cOXQk4YOGFMjsDZN1PIQaNL4OTqbLJnPxk2uMAA8H8WI2h672wiRexDb
RBnkVs4WXJL8K5qjdjB0MAwGA1UdEwEB/wQCMAAwDwYDVR0RBAgwBocEfwAAATAT
BgNVHSUEDDAKBggrBgEFBQcDATAdBgNVHQ4EFgQUm+HKkolcGboiBhXOJ1n0e9ef
CZAwHwYDVR0jBBgwFoAUSw+CKNHXP2Jex7p+Pb/1Z92zf0cwCgYIKoZIzj0EAwID
SAAwRQIgc2O7m5vyb+S4b5jTFu4YriEw26uO1RoMGKVBWYwZL/MCIQDMOpElYn0u
X6PTTWA7vaGj10y3Phz2hfcZM9ebYYF2cg==
-----END CERTIFICATE-----
-----BEGIN PRIVATE KEY-----
MIGHAgEAMBMGByqGSM49AgEGCCqGSM49AwEHBG0wawIBAQQgg1TG5ADEGm2nvaGd
70NVyc6r0DKKru5TZWw/ypoEPPWhRANCAAQucIgiEeAtWD+KNHDl0JOGDhhTI7A2
TdTyEGjS+Dk6myyZz8ZNrjAAPB/FiNoeu9sIkXsQ20QZ5FbOFlyS/Cua
-----END PRIVATE KEY-----
"""
    )
    with http_server(
        lambda request: (
            {
                "status": 200,
                "value": {"agent": "1.7.2", "info": {"product": "tomcat", "version": "9.0.98"}},
            }
            if json.loads(request)["type"] == "version"
            else {"status": 404, "error": "not found"}
        ),
        certfile=tmp_path / "server.pem",
    ) as port:
        (tmp_path / "jolokia.cfg").write_text(
            'server = "127.0.0.1"\n'
            f"port = {port}\n"
            'protocol = "https"\n'
            "verify = True\n"
            'instance = "test"\n'
            "mode = None\n"
            "timeout = 5.0\n"
        )

        result = run_python(
            cab_python,
            [repo_root / "agents/plugins/mk_jolokia.py"],
            conf_dir=tmp_path,
            extra_env={"SSL_CERT_FILE": str(tmp_path / "ca.pem")},
        )

    assert "test\x00tomcat\x009.0.98\x001.7.2" in result.stdout.splitlines(), result.stderr


def test_requests_supports_socks_proxies(cab_python: Path, tmp_path: Path) -> None:
    # Without PySocks, requests raises InvalidSchema instead of trying the proxy.
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]

    result = run_python(
        cab_python,
        [
            "-c",
            (
                "import requests\n"
                "try:\n"
                f"    requests.get('http://127.0.0.1/', proxies={{'http': 'socks5://127.0.0.1:{port}'}}, timeout=5)\n"
                "except requests.exceptions.ConnectionError:\n"
                "    print('refused')\n"
            ),
        ],
        conf_dir=tmp_path,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == "refused\n"


def test_jolokia_authenticates_with_basic_auth(
    cab_python: Path, repo_root: Path, tmp_path: Path
) -> None:
    with http_server(
        lambda request: (
            {
                "status": 200,
                "value": {"agent": "1.7.2", "info": {"product": "tomcat", "version": "9.0.98"}},
            }
            if json.loads(request)["type"] == "version"
            else {"status": 404, "error": "not found"}
        ),
        authorize=lambda header: (
            None
            if header == "Basic " + base64.b64encode(b"monitoring:secret").decode()
            else 'Basic realm="jolokia"'
        ),
    ) as port:
        (tmp_path / "jolokia.cfg").write_text(
            'server = "127.0.0.1"\n'
            f"port = {port}\n"
            'protocol = "http"\n'
            'instance = "test"\n'
            'mode = "basic"\n'
            'user = "monitoring"\n'
            'password = "secret"\n'
            "timeout = 5.0\n"
        )

        result = run_python(
            cab_python, [repo_root / "agents/plugins/mk_jolokia.py"], conf_dir=tmp_path
        )

    assert result.returncode == 0, result.stderr
    assert "test\x00tomcat\x009.0.98\x001.7.2" in result.stdout.splitlines(), result.stderr


def test_jolokia_authenticates_with_digest_auth(
    cab_python: Path, repo_root: Path, tmp_path: Path
) -> None:
    def authorize(header: str | None) -> str | None:
        challenge = 'Digest realm="jolokia", nonce="0123456789abcdef", qop="auth"'
        if header is None or not header.startswith("Digest "):
            return challenge
        fields = {key: value for key, _, value in re.findall(r'(\w+)=("?)([^",]*)\2', header)}
        ha1 = hashlib.md5(b"monitoring:jolokia:secret", usedforsecurity=False).hexdigest()
        ha2 = hashlib.md5(f"POST:{fields['uri']}".encode(), usedforsecurity=False).hexdigest()
        response = hashlib.md5(
            f"{ha1}:0123456789abcdef:{fields['nc']}:{fields['cnonce']}:auth:{ha2}".encode(),
            usedforsecurity=False,
        ).hexdigest()
        return None if fields["response"] == response else challenge

    with http_server(
        lambda request: (
            {
                "status": 200,
                "value": {"agent": "1.7.2", "info": {"product": "tomcat", "version": "9.0.98"}},
            }
            if json.loads(request)["type"] == "version"
            else {"status": 404, "error": "not found"}
        ),
        authorize=authorize,
    ) as port:
        (tmp_path / "jolokia.cfg").write_text(
            'server = "127.0.0.1"\n'
            f"port = {port}\n"
            'protocol = "http"\n'
            'instance = "test"\n'
            'mode = "digest"\n'
            'user = "monitoring"\n'
            'password = "secret"\n'
            "timeout = 5.0\n"
        )

        result = run_python(
            cab_python, [repo_root / "agents/plugins/mk_jolokia.py"], conf_dir=tmp_path
        )

    assert result.returncode == 0, result.stderr
    assert "test\x00tomcat\x009.0.98\x001.7.2" in result.stdout.splitlines(), result.stderr


def test_postgres_prints_its_usage(cab_python: Path, repo_root: Path, tmp_path: Path) -> None:
    result = run_python(
        cab_python, [repo_root / "agents/plugins/mk_postgres.py", "--help"], conf_dir=tmp_path
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("Usage:")


def test_requests_loads_its_ca_bundle(cab_python: Path, tmp_path: Path) -> None:
    result = run_python(
        cab_python,
        [
            "-c",
            "import requests.certs, ssl;"
            " print(ssl.create_default_context(cafile=requests.certs.where())"
            ".cert_store_stats()['x509_ca'])",
        ],
        conf_dir=tmp_path,
    )

    assert result.returncode == 0, result.stderr
    assert int(result.stdout) > 0


def test_venv_pip_is_at_least_26_3(cab_python: Path, tmp_path: Path) -> None:
    # Older pips vendor vulnerable urllib3 and msgpack versions.
    result = run_python(cab_python, ["-m", "pip", "--version"], conf_dir=tmp_path)

    assert result.returncode == 0, result.stderr
    assert [int(part) for part in result.stdout.split()[1].split(".")[:2]] >= [26, 3]
