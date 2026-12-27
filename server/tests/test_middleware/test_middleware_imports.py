"""
Tests that middleware loads, and that ORBIT won't start without its security middleware.

Every middleware must load when only server/ is importable, as with
`python server/main.py`. Imports written as `server.middleware...` also need
the repo root on PYTHONPATH.
"""

import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI

from config.middleware_configurator import MiddlewareConfigurator

SERVER_DIR = Path(__file__).resolve().parents[2]

ALL_ENABLED = {
    'performance': {'compression': {'enabled': True}, 'etag_caching': {'enabled': True}},
    'internal_services': {
        'cache': {'enabled': True, 'provider': 'sqlite'},
        'audit': {'enabled': True, 'admin_events': {'enabled': True}},
    },
    'security': {'rate_limiting': {'enabled': True}, 'throttling': {'enabled': True}},
}

ALL_DISABLED = {
    'internal_services': {'audit': {'enabled': True, 'admin_events': {'enabled': False}}},
    'security': {
        'rate_limiting': {'enabled': False},
        'admin_rate_limiting': {'enabled': False},
        'throttling': {'enabled': False},
    },
}

SCRIPT = f"""
import logging
from fastapi import FastAPI
from config.middleware_configurator import MiddlewareConfigurator

app = FastAPI()
MiddlewareConfigurator.configure_middleware(app, {ALL_ENABLED!r}, logging.getLogger('test'))
print(' '.join(m.cls.__name__ for m in app.user_middleware))
"""


def test_all_middleware_loads_without_repo_root_on_path():
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    result = subprocess.run([sys.executable, "-c", SCRIPT], cwd=SERVER_DIR, env=env,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    loaded = set(result.stdout.split())
    expected = {
        "AdminIpAllowlistMiddleware", "AdminAuditMiddleware", "MetricsMiddleware", "RateLimitMiddleware",
        "AdminRateLimitMiddleware", "ThrottleMiddleware", "SelectiveGZipMiddleware", "ETagMiddleware",
    }
    assert expected - loaded == set(), result.stderr


def configure(config):
    MiddlewareConfigurator.configure_middleware(FastAPI(), config, logging.getLogger("test"))


@pytest.mark.parametrize("module, setting", [
    ("rate_limit_middleware", "security.rate_limiting.enabled"),
    ("throttle_middleware", "security.throttling.enabled"),
    ("admin_audit_middleware", "internal_services.audit.admin_events.enabled"),
])
def test_startup_fails_if_enabled_security_middleware_cannot_load(module, setting, monkeypatch):
    monkeypatch.setitem(sys.modules, f"middleware.{module}", None)  # makes the import fail
    with pytest.raises(RuntimeError, match=f"Refusing to start.*set {setting} to false"):
        configure(ALL_ENABLED)
    configure(ALL_DISABLED)


@pytest.mark.parametrize("feature", ["rate_limiting", "throttling"])
@pytest.mark.parametrize("cache, cache_setting", [
    ({"cache": {"enabled": False, "provider": "sqlite"}}, "internal_services.cache.enabled"),
    ({"cache": {"enabled": True, "provider": "redis"}, "redis": {"enabled": False}}, "internal_services.redis.enabled"),
    ({}, "internal_services.redis.enabled"),  # redis is the default provider, and off by default
])
def test_startup_fails_if_enabled_protection_has_no_cache(feature, cache, cache_setting):
    with pytest.raises(RuntimeError) as error:
        configure({"internal_services": cache, "security": {feature: {"enabled": True}}})
    assert cache_setting in str(error.value)
    assert f"set security.{feature}.enabled to false" in str(error.value)

    configure({"internal_services": cache, "security": {feature: {"enabled": False}}})


def loaded_middleware(rate_limiting, throttling, admin_rate_limiting, admin_events, cache):
    app = FastAPI()
    MiddlewareConfigurator.configure_middleware(app, {
        "internal_services": {
            "cache": {"enabled": cache, "provider": "sqlite"},
            "audit": {"enabled": "true", "admin_events": {"enabled": admin_events}},
        },
        "security": {
            "rate_limiting": {"enabled": rate_limiting},
            "throttling": {"enabled": throttling},
            "admin_rate_limiting": {"enabled": admin_rate_limiting},
        },
    }, logging.getLogger("test"))
    return {m.cls.__name__ for m in app.user_middleware}


SWITCHABLE = {"RateLimitMiddleware", "ThrottleMiddleware", "AdminRateLimitMiddleware", "AdminAuditMiddleware"}


@pytest.mark.parametrize("off", ["false", "False", "no", "0", "off"])
def test_string_false_disables_protections_and_needs_no_cache(off):
    assert not SWITCHABLE & loaded_middleware(off, off, off, off, cache="false")


def test_string_true_enables_protections_and_needs_a_cache():
    assert loaded_middleware("true", "true", "true", "true", cache="true") >= SWITCHABLE
    for flags in (("true", "false"), ("false", "true")):
        with pytest.raises(RuntimeError, match="needs a cache"):
            loaded_middleware(*flags, "true", "true", cache="false")


def test_startup_fails_if_admin_rate_limiting_cannot_load(monkeypatch):
    monkeypatch.setitem(sys.modules, "middleware.rate_limit_middleware", None)
    with pytest.raises(RuntimeError, match="set security.admin_rate_limiting.enabled to false"):
        configure({})  # on by default


def test_startup_fails_without_ip_allowlist_even_when_it_is_off(monkeypatch):
    monkeypatch.setitem(sys.modules, "middleware.admin_ip_allowlist_middleware", None)
    with pytest.raises(RuntimeError, match="admin IP allowlist could not be loaded"):
        configure(ALL_DISABLED)


@pytest.mark.parametrize("module", ["metrics_middleware", "compression_middleware", "etag_middleware"])
def test_startup_continues_without_non_security_middleware(module, monkeypatch):
    monkeypatch.setitem(sys.modules, f"middleware.{module}", None)
    configure(ALL_ENABLED)
