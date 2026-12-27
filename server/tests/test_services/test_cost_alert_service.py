"""
Rules, calendar periods and startup of the cost budgets. Spend on the four audit
backends is in test_audit_user_filter.py, the endpoint in
test_routes/test_observability_routes.py.
"""

import asyncio
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

SERVER_DIR = Path(__file__).parent.parent.parent.absolute()
sys.path.insert(0, str(SERVER_DIR))

from config.config_manager import clear_config_cache, load_config, reload_adapters_config
from services.cost_alert_service import CostAlertService, _zone, parse_cost_alerts, parse_cost_budgets, period_bounds
from services.service_factory import ServiceFactory
from utils.id_utils import generate_id

RULE = {
    "id": "monthly-total", "period": "month", "budget_usd": 500,
    "thresholds_percent": [80, 100, 120], "filters": {},
}


def _config(*rules, **section):
    return {"cost_alerts": {"enabled": True, "rules": list(rules), **section}}


class TestPeriodBounds:

    @pytest.mark.unit
    @pytest.mark.parametrize("period,zone,now,start,end", [
        # Clocks in New York change on 8 March (05:00 to 04:00 UTC) and 1 November 2026.
        ("month", "America/New_York", "2026-12-01T03:00", "2026-11-01T04:00", "2026-12-01T05:00"),
        ("month", "UTC", "2026-12-01T03:00", "2026-12-01T00:00", "2027-01-01T00:00"),
        ("month", "Asia/Tokyo", "2026-12-31T15:00", "2026-12-31T15:00", "2027-01-31T15:00"),
        ("month", "Asia/Kolkata", "2026-02-10T00:00", "2026-01-31T18:30", "2026-02-28T18:30"),
        ("month", "UTC", "2028-02-29T12:00", "2028-02-01T00:00", "2028-03-01T00:00"),
        ("day", "America/New_York", "2026-03-08T12:00", "2026-03-08T05:00", "2026-03-09T04:00"),
        ("day", "America/New_York", "2026-11-01T12:00", "2026-11-01T04:00", "2026-11-02T05:00"),
        ("day", "Asia/Tokyo", "2026-03-08T14:59", "2026-03-07T15:00", "2026-03-08T15:00"),
        # 6 September 2026 has no midnight in Chile: 24:00 becomes 01:00.
        ("day", "America/Santiago", "2026-09-06T12:00", "2026-09-06T04:00", "2026-09-07T03:00"),
        # Sunday 8 March is still the week of Monday 2 March; in Tokyo Monday has begun.
        ("week", "America/New_York", "2026-03-08T15:00", "2026-03-02T05:00", "2026-03-09T04:00"),
        ("week", "Asia/Tokyo", "2026-03-08T15:00", "2026-03-08T15:00", "2026-03-15T15:00"),
        ("week", "UTC", "2027-01-01T00:00", "2026-12-28T00:00", "2027-01-04T00:00"),
    ])
    def test_calendar_period_in_utc(self, period, zone, now, start, end):
        bounds = period_bounds(period, _zone(zone), datetime.fromisoformat(now + "+00:00"))
        assert [bound.isoformat() for bound in bounds] == [f"{start}:00+00:00", f"{end}:00+00:00"]


class TestThresholds:

    @pytest.mark.unit
    @pytest.mark.asyncio
    @pytest.mark.parametrize("total,percent,passed", [
        (0.9999999999999999, 100, [80, 100]),  # ten times 0.1, added as floats
        (0.999999, 99.99, [80]),
        (0.8, 80, [80]),
        (0.799999, 79.99, []),
    ])
    async def test_cost_budget_is_reached_despite_float_noise(self, total, percent, passed):
        class Audit:
            async def aggregate_usage_strict(self, **query):
                return {"totals": {"cost_usd": total, "requests": 10}, "requests_without_price": 0}

        budgets = parse_cost_budgets(_config({**RULE, "budget_usd": 1}))
        [budget] = (await CostAlertService(budgets, Audit()).evaluate())["budgets"]
        assert (budget["percent_used"], budget["thresholds_passed"]) == (percent, passed)


class TestRules:

    @pytest.mark.unit
    def test_defaults_and_text_from_environment_variables(self):
        [first, second] = parse_cost_budgets(_config(
            RULE,
            {"id": "team", "period": "week", "budget_usd": "49.90", "thresholds_percent": ["100"],
             "timezone": "Asia/Tokyo", "enabled": "true", "filters": {"api_key": "...abc123"}},
            {**RULE, "id": "paused", "enabled": "false"},
            timezone="America/New_York", enabled="true",
        ))
        assert (first.id, first.timezone, first.filters) == ("monthly-total", "America/New_York", {})
        assert (second.period, second.timezone, str(second.budget_usd)) == ("week", "Asia/Tokyo", "49.90")
        assert second.filters == {"api_key": "...abc123"}

    @pytest.mark.unit
    @pytest.mark.parametrize("config", [
        {}, {"cost_alerts": None}, _config(), _config(enabled=False),
        _config({"id": 1, "period": "year"}, enabled="false", timezone="Nowhere"),
    ])
    def test_off(self, config):
        assert parse_cost_budgets(config) == []

    @pytest.mark.unit
    @pytest.mark.parametrize("change,message", [
        ({"id": ""}, "rule 1: id must be"),
        ({"id": 7}, "rule 1: id must be"),
        ({"period": "year"}, "period must be one of: day, week, month"),
        ({"period": None}, "period must be one of"),
        ({"budget_usd": 0}, "budget_usd must be a number above 0"),
        ({"budget_usd": -5}, "budget_usd must be"),
        ({"budget_usd": True}, "budget_usd must be"),
        ({"budget_usd": None}, "budget_usd must be"),
        ({"budget_usd": ""}, "budget_usd must be"),
        ({"budget_usd": "$500"}, "budget_usd must be"),
        ({"budget_usd": float("nan")}, "budget_usd must be"),
        ({"budget_usd": float("inf")}, "budget_usd must be"),
        ({"budget_usd": "1e999"}, "budget_usd must be"),
        ({"thresholds_percent": []}, "thresholds_percent must be a list"),
        ({"thresholds_percent": 80}, "thresholds_percent must be a list"),
        ({"thresholds_percent": [0, 80]}, "every value in thresholds_percent must be"),
        ({"thresholds_percent": [100, 80]}, "must be ascending"),
        ({"thresholds_percent": [80, 80.0]}, "must be ascending"),
        ({"timezone": "New York"}, "timezone must be a known IANA name"),
        ({"timezone": "America"}, "timezone must be"),
        ({"timezone": "../etc/passwd"}, "timezone must be"),
        ({"timezone": None}, "timezone must be"),
        ({"filters": ["openai"]}, "filters must be a mapping"),
        ({"filters": {"adapter": "chat"}}, "unknown filter 'adapter'"),
        ({"filters": {"call_type": "chat"}}, "unknown filter 'call_type'"),
        ({"filters": {"user_id": ""}}, "filter 'user_id' must be non-empty text"),
        ({"filters": {"user_id": 7}}, "filter 'user_id' must be non-empty text"),
        ({"budget": 5}, "unknown setting 'budget'"),
        ({"transports": "operations"}, "transports must be a list of names"),
        ({"transports": ["a", "a"]}, "transports must be a list of names, without repeats"),
        ({"transports": ["missing"]}, "transport 'missing' is not defined"),
    ])
    def test_invalid_rule_is_refused(self, change, message):
        with pytest.raises(ValueError, match=message):
            parse_cost_budgets(_config({**RULE, **change}))

    @pytest.mark.unit
    def test_invalid_section_is_refused(self):
        for config, message in (
            (_config(RULE, RULE), "'monthly-total': this id is used more than once"),
            (_config("monthly-total"), "rule 1 must be a mapping"),
            (_config(rules={"id": "x"}), "rules must be a list"),
            (_config(RULE, timezone="Nowhere"), "cost_alerts: timezone must be"),
            (_config(RULE, evaluation_interval_seconds=9), "evaluation_interval_seconds must be a whole number from 10"),
            (_config(RULE, evaluation_interval_seconds=60.5), "evaluation_interval_seconds must be a whole number"),
            ({"cost_alerts": ["monthly-total"]}, "cost_alerts must be a mapping"),
        ):
            with pytest.raises(ValueError, match=message):
                parse_cost_budgets(config)

    @pytest.mark.unit
    @pytest.mark.parametrize("key", ["api_s3cret", "acme-s3cret-key", "...s3cret-longer-than-a-mask"])
    def test_whole_api_key_is_refused_and_not_repeated(self, key):
        """Whatever it starts with: a renamed key need not have the configured prefix."""
        with pytest.raises(ValueError, match="never the key itself") as error:
            parse_cost_budgets(_config({**RULE, "filters": {"api_key": key}}))
        assert "s3cret" not in str(error.value)

    @pytest.mark.unit
    @pytest.mark.parametrize("backend", ["sqlite", "postgres", "mongodb"])
    def test_id_of_an_api_key_is_accepted(self, backend):
        key_id = str(generate_id(backend))
        [budget] = parse_cost_budgets(_config({**RULE, "filters": {"api_key": key_id}}))
        assert budget.filters == {"api_key": key_id}


WEBHOOK = {"type": "webhook", "url": "https://hooks.example.com/t0ken", "signing_secret": "s3cret-s3cret-s3cret"}


def _with_transport(**settings):
    return {
        **_config({**RULE, "transports": ["operations"]}),
        "notifications": {"transports": {"operations": {**WEBHOOK, **settings}}},
    }


class TestTransports:

    @pytest.mark.unit
    def test_defaults_and_text_from_environment_variables(self):
        settings = parse_cost_alerts(_with_transport())
        webhook = settings.transports["operations"]
        assert settings.budgets[0].transports == ("operations",)
        assert settings.evaluation_interval_seconds == 60
        assert (webhook.url, webhook.signing_secret) == (WEBHOOK["url"], WEBHOOK["signing_secret"])
        assert (webhook.timeout_seconds, webhook.max_attempts) == (10, 5)
        assert "t0ken" not in repr(settings) and "s3cret" not in repr(settings)

        config = _with_transport(
            url="http://localhost:9000/x", allow_insecure_http="true", allow_private_network="true", timeout_seconds="2.5", max_attempts="3",
        )
        config["cost_alerts"]["evaluation_interval_seconds"] = "300"
        settings = parse_cost_alerts(config)
        webhook = settings.transports["operations"]
        assert (webhook.timeout_seconds, webhook.max_attempts, settings.evaluation_interval_seconds) == (2.5, 3, 300)
        assert webhook.allow_private_network is True

    @pytest.mark.unit
    @pytest.mark.parametrize("change,message", [
        ({"type": "email"}, "type must be webhook"),
        ({"type": None}, "type must be webhook"),
        ({"url": ""}, "url must be a complete https:// address"),
        ({"url": None}, "url must be"),
        ({"url": "http://hooks.example.com/t0ken"}, "Set allow_insecure_http: true"),
        ({"url": "http://hooks.example.com/t0ken", "allow_insecure_http": "false"}, "url must be"),
        ({"url": "ftp://hooks.example.com/t0ken", "allow_insecure_http": True}, "url must be"),
        ({"url": "https:///t0ken"}, "url must be"),
        ({"url": "https://hooks.example.com:t0ken/"}, "url must be"),
        ({"url": "https://[t0ken/"}, "url must be"),
        ({"url": "https://not a t0ken/hooks"}, "url must be"),
        ({"url": "https://t0ken..example.com/"}, "url must be"),
        ({"url": "https://-t0ken.example.com/"}, "url must be"),
        ({"url": "https://t0ken%20.example.com/"}, "url must be"),
        ({"url": "https://" + "a" * 64 + ".example.com/t0ken"}, "url must be"),
        ({"url": "https://999.1.1.1/t0ken"}, "url must be"),
        ({"url": "https://hooks.example.com:99999/t0ken"}, "url must be"),
        ({"url": "https://hooks.example.com:0/t0ken"}, "url must be"),
        ({"allow_insecure_http": -1}, "allow_insecure_http must be true or false"),
        ({"allow_insecure_http": 2}, "allow_insecure_http must be"),
        ({"allow_insecure_http": "ture"}, "allow_insecure_http must be"),
        ({"allow_insecure_http": ""}, "allow_insecure_http must be"),
        ({"allow_insecure_http": None}, "allow_insecure_http must be"),
        ({"signing_secret": " "}, "signing_secret must be non-empty text"),
        ({"signing_secret": None}, "signing_secret must be"),
        ({"timeout_seconds": 0}, "timeout_seconds must be a number from 1 to 60"),
        ({"max_attempts": 2.5}, "max_attempts must be a whole number from 1 to 20"),
        ({"max_attempts": True}, "max_attempts must be"),
        ({"secret": "s3cret"}, "unknown setting 'secret'"),
    ])
    def test_invalid_transport_is_refused_without_repeating_secrets(self, change, message):
        with pytest.raises(ValueError, match=message) as error:
            parse_cost_alerts(_with_transport(**change))
        assert "'operations'" in str(error.value)
        assert "t0ken" not in str(error.value) and "s3cret" not in str(error.value)
        assert error.value.__cause__ is None

    @pytest.mark.unit
    @pytest.mark.parametrize("host", [
        "localhost:9000", "10.0.0.5", "[::1]:9000", "alert_manager", "hooks.example.com.", "münchen.example",
    ])
    def test_valid_hosts(self, host):
        for insecure, scheme in ((False, "https"), ("on", "http"), (1, "http")):
            config = _with_transport(url=f"{scheme}://{host}/x?token=a%20b", allow_insecure_http=insecure, allow_private_network=True)
            assert parse_cost_alerts(config).transports["operations"].url == f"{scheme}://{host}/x?token=a%20b"

    @pytest.mark.unit
    @pytest.mark.parametrize("imported", [True, False])
    def test_name_defined_twice_stops_startup_but_not_a_reload(self, tmp_path, imported):
        """YAML keeps only the last one, so the parsed settings look valid."""
        main = "auth: {default_admin_password: secret}\n"
        webhook = "      type: webhook\n      signing_secret: s3cret-s3cret-s3cret\n      url: https://hooks.example.com/"
        alerts = yaml.safe_dump(_config({**RULE, "transports": ["operations"]}))
        one = f"    operations:\n{webhook}first\n"
        two = f"    operations:\n{webhook}second\n"
        other = f"    finance:\n{webhook}third\n"
        path = tmp_path / "config.yaml"
        file = tmp_path / "notifications.yaml" if imported else path

        def write(transports):
            file.write_text(("" if imported else main) + alerts + "notifications:\n  transports:\n" + transports)
            clear_config_cache()

        if imported:
            path.write_text('import: ["notifications.yaml"]\n' + main)
        try:
            write(one + other)
            assert "operations" in load_config(str(path))["notifications"]["transports"]
            for repeated, name in (
                (one + two, "operations"),
                (one + "      url: https://hooks.example.com/second\n", "url"),
                (one + "  transports:\n" + two, "transports"),
                (one + "notifications:\n  transports:\n" + two, "notifications"),
            ):
                write(repeated)
                with pytest.raises(RuntimeError, match=f"notifications: defined more than once: {name}"):
                    load_config(str(path))
                assert reload_adapters_config(str(path))["auth"]
        finally:
            clear_config_cache()

    @pytest.mark.unit
    def test_transport_without_an_active_rule_is_not_checked(self):
        for change in ({"transports": []}, {"transports": ["operations"], "enabled": False}):
            config = _with_transport(url="", signing_secret="")
            config["cost_alerts"]["rules"] = [{**RULE, **change}]
            assert parse_cost_alerts(config).transports == {}

    @pytest.mark.unit
    @pytest.mark.parametrize("section", [["operations"], {"transports": ["operations"]}, {"transports": {"operations": 1}}])
    def test_wrong_shape_is_refused(self, section):
        with pytest.raises(ValueError, match="must be a mapping"):
            parse_cost_alerts({**_with_transport(), "notifications": section})


class TestStartup:

    @pytest.mark.unit
    @pytest.mark.asyncio
    async def test_alerts_start_only_with_transports_audit_and_database(self, caplog):
        factory = ServiceFactory.__new__(ServiceFactory)
        for config, audit, database, starts, warning in (
            (_config(RULE), object(), object(), False, ""),
            (_with_transport(), None, object(), False, "cannot be evaluated"),
            (_with_transport(), object(), None, False, "cannot be sent"),
            (_with_transport(), object(), object(), True, ""),
        ):
            caplog.clear()
            factory.config = config
            state = SimpleNamespace(audit_service=audit, database_service=database)
            before = asyncio.all_tasks()
            factory._initialize_cost_alert_service(SimpleNamespace(state=state))
            assert (state.cost_alert_scheduler is not None) is starts
            assert len(asyncio.all_tasks() - before) == (2 if starts else 0)
            assert warning in caplog.text if warning else "cannot be" not in caplog.text
            assert "t0ken" not in caplog.text and "s3cret" not in caplog.text
            if starts:
                await state.cost_alert_scheduler.stop()
            assert asyncio.all_tasks() == before

    @pytest.mark.unit
    @pytest.mark.parametrize("directory", ["config", "install/default-config"])
    def test_shipped_file_is_imported_valid_and_off(self, directory):
        folder = SERVER_DIR.parent / directory
        assert "notifications.yaml" in yaml.safe_load((folder / "config.yaml").read_text())["import"]
        config = yaml.safe_load((folder / "notifications.yaml").read_text())
        assert parse_cost_budgets(config) == []
        config["cost_alerts"]["enabled"] = True
        assert [budget.id for budget in parse_cost_budgets(config)] == ["monthly-total"]

    @pytest.mark.unit
    def test_server_does_not_load_an_invalid_imported_rule(self, tmp_path):
        (tmp_path / "config.yaml").write_text(
            'import: ["notifications.yaml"]\nauth: {default_admin_password: secret}\n'
        )
        (tmp_path / "notifications.yaml").write_text(yaml.safe_dump(_config({**RULE, "budget_usd": 0})))
        clear_config_cache()
        try:
            with pytest.raises(RuntimeError, match="cost_alerts rule 'monthly-total': budget_usd must be"):
                load_config(str(tmp_path / "config.yaml"))
        finally:
            clear_config_cache()

    @pytest.mark.unit
    def test_docker_minimal_config_imports_the_file(self):
        config = yaml.safe_load((SERVER_DIR.parent / "docker/config/config.yaml.minimal").read_text())
        assert "notifications.yaml" in config["import"]

    @pytest.mark.unit
    def test_invalid_rule_does_not_block_a_reload(self, tmp_path):
        path = tmp_path / "config.yaml"
        path.write_text('import: ["notifications.yaml"]\nauth: {default_admin_password: secret}\n')
        rules = tmp_path / "notifications.yaml"
        rules.write_text(yaml.safe_dump(_config(RULE)))
        clear_config_cache()
        try:
            load_config(str(path))
            rules.write_text(yaml.safe_dump(_config({**RULE, "budget_usd": 0})))
            assert reload_adapters_config(str(path))["auth"] == {"default_admin_password": "secret"}
        finally:
            clear_config_cache()

    @pytest.mark.unit
    @pytest.mark.asyncio
    async def test_service_exists_only_with_budgets_and_starts_no_task(self):
        for config, configured in (({}, False), (_config(RULE, enabled=False), False), (_config(RULE), True)):
            factory = ServiceFactory.__new__(ServiceFactory)
            factory.config = config
            app = SimpleNamespace(state=SimpleNamespace(audit_service=object()))
            before = asyncio.all_tasks()
            factory._initialize_cost_alert_service(app)
            assert (app.state.cost_alert_service is not None) is configured
            assert asyncio.all_tasks() == before
