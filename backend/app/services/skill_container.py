"""HTTP client for the private, fixed-policy Skill container broker."""
from __future__ import annotations

import httpx

from app.config import settings


async def run_skill(payload: dict, *, timeout_seconds: int) -> dict:
    """Run a validated Skill contract; broker accepts no Docker flags from callers."""
    timeout = httpx.Timeout(timeout_seconds + 45, connect=5.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(f"{settings.SKILL_RUNNER_URL.rstrip('/')}/run", json=payload)
        response.raise_for_status()
        data = response.json()
    if not isinstance(data, dict) or "error" in data:
        raise RuntimeError(data.get("error", "技能执行器返回无效响应") if isinstance(data, dict) else "技能执行器返回无效响应")
    if not isinstance(data.get("output"), str) or not isinstance(data.get("artifacts"), list):
        raise RuntimeError("技能执行器返回无效响应")
    return data
