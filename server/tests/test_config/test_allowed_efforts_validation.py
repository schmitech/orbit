"""Unusable allowed_efforts lists are dropped when adapter configs load or reload."""

import pytest

from services.config.adapter_config_manager import AdapterConfigManager


def _config(adapter):
    return {"adapters": [{"name": "chat", "enabled": True, **adapter}]}


def _load(adapter, reload):
    if not reload:
        return AdapterConfigManager(_config(adapter)).get("chat")
    manager = AdapterConfigManager({"adapters": []})
    manager.reload_from_config(_config(adapter))
    return manager.get("chat")


@pytest.mark.parametrize("reload", [False, True])
@pytest.mark.parametrize("efforts, kept", [
    (["low", "high"], True),
    ("low", False),
    (["low", ""], False),
    ([False, "high"], False),  # unquoted `off`/`no` in YAML
])
def test_malformed_lists_are_dropped(efforts, kept, reload):
    cfg = _load({
        "inference_provider": "openai",
        "allowed_efforts": efforts,
        "allowed_models": [{"name": "m", "provider": "p", "model": "m", "allowed_efforts": efforts}],
    }, reload)
    assert ("allowed_efforts" in cfg) is kept
    assert ("allowed_efforts" in cfg["allowed_models"][0]) is kept


def test_adapter_level_list_requires_inference_provider():
    entry = {"name": "m", "provider": "p", "model": "m", "allowed_efforts": ["low"]}
    cfg = _load({"allowed_efforts": ["low"], "allowed_models": [entry]}, reload=False)
    assert "allowed_efforts" not in cfg
    assert cfg["allowed_models"][0]["allowed_efforts"] == ["low"]
