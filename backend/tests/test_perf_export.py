from datetime import datetime
import io
import json
from types import SimpleNamespace
import zipfile

import pytest

from app.api.v1 import perf
from app.models.execution import PerfPlan, PerfResult, PerfThreadGroup


@pytest.mark.asyncio
async def test_export_zip_excludes_ssh_secrets_and_key_path(monkeypatch):
    password_marker = "synthetic-password-must-not-export"
    key_path_marker = "/synthetic/private/key-path-must-not-export"
    result = SimpleNamespace(
        id=17, plan_id=3, group_id=9, status="done", metrics="{}",
        config_snapshot=None, created_at=datetime.now()
    )
    plan = SimpleNamespace(
        name="plan", metrics_url=None, ssh_host="load-target.invalid", ssh_port=2222,
        ssh_username="runner", ssh_password_encrypted=password_marker, ssh_key_path=key_path_marker,
    )
    group = SimpleNamespace(
        name="group", users=2, duration_sec=60, spawn_rate=1, rps=None, stages=None, param_dataset_id=None,
        sla_tps=None, sla_p95_ms=None, sla_error_rate=None,
    )

    class FakeDB:
        async def get(self, model, _id):
            return {PerfResult: result, PerfPlan: plan, PerfThreadGroup: group}[model]

    def forbidden_snapshot(_plan):
        raise AssertionError("export must not call the secret-bearing execution snapshot")

    monkeypatch.setattr(perf, "_ssh_snapshot", forbidden_snapshot)
    response = await perf.export_result(17, db=FakeDB())
    with zipfile.ZipFile(io.BytesIO(response.body)) as archive:
        config_bytes = archive.read("config.json")
        config = json.loads(config_bytes)

    assert config["ssh"] == {"host": "load-target.invalid", "port": 2222, "username": "runner"}
    assert config["config_source"] == "current_config_fallback"
    assert password_marker.encode() not in config_bytes
    assert key_path_marker.encode() not in config_bytes


def test_run_snapshot_allowlists_ssh_fields():
    from app.services.perf_runs import export_config

    password_marker = "snapshot-password-must-not-persist"
    key_path_marker = "/snapshot/private/key-path-must-not-persist"
    plan = SimpleNamespace(
        name="plan", metrics_url=None, ssh_host="load-target.invalid", ssh_port=2222,
        ssh_username="runner", ssh_password_encrypted=password_marker, ssh_key_path=key_path_marker,
    )
    group = SimpleNamespace(name="group", param_dataset_id=4)
    config = export_config(
        plan, group, users=2, duration=60, spawn_rate=1, rps=None,
        stages=[], sla={"tps": None, "p95_ms": None, "error_rate": None},
    )
    serialized = json.dumps(config)
    assert config["ssh"] == {"host": "load-target.invalid", "port": 2222, "username": "runner"}
    assert password_marker not in serialized
    assert key_path_marker not in serialized
