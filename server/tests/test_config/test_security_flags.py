"""Security on/off settings must be real booleans after loading, and typos must stop startup."""

import copy
from pathlib import Path

import pytest
import redis.asyncio
import yaml
from config.config_manager import _normalize_security_flags, clear_config_cache, load_config
from services.cache_backends.redis_provider import RedisCacheProvider
from utils.tls_utils import elasticsearch_tls_options, resolve_tls_verification

REPO_ROOT = Path(__file__).parents[3]

FLAGS = [
    "auth.admin_ip_allowlist.enabled",
    "security.rate_limiting.enabled",
    "security.admin_rate_limiting.enabled",
    "security.throttling.enabled",
    "internal_services.audit.enabled",
    "internal_services.audit.admin_events.enabled",
    "internal_services.elasticsearch.verify_certs",
    "internal_services.redis.use_ssl",
    "internal_services.redis.verify_certs",
]


def config_with(setting, value):
    for key in reversed(setting.split(".")):
        value = {key: value}
    return value


@pytest.mark.parametrize("setting", FLAGS)
@pytest.mark.parametrize("value, expected", [
    (True, True), ("true", True), (" True\n", True), ("yes", True), ("on", True), (1, True), ("1", True),
    (False, False), ("false", False), (" FALSE ", False), ("no", False), ("n", False), ("off", False), (0, False),
])
def test_recognized_values_become_booleans(setting, value, expected):
    config = config_with(setting, value)
    _normalize_security_flags(config)
    assert config == config_with(setting, expected)


@pytest.mark.parametrize("setting", FLAGS)
@pytest.mark.parametrize("value", ["ture", "enabled", "", "  ", 2, [], {}])
def test_unrecognized_values_are_rejected(setting, value):
    with pytest.raises(RuntimeError, match=f"{setting}: unrecognized value.*Use true or false"):
        _normalize_security_flags(config_with(setting, value))


@pytest.mark.parametrize("config", [
    {}, {"security": None}, {"security": {"throttling": None}}, {"internal_services": {"audit": {}}},
])
def test_absent_settings_are_left_alone(config):
    before = copy.deepcopy(config)
    _normalize_security_flags(config)
    assert config == before


def test_null_counts_as_absent():
    config = config_with("security.admin_rate_limiting.enabled", None)
    _normalize_security_flags(config)
    assert config == {"security": {"admin_rate_limiting": {}}}


@pytest.mark.parametrize("value", [{}, {"use_ssl": None, "verify_certs": None}])
def test_missing_or_null_tls_settings_use_the_safe_defaults(value):
    """redis.use_ssl defaults to false; verify_certs defaults to true for both services."""
    config = {"internal_services": {
        "redis": {"enabled": True, **value},
        "elasticsearch": {"node": "https://localhost:9200", **{k: v for k, v in value.items() if k != "use_ssl"}},
    }}
    _normalize_security_flags(config)
    services = config["internal_services"]
    assert resolve_tls_verification(services["redis"], "redis") == (True, None)
    assert elasticsearch_tls_options(services["elasticsearch"]) == {"verify_certs": True}

    RedisCacheProvider.clear_cache()
    config["internal_services"]["cache"] = {"enabled": True, "provider": "redis"}
    provider = RedisCacheProvider(config)
    RedisCacheProvider.clear_cache()
    assert provider.client.connection_pool.connection_class is redis.asyncio.Connection


@pytest.mark.parametrize("path", ["config/config.yaml", "install/default-config/config.yaml"])
def test_shipped_configs_keep_tls_off_and_verification_on(path):
    services = yaml.safe_load((REPO_ROOT / path).read_text())["internal_services"]
    assert services["redis"]["use_ssl"] is False
    assert services["redis"]["verify_certs"] is True
    assert services["elasticsearch"]["verify_certs"] is True


def test_invalid_redis_tls_settings_are_rejected_even_if_redis_is_disabled():
    with pytest.raises(RuntimeError, match="internal_services.redis.use_ssl"):
        _normalize_security_flags({"internal_services": {"redis": {"enabled": False, "use_ssl": ""}}})


def test_other_settings_are_not_validated():
    config = {"security": {"headers": {"enabled": "ture"}}, "files": {"enabled": "ture"}}
    _normalize_security_flags(config)
    assert config == {"security": {"headers": {"enabled": "ture"}}, "files": {"enabled": "ture"}}


def test_load_config_applies_it_after_environment_variables(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({
        "auth": {"default_admin_password": "x"},
        "security": {"throttling": {"enabled": "${PERF_TEST_THROTTLING}"}},
    }))
    try:
        monkeypatch.setenv("PERF_TEST_THROTTLING", " true ")
        clear_config_cache()
        assert load_config(str(path))["security"]["throttling"]["enabled"] is True

        for value in ("ture", ""):
            monkeypatch.setenv("PERF_TEST_THROTTLING", value)
            clear_config_cache()
            with pytest.raises(RuntimeError, match="security.throttling.enabled: unrecognized value"):
                load_config(str(path))
    finally:
        clear_config_cache()
