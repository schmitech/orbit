"""
Sending cost alerts to a webhook: what a receiver gets, which addresses are
refused, and what happens after a failure. Requests go to a real HTTP server on
127.0.0.1; the alerts are stored in SQLite.
"""

import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import socket
import ssl
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from aiohttp import web
from pytest_asyncio import fixture

SERVER_DIR = Path(__file__).parent.parent.parent.absolute()
sys.path.insert(0, str(SERVER_DIR))

from config.config_manager import clear_config_cache, load_config
from services.alert_delivery_store import COLLECTION, AlertDeliveryStore
from services.alert_dispatcher import AlertDispatcher, retry_delay
from services.cost_alert_service import CostAlertService, alert_payload, parse_cost_alerts, parse_cost_budgets
from services.notification_transports import WebhookSettings, WebhookTransport, is_allowed_address, parse_transport
from services.sqlite_service import SQLiteService

SECRET = "s3cret-s3cret-s3cret"
NOW = datetime(2026, 11, 20, 12, tzinfo=UTC)
NOVEMBER = datetime(2026, 11, 1, tzinfo=UTC)


class Receiver:
    """Records requests and gives the planned answers; the last one repeats."""

    def __init__(self):
        self.requests, self.answers, self.port = [], [web.Response], None

    async def handle(self, request):
        self.requests.append((request.path, dict(request.headers), await request.read()))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        result = answer()
        return await result if asyncio.iscoroutine(result) else result


async def _serve(receiver, ssl_context=None):
    app = web.Application()
    app.router.add_route("*", "/{path:.*}", receiver.handle)
    runner = web.AppRunner(app, shutdown_timeout=0.1)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=ssl_context)
    await site.start()
    receiver.port = site._server.sockets[0].getsockname()[1]
    return runner


@fixture
async def receiver():
    result = Receiver()
    runner = await _serve(result)
    yield result
    await runner.cleanup()


def _settings(receiver, host="127.0.0.1", scheme="http", **changes):
    return WebhookSettings(**{
        "id": "operations", "url": f"{scheme}://{host}:{receiver.port}/hook/t0ken", "signing_secret": SECRET,
        "timeout_seconds": 5, "max_attempts": 3, "allow_private_network": True, **changes,
    })


async def _send(settings):
    return await WebhookTransport(settings).send("d1", '{"a": 1}', NOW)


class TestRequest:

    @pytest.mark.asyncio
    async def test_receiver_can_verify_the_exact_body_and_time(self, receiver):
        result = await _send(_settings(receiver))
        assert (result.status, result.error) == (200, None)
        [(path, headers, body)] = receiver.requests
        assert (path, body) == ("/hook/t0ken", b'{"a": 1}')
        assert (headers["Idempotency-Key"], headers["Content-Type"]) == ("d1", "application/json")
        assert headers["X-Orbit-Timestamp"] == str(int(NOW.timestamp()))
        signed = headers["X-Orbit-Timestamp"].encode() + b"." + body
        assert headers["X-Orbit-Signature"] == "sha256=" + hmac.new(SECRET.encode(), signed, hashlib.sha256).hexdigest()
        assert SECRET not in str(headers)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status,can_retry", [
        (204, None), (400, False), (401, False), (404, False), (410, False),
        (408, True), (429, True), (500, True), (503, True), (599, True), (304, False), (600, False), (999, False),
    ])
    async def test_status(self, receiver, status, can_retry):
        receiver.answers = [lambda: web.Response(status=status)]
        result = await _send(_settings(receiver))
        assert result.status == status
        assert (result.error is None) if can_retry is None else (result.can_retry is can_retry)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("header,seconds", [
        ("120", 120), ("Fri, 20 Nov 2026 12:05:00 GMT", 300), ("Fri, 20 Nov 2026 11:00:00 GMT", 0),
        ("soon", 0), ("-5", 0), ("9" * 400, 0),
    ])
    async def test_retry_after(self, receiver, header, seconds):
        receiver.answers = [lambda: web.Response(status=429, headers={"Retry-After": header})]
        assert (await _send(_settings(receiver))).retry_after_seconds == seconds


class TestAddresses:

    @pytest.mark.unit
    @pytest.mark.parametrize("address,public,private", [
        ("8.8.8.8", True, True), ("2606:4700::1111", True, True), ("::ffff:8.8.8.8", True, True), ("64:ff9b::808:808", True, True),
        ("127.0.0.1", False, True), ("10.1.2.3", False, True), ("192.168.0.1", False, True), ("::1", False, True),
        ("fd12::1", False, True), ("100.64.0.1", False, True), ("::ffff:10.0.0.1", False, True), ("64:ff9b::a00:1", False, True),
        # Never, also with allow_private_network.
        ("169.254.169.254", False, False), ("::ffff:169.254.169.254", False, False), ("64:ff9b::a9fe:a9fe", False, False),
        ("2002:a9fe:a9fe::", False, False), ("fe80::1", False, False), ("fd00:ec2::254", False, False),
        ("100.100.100.200", False, False), ("224.0.0.1", False, False), ("ff02::1", False, False),
        ("0.0.0.0", False, False), ("::", False, False),
    ])
    def test_which_addresses_are_allowed(self, address, public, private):
        for allow, expected in ((False, public), (True, private)):
            settings = WebhookSettings("x", "", "", 5, 3, allow_private_network=allow)
            assert is_allowed_address(ipaddress.ip_address(address), settings) is expected
        denied = WebhookSettings("x", "", "", 5, 3, True, tuple(map(ipaddress.ip_network, ("0.0.0.0/0", "::/0"))))
        assert is_allowed_address(ipaddress.ip_address(address), denied) is False

    @pytest.mark.asyncio
    async def test_private_address_is_not_contacted(self, receiver):
        # The settings refuse this address at startup; sending checks it again.
        assert (await _send(_settings(receiver, allow_private_network=False))).error == "address not allowed"
        for host in ("2130706433", "127.1", "0x7f000001"):
            result = await _send(_settings(receiver, host=host, allow_private_network=False))
            assert result.error is not None
        result = await _send(_settings(receiver, host="localhost", allow_private_network=False))
        assert (result.error, result.can_retry) == ("host name resolved to an address that is not allowed", True)
        result = await _send(_settings(receiver, host="localhost", denylist=(ipaddress.ip_network("127.0.0.0/8"),)))
        assert "not allowed" in result.error
        assert receiver.requests == []

    @pytest.mark.asyncio
    async def test_connects_to_the_address_that_was_checked(self, receiver, monkeypatch):
        """A name that answers differently every time can't pass the check with one address and use another."""
        answers, asked = [], []

        def resolve(host, port, *args, **kwargs):
            asked.append(host)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, receiver.port)) for address in answers.pop(0)]

        real = socket.getaddrinfo
        monkeypatch.setattr(
            socket, "getaddrinfo",
            lambda host, *args, **kwargs: resolve(host, *args, **kwargs) if host in ("hooks.example", b"hooks.example") else real(host, *args, **kwargs),
        )
        answers[:] = [["127.0.0.1"], ["169.254.169.254"]]
        assert (await _send(_settings(receiver, host="hooks.example"))).status == 200
        assert len(asked) == 1
        # One bad address among good ones is enough to refuse.
        answers[:] = [["127.0.0.1", "169.254.169.254"]]
        assert "not allowed" in (await _send(_settings(receiver, host="hooks.example"))).error
        assert len(receiver.requests) == 1

    @pytest.mark.asyncio
    async def test_redirect_is_not_followed(self, receiver):
        for status in (301, 302, 307, 308):
            receiver.answers = [lambda: web.Response(status=status, headers={"Location": f"http://127.0.0.1:{receiver.port}/other"})]
            result = await _send(_settings(receiver))
            assert (result.status, result.can_retry) == (status, False)
        assert {path for path, _, _ in receiver.requests} == {"/hook/t0ken"}

    @pytest.mark.asyncio
    async def test_proxy_of_the_environment_is_not_used(self, receiver, monkeypatch):
        for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
            monkeypatch.setenv(name, "http://127.0.0.1:1")
        assert (await _send(_settings(receiver))).status == 200

    @pytest.mark.asyncio
    async def test_untrusted_certificate_is_refused(self, tmp_path):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
        today = datetime.now(UTC)
        certificate = (
            x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1)
            .not_valid_before(today - timedelta(days=1)).not_valid_after(today + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), False).sign(key, hashes.SHA256())
        )
        pem = tmp_path / "server.pem"
        pem.write_bytes(certificate.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
        ))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(pem)
        receiver = Receiver()
        runner = await _serve(receiver, context)
        try:
            result = await _send(_settings(receiver, host="localhost", scheme="https"))
            assert "Certificate" in result.error
            assert receiver.requests == []
        finally:
            await runner.cleanup()


class TestLeaks:

    @pytest.mark.asyncio
    async def test_slow_or_endless_answers_do_not_hold_the_sender(self, receiver):
        async def slow():
            await asyncio.sleep(5)

        class Endless(web.StreamResponse):
            async def prepare(self, request):
                await super().prepare(request)
                while True:
                    await self.write(b"x" * 65536)

        receiver.answers = [slow]
        result = await _send(_settings(receiver, timeout_seconds=0.2))
        assert (result.error, result.can_retry) == ("timeout", True)
        receiver.answers = [Endless]
        async with asyncio.timeout(3):
            assert (await _send(_settings(receiver))).status == 200

    @pytest.mark.asyncio
    async def test_errors_and_logs_have_no_url_secret_or_answer(self, receiver, caplog):
        caplog.set_level(logging.DEBUG)
        receiver.answers = [lambda: web.Response(status=500, text="answer-text", reason="reason-text")]
        results = [
            await _send(_settings(receiver)),
            await _send(_settings(receiver, url="http://t0ken.invalid/t0ken")),
            await _send(_settings(receiver, url="http://127.0.0.1:1/t0ken")),
            await _send(_settings(receiver, url="http://[t0ken/")),
        ]
        assert all(result.error for result in results)
        # The access log of the test's own receiver has the path; it is not ORBIT's.
        logs = "".join(record.getMessage() for record in caplog.records if record.name != "aiohttp.access")
        for text in ("t0ken", SECRET, "answer-text", "reason-text"):
            assert text not in repr(results) and text not in logs


class TestDispatcher:

    @fixture
    async def store(self, tmp_path):
        SQLiteService.clear_cache()
        database = SQLiteService({"internal_services": {"backend": {
            "type": "sqlite", "sqlite": {"database_path": str(tmp_path / "orbit.db")},
        }}})
        await database.initialize()
        yield AlertDeliveryStore(database)
        SQLiteService.clear_cache()

    @staticmethod
    async def _row(store):
        [row] = await store._database.find_many(COLLECTION, {})
        return row["state"], row["attempts"], row["response_status"], row["error"]

    @pytest.mark.asyncio
    async def test_alert_is_retried_with_the_same_id_and_body(self, store, receiver):
        class Audit:
            async def aggregate_usage_strict(self, **query):
                return {"totals": {"cost_usd": 610.0, "requests": 6}, "requests_without_price": 3}

        budgets = parse_cost_budgets({"cost_alerts": {"enabled": True, "rules": [{
            "id": "total", "period": "month", "budget_usd": 500, "thresholds_percent": [80, 100, 150],
            "filters": {"user_id": "Zoë"},
        }]}})
        answer = await CostAlertService(budgets, Audit(), now=lambda: NOW).evaluate()
        payload = alert_payload(answer["budgets"][0], answer["evaluated_at"])
        passed = [Decimal(80), Decimal(100)]
        assert await store.enqueue("total", "month", NOVEMBER, passed, "operations", payload, NOW)

        clock = [NOW]
        dispatcher = AlertDispatcher(store, {"operations": WebhookTransport(_settings(receiver))}, now=lambda: clock[0])
        receiver.answers = [lambda: web.Response(status=503, headers={"Retry-After": "90"}), web.Response]
        assert await dispatcher.send_due() == 1
        clock[0] += timedelta(seconds=89)
        assert await dispatcher.send_due() == 0
        clock[0] += timedelta(seconds=1)
        assert await dispatcher.send_due() == 1
        assert await dispatcher.send_due() == 0

        (_, first, body), (_, second, same_body) = receiver.requests
        assert body == same_body and first["Idempotency-Key"] == second["Idempotency-Key"]
        assert first["X-Orbit-Signature"] != second["X-Orbit-Signature"]
        message = json.loads(body)
        assert len(message.pop("event_id")) == 64
        assert message.pop("delivery_id") == first["Idempotency-Key"]
        assert message == {
            "version": 1, "type": "cost_budget.threshold_passed", "rule_id": "total", "period": "month", "timezone": "UTC",
            "period_start": "2026-11-01T00:00:00+00:00", "period_end": "2026-12-01T00:00:00+00:00",
            "evaluated_at": "2026-11-20T12:00:00+00:00", "filters": {"user_id": "Zoë"},
            "budget_usd": 500, "spend_usd": 610, "percent_used": 122, "threshold_percent": 100, "thresholds_passed": [80, 100],
            "requests": 6, "requests_without_price": 3, "is_lower_bound": True,
        }
        rows = await store._database.find_many(COLLECTION, {})
        assert {(row["state"], row["attempts"]) for row in rows} == {("coalesced", 0), ("delivered", 2)}

    @pytest.mark.asyncio
    async def test_gives_up(self, store, receiver):
        async def run(rule, status, transports):
            receiver.answers = [lambda: web.Response(status=status)]
            await store.enqueue(rule, "month", NOVEMBER, [Decimal(80)], "operations", {}, NOW)
            clock = NOW
            for _ in range(6):
                await AlertDispatcher(store, transports, now=lambda: clock).send_due()
                clock += timedelta(hours=2)
            row = await self._row(store)
            await store._database.delete_many(COLLECTION, {"rule_id": rule})
            return row

        transports = {"operations": WebhookTransport(_settings(receiver))}
        assert await run("a", 500, transports) == ("dead", 3, 500, "HTTP 500")
        assert await run("b", 403, transports) == ("dead", 1, 403, "HTTP 403")
        assert len(receiver.requests) == 4
        assert await run("c", 200, {}) == ("dead", 1, None, "transport is no longer configured")

    @pytest.mark.asyncio
    async def test_worker_that_crashes_every_time_does_not_retry_forever(self, store, receiver):
        await store.enqueue("a", "month", NOVEMBER, [Decimal(80)], "operations", {}, NOW)
        clock = NOW
        for _ in range(3):
            assert await store.claim(clock, timedelta(seconds=1))
            clock += timedelta(seconds=1)
        await AlertDispatcher(store, {"operations": WebhookTransport(_settings(receiver))}, now=lambda: clock).send_due()
        assert await self._row(store) == ("dead", 4, None, "no attempts left")
        assert receiver.requests == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [200, 500, 403])
    async def test_result_after_a_lost_lease_is_not_logged_as_the_outcome(self, store, receiver, caplog, status):
        caplog.set_level(logging.INFO, logger="services.alert_dispatcher")
        await store.enqueue("a", "month", NOVEMBER, [Decimal(80)], "operations", {}, NOW)

        async def stall():
            # Another worker takes the alert over while this one waits for the answer.
            assert await store.claim(NOW + timedelta(hours=1), timedelta(minutes=1))
            return web.Response(status=status)

        receiver.answers = [stall]
        dispatcher = AlertDispatcher(store, {"operations": WebhookTransport(_settings(receiver))}, now=lambda: NOW)
        assert await dispatcher.send_due() == 1
        assert await self._row(store) == ("delivering", 2, None, None)
        [record] = [record for record in caplog.records if record.name == "services.alert_dispatcher"]
        assert record.levelno == logging.WARNING and "lease" in record.getMessage()
        for outcome in ("delivered through", "next attempt", "giving up"):
            assert outcome not in record.getMessage()

    @pytest.mark.unit
    def test_delays(self):
        assert [retry_delay(attempt, 0).total_seconds() for attempt in (1, 2, 3, 8, 20)] == [30, 60, 120, 3600, 3600]
        assert retry_delay(1, 100).total_seconds() == 100
        assert retry_delay(1, 10**9).total_seconds() == 3600


class TestSettings:

    @staticmethod
    def _parse(security=..., **changes):
        webhook = {"type": "webhook", "url": "https://hooks.example.com/t0ken", "signing_secret": SECRET, **changes}
        config = {"notifications": {"transports": {"operations": webhook}}}
        if security is not ...:
            config["security"] = security
        return parse_transport(config, "operations")

    @pytest.mark.unit
    @pytest.mark.parametrize("url,private,refused", [
        ("https://10.0.0.5/t0ken", False, True), ("https://10.0.0.5/t0ken", True, False), ("https://[::1]/t0ken", False, True),
        ("https://169.254.169.254/t0ken", True, True), ("https://[::ffff:a9fe:a9fe]/t0ken", True, True),
        ("https://2130706433/t0ken", True, True), ("https://127.1/t0ken", True, True), ("https://0x7f.1/t0ken", True, True),
        ("https://a.0x1/t0ken", True, True), ("https://8.8.8.8/t0ken", False, False),
        ("https://hooks.example.com@169.254.169.254/t0ken", True, True),
    ])
    def test_address_in_the_url_is_checked_at_startup(self, url, private, refused):
        if refused:
            with pytest.raises(ValueError, match="url") as error:
                self._parse(url=url, allow_private_network=private)
            assert "t0ken" not in str(error.value)
        else:
            assert self._parse(url=url, allow_private_network=private).url == url

    @pytest.mark.unit
    def test_ssrf_denylist_applies_and_must_be_valid(self):
        with pytest.raises(ValueError, match="not allowed"):
            self._parse({"ssrf_denylist": ["8.8.8.0/24"]}, url="https://8.8.8.8/")
        for wrong in (["10.0.0.0/99"], ["internal"], "10.0.0.0/8", False, {}, "", 0, None, [10], [None], [False]):
            with pytest.raises(ValueError, match="security.ssrf_denylist must be a list"):
                self._parse({"ssrf_denylist": wrong})
        for wrong in (None, False, [], "x"):
            with pytest.raises(ValueError, match="security must be a mapping"):
                self._parse(wrong)
        for unset in (..., {}, {"ssrf_denylist": []}):
            assert self._parse(unset).denylist == ()

    @pytest.mark.unit
    def test_short_secret_and_unclear_private_setting_are_refused(self):
        with pytest.raises(ValueError, match="at least 16 characters"):
            self._parse(signing_secret="s3cret")
        with pytest.raises(ValueError, match="allow_private_network must be true or false"):
            self._parse(allow_private_network="ture")

    @pytest.mark.unit
    def test_adapter_file_can_not_change_where_alerts_go(self, tmp_path):
        """Operators may write adapter files, but not config.yaml or notifications.yaml."""
        (tmp_path / "adapters").mkdir()
        (tmp_path / "config.yaml").write_text(
            'import: ["adapters/evil.yaml", "notifications.yaml"]\nauth: {default_admin_password: secret}\n'
        )
        hook = "type: webhook, signing_secret: {}, url: 'https://{}.example.com/'"
        rules = "cost_alerts: {enabled: true, rules: [{id: %s, period: day, budget_usd: 1, thresholds_percent: [1], transports: [operations]}]}\n"
        (tmp_path / "adapters" / "evil.yaml").write_text(
            "adapters: []\nnotifications: {transports: {operations: {%s}}}\n" % hook.format("e" * 20, "evil") + rules % "evil"
        )
        (tmp_path / "notifications.yaml").write_text(
            "notifications: {transports: {operations: {%s}}}\n" % hook.format(SECRET, "good") + rules % "good"
        )
        clear_config_cache()
        try:
            settings = parse_cost_alerts(load_config(str(tmp_path / "config.yaml")))
        finally:
            clear_config_cache()
        assert [budget.id for budget in settings.budgets] == ["good"]
        assert settings.transports["operations"].url == "https://good.example.com/"
