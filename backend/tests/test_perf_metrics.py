from unittest.mock import AsyncMock

import httpx
import pytest

from app.api.v1.perf import PlanIn, PlanMetricsUpdate, create_plan, update_plan_metrics
from app.core.exceptions import BadRequestError
from app.services import perf_metrics


@pytest.mark.parametrize("url", [
    "ftp://metrics.invalid/", "http://user:pass@metrics.invalid/",
    "http://metadata.google.internal/", "http://169.254.1.1/",
    "http://[fe80::1]/", "http://[::ffff:169.254.1.1]/",
    "http://[fd00:ec2::254]/", "http://[fd20:ce::254]/", "http://100.100.100.200/",
])
def test_rejects_unsafe_urls(url, monkeypatch):
    with pytest.raises(ValueError):
        perf_metrics.validate_metrics_url(url)
    monkeypatch.setattr(perf_metrics.socket, "getaddrinfo", lambda *a, **kw: pytest.fail("resolved rejected URL"))
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: pytest.fail("requested rejected URL"))
    assert perf_metrics.collect_cpu(url) is None


@pytest.mark.parametrize("host", ["192.168.10.5", "127.0.0.1", "metrics.internal"])
def test_accepts_internal_metrics(host):
    assert perf_metrics.validate_metrics_url(f"http://{host}:9100/cpu").host == host


def test_rejects_hostname_resolving_to_blocked_address(monkeypatch):
    monkeypatch.setattr(perf_metrics.socket, "getaddrinfo", lambda *a, **kw: [(0, 0, 0, "", ("169.254.1.1", 0))])
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: pytest.fail("requested blocked address"))
    assert perf_metrics.collect_cpu("http://metrics.invalid/") is None


@pytest.mark.parametrize("status,expected,scheme", [(200, 12.34, "http"), (302, None, "http"), (200, 12.34, "https")])
def test_cpu_request_pins_ip_and_preserves_host_and_sni(monkeypatch, status, expected, scheme):
    monkeypatch.setattr(perf_metrics.socket, "getaddrinfo", lambda *a, **kw: [(0, 0, 0, "", ("192.168.10.5", 0))])

    class Client:
        def __init__(self, **kwargs):
            assert kwargs == {"timeout": 3.0, "follow_redirects": False, "trust_env": False}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def send(self, request):
            assert request.url.host == "192.168.10.5"
            assert request.url.path == "/cpu"
            assert request.headers["host"] == "metrics.invalid:9100"
            assert request.extensions["sni_hostname"] == "metrics.invalid"
            return httpx.Response(
                status,
                json={"cpu": 12.34},
                headers={"Location": "http://metrics.invalid/other"},
                request=request,
            )

    monkeypatch.setattr(httpx, "Client", Client)
    assert perf_metrics.collect_cpu(f"{scheme}://metrics.invalid:9100/cpu") == expected


@pytest.mark.asyncio
async def test_plan_writes_share_validation():
    db = AsyncMock()
    bad = "http://169.254.1.1/"
    with pytest.raises(BadRequestError):
        await create_plan(PlanIn(project_id=1, name="Test", metrics_url=bad), None, db)
    with pytest.raises(BadRequestError):
        await update_plan_metrics(1, PlanMetricsUpdate(metrics_url=bad), None, db)
    db.flush.assert_not_awaited()
