"""Workers need longer than uvicorn's default 5s to import the app before they answer health checks."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

import uvicorn

from inference_server import WORKER_HEALTHCHECK_TIMEOUT, InferenceServer


def test_multi_worker_mode_extends_the_healthcheck_timeout(monkeypatch):
    # run() sets these; registering them here restores them afterwards
    monkeypatch.setenv("OIS_CONFIG_PATH", "")
    monkeypatch.setenv("ORBIT_SUPERVISOR_PID", "")
    server = SimpleNamespace(
        config={"general": {"port": 3000}, "performance": {"workers": 2}},
        config_path="config.yaml",
        logger=Mock(),
    )
    with patch.object(uvicorn.Config, "bind_socket"), patch("uvicorn.supervisors.Multiprocess") as supervisor:
        InferenceServer.run(server)

    config = supervisor.call_args.args[0]
    assert config.workers == 2
    assert config.timeout_worker_healthcheck == WORKER_HEALTHCHECK_TIMEOUT > 5
