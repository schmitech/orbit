"""Certificate verification for the internal Elasticsearch and Redis connections.

Runs ORBIT's own clients against local TLS servers with generated certificates.
"""

import datetime
import json
import logging
import socketserver
import ssl
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient
from inference_server import InferenceServer
from services.audit import elasticsearch_admin_audit_strategy, elasticsearch_audit_strategy
from services.audit.elasticsearch_admin_audit_strategy import ElasticsearchAdminAuditStrategy
from services.audit.elasticsearch_audit_strategy import ElasticsearchAuditStrategy
from services.cache_backends.redis_provider import RedisCacheProvider
from services.logger_service import LoggerService
from services.service_factory import ServiceFactory
from utils.tls_utils import CertificateConfigurationError

ES = "internal_services.elasticsearch"
REDIS = "internal_services.redis"
VERIFICATION_OFF = "Certificate verification is off"


# --- Certificates and servers -------------------------------------------------

def _write_cert(path, host="localhost", days=(-1, 5)):
    """Write a self-signed certificate and its key. The file also works as its own CA file."""
    now = datetime.datetime.now(datetime.UTC)
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now + datetime.timedelta(days=days[0]))
        .not_valid_after(now + datetime.timedelta(days=days[1]))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        + cert.public_bytes(serialization.Encoding.PEM)
    )
    return str(path)


@pytest.fixture(scope="module")
def certs(tmp_path_factory):
    folder = tmp_path_factory.mktemp("certs")
    malformed = folder / "malformed.pem"
    malformed.write_text("not a certificate")
    return SimpleNamespace(
        good=_write_cert(folder / "good.pem"),
        expired=_write_cert(folder / "expired.pem", days=(-9, -2)),
        other_host=_write_cert(folder / "other.pem", host="other.example"),
        malformed=str(malformed),
        missing=str(folder / "missing.pem"),
        folder=str(folder),
    )


@contextmanager
def _serve(server, cert):
    server.daemon_threads = True
    server.received = []
    if cert:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert)
        server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    server.handle_error = lambda *args: None  # rejected handshakes are expected
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


class _ElasticsearchHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _reply(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.received.append((self.command, self.path, self.headers.get("Authorization")))
        forbidden = self.path == "/" and self.server.no_monitor_privilege
        body = json.dumps({"cluster_name": "test", "acknowledged": True}).encode()
        self.send_response(403 if forbidden else 200)
        self.send_header("X-Elastic-Product", "Elasticsearch")
        self.send_header("Content-Type", "application/vnd.elasticsearch+json;compatible-with=9")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_GET = do_HEAD = do_PUT = do_POST = _reply

    def log_message(self, *args):
        pass


def elasticsearch_server(cert=None, no_monitor_privilege=False):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ElasticsearchHandler)
    server.no_monitor_privilege = no_monitor_privilege
    return _serve(server, cert)


class _RedisHandler(socketserver.StreamRequestHandler):
    def handle(self):
        while line := self.rfile.readline():
            args = []
            for _ in range(int(line[1:])):
                length = int(self.rfile.readline()[1:])
                args.append(self.rfile.read(length + 2)[:-2])
            self.server.received.append(args)
            replies = {
                b"HELLO": b"%2\r\n$6\r\nserver\r\n$5\r\nredis\r\n$5\r\nproto\r\n:3\r\n",
                b"PING": b"+PONG\r\n",
            }
            self.wfile.write(replies.get(args[0].upper(), b"+OK\r\n"))


def redis_server(cert=None):
    return _serve(socketserver.ThreadingTCPServer(("127.0.0.1", 0), _RedisHandler), cert)


# --- ORBIT's clients ----------------------------------------------------------

def es_config(server, scheme="https", audit=True, **tls):
    port = server if isinstance(server, int) else server.server_address[1]
    return {
        "internal_services": {
            "elasticsearch": {"enabled": True, "node": f"{scheme}://localhost:{port}", "index": "orbit", **tls},
            "audit": {
                "enabled": audit,
                "storage_backend": "elasticsearch",
                "admin_events": {"enabled": audit},
            },
        }
    }


def redis_config(server, use_ssl=True, **tls):
    return {
        "internal_services": {
            "cache": {"enabled": True, "provider": "redis", "clear_cache_on_startup": False},
            "redis": {
                "enabled": True, "host": "localhost", "port": server.server_address[1],
                "password": "secret", "use_ssl": use_ssl, **tls,
            },
        }
    }


async def connect_logger(config):
    service = LoggerService(config)
    await service.initialize_elasticsearch()
    connected = service.es_client is not None
    await service.close()
    return connected


async def connect_strategy(strategy_class, config):
    strategy = strategy_class(config)
    await strategy.initialize()
    connected = strategy.is_initialized()
    await strategy.close()
    return connected


async def connect_redis(config):
    RedisCacheProvider.clear_cache()
    provider = RedisCacheProvider(config)
    connected = await provider.initialize()
    if provider.client:
        await provider.client.aclose()
    RedisCacheProvider.clear_cache()
    return connected


CLIENTS = {
    "logger": (elasticsearch_server, es_config, connect_logger, ES),
    "audit": (elasticsearch_server, es_config, lambda c: connect_strategy(ElasticsearchAuditStrategy, c), ES),
    "admin_audit": (
        elasticsearch_server, es_config, lambda c: connect_strategy(ElasticsearchAdminAuditStrategy, c), ES
    ),
    "redis": (redis_server, redis_config, connect_redis, REDIS),
}


@pytest.fixture(autouse=True)
def _environment(monkeypatch, tmp_path):
    monkeypatch.setenv("INTERNAL_SERVICES_ELASTICSEARCH_USERNAME", "elastic")
    monkeypatch.setenv("INTERNAL_SERVICES_ELASTICSEARCH_PASSWORD", "secret")
    monkeypatch.chdir(tmp_path)  # LoggerService creates its log folder here


@pytest.fixture(params=CLIENTS)
def client(request):
    make_server, make_config, connect, setting = CLIENTS[request.param]
    return SimpleNamespace(
        name=request.param, server=make_server, config=make_config, connect=connect, setting=setting
    )


async def failure_message(client, config, caplog):
    """Connect, expect it to fail, and return what the operator is told."""
    if client.name in ("audit", "admin_audit"):
        with pytest.raises(CertificateConfigurationError) as error:
            await client.connect(config)
        return str(error.value)
    assert await client.connect(config) is False
    return "\n".join(r.getMessage() for r in caplog.records if r.levelno == logging.ERROR)


# --- Connections --------------------------------------------------------------

@pytest.mark.asyncio
async def test_untrusted_certificate_is_rejected_before_credentials_are_sent(client, certs, caplog):
    caplog.set_level(logging.DEBUG)
    with client.server(certs.good) as server:
        message = await failure_message(client, client.config(server), caplog)
    assert server.received == []
    assert f"{client.setting}.ca_certs" in message
    assert "trusted CA" in message
    assert "onnected to" not in caplog.text.replace("Failed to connect to", "")


@pytest.mark.asyncio
async def test_private_ca_is_accepted(client, certs, caplog):
    with client.server(certs.good) as server:
        assert await client.connect(client.config(server, ca_certs=certs.good)) is True
    assert server.received
    assert VERIFICATION_OFF not in caplog.text


@pytest.mark.asyncio
async def test_verification_can_be_turned_off_with_a_warning(client, certs, caplog):
    with client.server(certs.good) as server:
        assert await client.connect(client.config(server, verify_certs=False)) is True
    assert f"{VERIFICATION_OFF} ({client.setting}.verify_certs: false)" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["false", "ture", "", None, 0])
async def test_only_a_real_false_turns_verification_off(client, certs, caplog, value):
    """Loading the config normalizes the value; a caller that skips it must still be safe."""
    with client.server(certs.good) as server:
        await failure_message(client, client.config(server, verify_certs=value), caplog)
    assert server.received == []


@pytest.mark.asyncio
@pytest.mark.parametrize("cert, expected", [
    ("expired", "a certificate has expired"),
    ("other_host", "is for a different host"),
])
async def test_bad_server_certificates_are_explained(client, certs, caplog, cert, expected):
    path = getattr(certs, cert)
    with client.server(path) as server:
        message = await failure_message(client, client.config(server, ca_certs=path), caplog)
    assert server.received == []
    assert expected in message
    assert "verify_certs" not in message  # don't suggest turning verification off


@pytest.mark.asyncio
@pytest.mark.parametrize("ca_file, expected", [
    ("missing", "CA file not found"),
    ("malformed", "is not a valid CA file"),
    ("folder", "can't read CA file"),
])
async def test_unusable_ca_files_are_explained(client, certs, caplog, ca_file, expected):
    with client.server(certs.good) as server:
        message = await failure_message(client, client.config(server, ca_certs=getattr(certs, ca_file)), caplog)
    assert server.received == []
    assert f"{client.setting}.ca_certs" in message
    assert expected in message


INVALID_CA_PATHS = [["/etc/ca.pem"], [], {}, False, 0, "/etc/ca\0.pem"]


@pytest.mark.asyncio
@pytest.mark.parametrize("value", INVALID_CA_PATHS, ids=repr)
async def test_invalid_ca_paths_are_rejected(client, certs, caplog, value):
    with client.server(certs.good) as server:
        message = await failure_message(client, client.config(server, ca_certs=value), caplog)
    assert server.received == []
    assert f"{client.setting}.ca_certs: " in message


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [None, ""])
async def test_an_empty_ca_path_keeps_verification_on(client, certs, caplog, value):
    with client.server(certs.good) as server:
        message = await failure_message(client, client.config(server, ca_certs=value), caplog)
    assert server.received == []
    assert "trusted CA" in message


@pytest.mark.asyncio
async def test_unreadable_ca_file_is_explained(client, certs, caplog):
    with client.server(certs.good) as server, \
         patch("utils.tls_utils.ssl.create_default_context", side_effect=PermissionError(13, "Permission denied")):
        message = await failure_message(client, client.config(server, ca_certs=certs.good), caplog)
    assert "Permission denied" in message


@pytest.mark.asyncio
@pytest.mark.parametrize("tls", [{}, {"ca_certs": "/missing.pem"}])
async def test_unencrypted_connections_still_work(client, caplog, tls):
    with client.server() as server:
        config = (
            client.config(server, use_ssl=False, **tls) if client.name == "redis"
            else client.config(server, scheme="http", **tls)
        )
        assert await client.connect(config) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["audit", "admin_audit"])
async def test_audit_works_without_the_monitor_privilege(name, certs):
    with elasticsearch_server(certs.good, no_monitor_privilege=True) as server:
        assert await CLIENTS[name][2](es_config(server, ca_certs=certs.good)) is True
    assert "/" not in [path for _, path, _ in server.received]


def test_redis_instances_are_not_shared_across_tls_settings(certs):
    settings = [{}, {"verify_certs": False}, {"ca_certs": certs.good}, {"ca_certs": "None"}]
    with redis_server() as server:
        keys = {RedisCacheProvider._create_cache_key(redis_config(server, **tls)) for tls in settings}
    assert len(keys) == len(settings)


# --- Application startup ------------------------------------------------------

@contextmanager
def started_app(config):
    """Run the real lifespan, ServiceFactory, LoggerService and AuditService. Other services are stubbed."""
    modules = ("LoggingConfigurator", "ConfigResolver", "ServiceFactory", "RouteConfigurator",
               "ConfigurationSummaryLogger", "DatasourceFactory", "ThreadPoolManager",
               "setup_aiohttp_session_tracking", "StaticFiles")
    patches = [patch(f"inference_server.{name}") for name in modules]
    patches.append(patch("inference_server.load_config", return_value=config))
    for p in patches:
        p.start()
    try:
        server = InferenceServer(config_path="test-config.yaml")
    finally:
        for p in reversed(patches):
            p.stop()

    with patch("services.service_factory.register_all_services"):
        factory = ServiceFactory(config, Mock())
    real = {"_initialize_shared_services", "_initialize_logger_service", "_initialize_audit_service"}
    for name in dir(ServiceFactory):
        if name.startswith("_initialize_") and name not in real:
            is_async = name not in ("_initialize_pricing_service", "_initialize_cost_alert_service")
            setattr(factory, name, AsyncMock() if is_async else Mock())
    server._initialize_services = factory.initialize_all_services
    server._shutdown_services = AsyncMock()
    with TestClient(server.app):
        yield server.app


def startup_refused(match):
    """The MCP session manager's task group wraps exceptions that leave the lifespan."""
    return pytest.RaisesGroup(pytest.RaisesExc(CertificateConfigurationError, match=match), flatten_subgroups=True)


@pytest.fixture
def only_admin_fails():
    """Let conversation audit start, so the admin strategy is the one that reports the failure."""
    async def start(self):
        self._initialized = True
    with patch.object(ElasticsearchAuditStrategy, "initialize", start):
        yield


def test_startup_stops_on_an_untrusted_audit_certificate(certs, caplog):
    """LoggerService fails first on the same certificate; that must not hide the audit failure."""
    with elasticsearch_server(certs.good) as server:
        config = es_config(server)
        with startup_refused("trusted CA"), started_app(config):
            pass
    assert any(r.name == "services.logger_service" and "trusted CA" in r.getMessage() for r in caplog.records)
    assert config["internal_services"]["elasticsearch"]["enabled"] is True
    assert server.received == []


def test_startup_stops_on_an_untrusted_admin_audit_certificate(certs, only_admin_fails):
    with elasticsearch_server(certs.good) as server, \
         startup_refused("trusted CA"), started_app(es_config(server)):
        pass


@pytest.mark.parametrize("ca_file", ["missing", "malformed", "folder"])
def test_startup_stops_on_an_unusable_ca_file(certs, ca_file):
    with elasticsearch_server(certs.good) as server, \
         startup_refused("ca_certs"), \
         started_app(es_config(server, ca_certs=getattr(certs, ca_file))):
        pass


@pytest.mark.parametrize("value", INVALID_CA_PATHS, ids=repr)
def test_startup_stops_on_an_invalid_ca_path(certs, value):
    with elasticsearch_server(certs.good) as server, \
         startup_refused("ca_certs"), started_app(es_config(server, ca_certs=value)):
        pass


@pytest.mark.parametrize("value", INVALID_CA_PATHS, ids=repr)
def test_startup_stops_on_an_invalid_ca_path_for_admin_audit(certs, only_admin_fails, value):
    with elasticsearch_server(certs.good) as server, \
         startup_refused("ca_certs"), started_app(es_config(server, ca_certs=value)):
        pass


def test_startup_succeeds_with_a_trusted_certificate(certs):
    with elasticsearch_server(certs.good) as server, \
         started_app(es_config(server, ca_certs=certs.good)) as app:
        assert app.state.audit_service._strategy.is_initialized()
        assert app.state.audit_service._admin_strategy.is_initialized()


def test_startup_continues_if_only_logging_has_an_untrusted_certificate(certs, caplog):
    with elasticsearch_server(certs.good) as server, started_app(es_config(server, audit=False)) as app:
        assert app.state.logger_service.es_client is None
    assert "trusted CA" in caplog.text


def test_startup_continues_if_the_connection_is_refused(caplog):
    with elasticsearch_server() as server:
        port = server.server_address[1]  # closed again on leaving the block
    with started_app(es_config(port)) as app:
        assert not app.state.audit_service._strategy.is_initialized()
    assert "Failed to connect to Elasticsearch" in caplog.text


def test_startup_continues_after_a_connection_timeout(monkeypatch, caplog):
    assert elasticsearch_audit_strategy.CONNECTION_TIMEOUT == 5.0
    monkeypatch.setattr(elasticsearch_audit_strategy, "CONNECTION_TIMEOUT", 0.3)
    monkeypatch.setattr(elasticsearch_admin_audit_strategy, "CONNECTION_TIMEOUT", 0.3)
    monkeypatch.setattr(LoggerService, "initialize_elasticsearch", AsyncMock())

    class Silent(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.recv(65536)
            self.server.release.wait(10)

    silent = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Silent)
    silent.release = threading.Event()
    with _serve(silent, None) as server:
        with started_app(es_config(server, scheme="http")) as app:
            assert not app.state.audit_service._strategy.is_initialized()
        silent.release.set()
    assert "Elasticsearch connection timeout" in caplog.text
    assert "Elasticsearch connection timeout (admin audit)" in caplog.text
