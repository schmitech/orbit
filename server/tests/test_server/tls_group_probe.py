"""Report which TLS 1.3 key-exchange group ORBIT's TLS settings negotiate.

Completes a handshake in memory and reads the group from the ServerHello,
because Python 3.12's ssl module doesn't expose it. Run it in its own
process: OpenSSL reads OPENSSL_CONF once, at startup.

Check a built image, using that image's own OpenSSL and configuration:

    docker run --rm -i --entrypoint python IMAGE - \
        --server-source /orbit/server/inference_server.py < server/tests/test_server/tls_group_probe.py
"""

import argparse
import ast
import datetime
import json
import ssl
import tempfile
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

KEY_SHARE_EXTENSION = 0x33


def read_tls_ciphers(source: Path) -> str:
    """Read TLS_CIPHERS without importing the server and its dependencies."""
    for node in ast.parse(source.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "TLS_CIPHERS":
            return ast.literal_eval(node.value)
    raise LookupError(f"TLS_CIPHERS not found in {source}")


def write_throwaway_cert(path: Path) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(hours=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        + cert.public_bytes(serialization.Encoding.PEM)
    )


def server_hello_group(data: bytes) -> int:
    """Return the key_share group from the ServerHello that starts data."""
    pos = 5 + 4 + 2 + 32  # record header, handshake header, version, random
    pos += 1 + data[pos]  # session id
    pos += 3  # cipher suite, compression method
    end = pos + 2 + int.from_bytes(data[pos:pos + 2], "big")
    pos += 2
    while pos < end:
        extension = int.from_bytes(data[pos:pos + 2], "big")
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        if extension == KEY_SHARE_EXTENSION:
            return int.from_bytes(data[pos + 4:pos + 6], "big")
        pos += 4 + length
    raise LookupError("ServerHello has no key_share extension")


def negotiate(ciphers: str | None, client_curve: str | None) -> dict:
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with tempfile.TemporaryDirectory() as tmp:
        pem = Path(tmp) / "server.pem"
        write_throwaway_cert(pem)
        server_ctx.load_cert_chain(pem)
    if ciphers:
        server_ctx.set_ciphers(ciphers)

    client_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client_ctx.check_hostname = False
    client_ctx.verify_mode = ssl.CERT_NONE  # in-memory peer with a throwaway cert
    client_ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    if client_curve:
        client_ctx.set_ecdh_curve(client_curve)

    to_server, to_client = ssl.MemoryBIO(), ssl.MemoryBIO()
    client = client_ctx.wrap_bio(to_client, to_server)
    server = server_ctx.wrap_bio(to_server, to_client, server_side=True)

    def step(peer: ssl.SSLObject) -> None:
        try:
            peer.do_handshake()
        except ssl.SSLWantReadError:
            pass

    step(client)
    step(server)
    reply = to_client.read()
    group = server_hello_group(reply)
    to_client.write(reply)
    for _ in range(2):  # the second round covers a HelloRetryRequest
        step(client)
        step(server)
    client.do_handshake()  # raises if either side did not finish
    server.do_handshake()
    return {"openssl": ssl.OPENSSL_VERSION, "version": client.version(), "group": f"0x{group:04X}"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--server-source", type=Path, help="path to inference_server.py")
    parser.add_argument("--stock-ciphers", action="store_true", help="ignore ORBIT's TLS_CIPHERS")
    parser.add_argument("--client-curve", help="limit the client to one classical curve")
    args = parser.parse_args()

    tls_ciphers = None
    if not args.stock_ciphers:
        tls_ciphers = read_tls_ciphers(args.server_source or Path(__file__).parents[2] / "inference_server.py")
    print(json.dumps(negotiate(tls_ciphers, args.client_curve)))
