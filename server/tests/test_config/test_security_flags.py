"""Security on/off settings must be real booleans after loading, and typos must stop startup."""

import copy

import pytest
import yaml

from config.config_manager import _normalize_security_flags, clear_config_cache, load_config

FLAGS = [
    "auth.admin_ip_allowlist.enabled",
    "security.rate_limiting.enabled",
    "security.admin_rate_limiting.enabled",
    "security.throttling.enabled",
    "internal_services.audit.enabled",
    "internal_services.audit.admin_events.enabled",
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
