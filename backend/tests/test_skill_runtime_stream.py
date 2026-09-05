"""技能执行的流式契约测试。

用户症状：用技能（如 fund-manager-alpha 输入基金代码）时，整段跑完才一次性出现
全部输出，中间只有「思考中」，分不清是在干活还是卡死。根因有两层，两层都在
`_run_process` 里，且**两层都能让这些测试挂**：

1. 用 `subprocess.run` 等进程结束才拿 stdout —— 一行都流不出去；
2. 子进程 stdout 是管道时 Python 默认块缓冲 —— 就算这边逐行读也读不到东西。

所以这里不测「有没有输出」（那两种坏实现最终都有输出），而是测**到达时机**：
第一行必须在子进程还在 sleep 时就到手。
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

from app.services.skill_runtime import _run_process


def _script(tmp_path: Path, name: str, body: str) -> Path:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return path


async def test_lines_arrive_while_the_process_is_still_running(tmp_path):
    script = _script(
        tmp_path,
        "chatty.py",
        "import time\nprint('第一行')\ntime.sleep(1.2)\nprint('第二行')\n",
    )
    started = time.perf_counter()
    seen: list[tuple[str, float]] = []
    async for line in _run_process([sys.executable, str(script)], tmp_path):
        seen.append((line, time.perf_counter() - started))

    assert [line for line, _ in seen] == ["第一行", "第二行"]
    # 攒完再吐的实现里两行同一刻到达（间隔≈0）；真流式必须差出子进程那 1.2s
    assert seen[1][1] - seen[0][1] >= 0.8
    # 且第一行不能等到进程退出才到
    assert seen[0][1] < 1.0


async def test_exit_code_is_reported_after_the_partial_output(tmp_path):
    script = _script(
        tmp_path, "boom.py", "import sys\nprint('干到一半')\nsys.exit(3)\n"
    )
    status: dict = {}
    lines = [
        line
        async for line in _run_process([sys.executable, str(script)], tmp_path, status=status)
    ]
    assert lines == ["干到一半", "执行失败，退出码 3。"]
    assert status["returncode"] == 3


async def test_timeout_keeps_partial_output_and_marks_failure(tmp_path):
    script = _script(
        tmp_path, "hang.py", "import time\nprint('开工')\ntime.sleep(60)\n"
    )
    status: dict = {}
    lines = [
        line
        async for line in _run_process(
            [sys.executable, str(script)], tmp_path, timeout=2, status=status
        )
    ]
    assert lines[0] == "开工"
    assert lines[-1] == "执行超时，已终止任务。"
    # returncode 非 0 才会让 execute_skill 抛错、把会话记成 failed
    assert status["returncode"] == -1


async def test_abandoning_the_stream_kills_the_child(tmp_path):
    """客户端断开 / 点「停止」时子进程必须真的停。

    以前用 `asyncio.to_thread(subprocess.run, ...)`：取消只是丢掉这边的等待，
    技能会在后台一路跑到底，还继续打远端接口。
    """
    marker = tmp_path / "survived.txt"
    script = _script(
        tmp_path,
        "hang.py",
        "import sys, time, pathlib\n"
        "print('开工')\n"
        "time.sleep(2)\n"
        "pathlib.Path(sys.argv[1]).write_text('活着', encoding='utf-8')\n",
    )
    stream = _run_process([sys.executable, str(script), str(marker)], tmp_path)
    assert await stream.__anext__() == "开工"
    await stream.aclose()

    await asyncio.sleep(3.0)  # 超过子进程剩余的 sleep
    assert not marker.exists(), "放弃流之后子进程还在跑"
