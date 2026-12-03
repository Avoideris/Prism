from __future__ import annotations

import multiprocessing as mp
from multiprocessing.connection import wait
from time import monotonic
from typing import Any, Callable

from .config import DBMSConfig


def _entry(pipe: Any, operation: Callable[[DBMSConfig, dict], Any],
           config: DBMSConfig, payload: dict) -> None:
    try:
        pipe.send({"status": "ok", "data": operation(config, payload)})
    except Exception as exc:
        pipe.send({"status": "error", "error": str(exc)})
    finally:
        pipe.close()


def _stop(process: Any) -> None:
    if process.is_alive():
        process.terminate()
    process.join(timeout=0.3)
    if process.is_alive():
        process.kill()
        process.join(timeout=0.3)


def run_targets(configs: list[DBMSConfig], operation: Callable[[DBMSConfig, dict], Any],
                payload: dict, *, timeout_seconds: float = 30) -> dict[str, dict]:
    if not 0 < timeout_seconds <= 3600:
        raise ValueError("timeout_seconds must be between 0 and 3600")
    if len(configs) > 16:
        raise ValueError("At most 16 databases may be tested together")
    context = mp.get_context("spawn")
    pending: dict[str, tuple[Any, Any, float]] = {}
    results: dict[str, dict] = {}
    try:
        for config in configs:
            parent, child = context.Pipe(duplex=False)
            process = context.Process(target=_entry, args=(child, operation, config, payload),
                                      daemon=True)
            try:
                process.start()
            except Exception:
                parent.close()
                child.close()
                raise
            child.close()
            pending[config.name] = (process, parent, monotonic() + timeout_seconds)

        while pending:
            now = monotonic()
            channels = [pipe for _, pipe, _ in pending.values()]
            ready = wait(channels, timeout=max(0, min(deadline for _, _, deadline in pending.values()) - now))
            for name, (process, pipe, deadline) in list(pending.items()):
                if pipe in ready:
                    try:
                        results[name] = pipe.recv()
                    except (EOFError, OSError):
                        results[name] = {"status": "error", "error": "Database worker exited without a result"}
                elif monotonic() >= deadline:
                    results[name] = {"status": "timeout", "error": f"Target exceeded {timeout_seconds:g}s"}
                else:
                    continue
                _stop(process)
                pipe.close()
                del pending[name]
    finally:
        for process, pipe, _ in pending.values():
            _stop(process)
            pipe.close()
    return results