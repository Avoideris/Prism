"""Guard runtime-critical Debian Compose settings against the main deployment."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def _compose(name: str) -> dict:
    return yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))


def test_debian_backend_forwards_proxy_and_distributed_perf_settings():
    main = _compose("docker-compose.yml")["services"]["backend"]["environment"]
    debian = _compose("docker-compose.debian.yml")["services"]["backend"]["environment"]
    keys = {
        "HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "NO_PROXY", "no_proxy",
        "PERF_ENGINE", "PERF_MASTER_BIND_HOST", "PERF_MASTER_BIND_PORT",
        "PERF_WORKER_WAIT_SEC", "PERF_AGENT_REGISTER_TOKEN",
    }
    assert keys <= main.keys()
    assert {key: debian.get(key) for key in keys} == {key: main[key] for key in keys}


def test_debian_perf_worker_runs_worker_without_http_healthcheck():
    main = _compose("docker-compose.yml")["services"]["perf-worker"]
    debian = _compose("docker-compose.debian.yml")["services"]["perf-worker"]
    assert debian["command"] == main["command"]
    assert debian["healthcheck"] == {"disable": True}
