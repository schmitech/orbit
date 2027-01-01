"""ORBIT's TLS settings must not prevent hybrid post-quantum key exchange.

Every handshake runs in a subprocess with its own OpenSSL config, so the
machine's openssl.cnf and OpenSSL's changing defaults don't affect the result.
"""

import json
import logging
import os
import ssl
import subprocess
import sys
from pathlib import Path

import pytest
from inference_server import InferenceServer
from tls_group_probe import write_throwaway_cert

PROBE = Path(__file__).with_name("tls_group_probe.py")
X25519MLKEM768 = "0x11EC"
X25519 = "0x001D"
SECP256R1 = "0x0017"


def run_probe(tmp_path, groups, *args):
    conf = tmp_path / "openssl.cnf"
    conf.write_text(
        "openssl_conf = init\n[init]\nssl_conf = ssl\n[ssl]\nsystem_default = tls\n"
        f"[tls]\nGroups = {groups}\n"
    )
    return subprocess.run(
        [sys.executable, str(PROBE), *args],
        env={**os.environ, "OPENSSL_CONF": str(conf)},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def negotiated_group(tmp_path, groups, *args):
    result = run_probe(tmp_path, groups, *args)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)["group"]


@pytest.fixture
def hybrid_runtime(tmp_path):
    """Skip if this OpenSSL can't do hybrid key exchange even without ORBIT's settings."""
    result = run_probe(tmp_path, "X25519MLKEM768", "--stock-ciphers")
    if result.returncode == 0 and json.loads(result.stdout)["group"] == X25519MLKEM768:
        return
    reason = f"{ssl.OPENSSL_VERSION} can't negotiate X25519MLKEM768: {result.stderr.strip()[-300:]}"
    if os.environ.get("ORBIT_REQUIRE_PQC_TEST") == "1":
        pytest.fail(reason)
    pytest.skip(reason)


def test_orbit_settings_allow_hybrid_key_exchange(hybrid_runtime, tmp_path):
    assert negotiated_group(tmp_path, "X25519MLKEM768:X25519") == X25519MLKEM768


def test_openssl_config_decides_the_group(tmp_path):
    assert negotiated_group(tmp_path, "X25519") == X25519


def test_classical_client_still_connects(hybrid_runtime, tmp_path):
    group = negotiated_group(tmp_path, "X25519MLKEM768:X25519:P-256", "--client-curve", "prime256v1")
    assert group == SECP256R1


@pytest.mark.parametrize(
    "version_info, expected",
    [
        ((3, 5, 0, 0, 0), "not verified at startup"),
        ((3, 4, 9, 0, 0), "normally not available before OpenSSL 3.5"),
    ],
)
def test_startup_reports_the_tls_runtime(tmp_path, monkeypatch, caplog, version_info, expected):
    pem = tmp_path / "server.pem"
    write_throwaway_cert(pem)
    monkeypatch.setattr(ssl, "OPENSSL_VERSION_INFO", version_info)

    with caplog.at_level(logging.INFO, logger="inference_server"):
        InferenceServer._validate_ssl_config(None, {"cert_file": str(pem), "key_file": str(pem)})

    messages = [r for r in caplog.records if r.getMessage().startswith("TLS runtime:")]
    assert len(messages) == 1
    assert messages[0].levelno == logging.INFO
    assert ssl.OPENSSL_VERSION in messages[0].getMessage()
    assert expected in messages[0].getMessage()
