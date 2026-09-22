"""录制链路冒烟：真起一次会话，点一下、打几个字，断言画面/动作/脚本都对。

**为什么必须真跑**：这条链路跨了三层不属于同一个进程的东西 —— 后端的会话管理器、
`recorder_bridge` 子进程（自带一个 chromium 与 CDP）、注入到页面里的采集脚本。任何一层
的名称/字段对不上（比如候选定位器的键名、`ready` 的字段、CDP 的 `Input.*` 参数）都不会
有静态检查报错，只会在用户点下「开始录制」时表现成一片空白。

跑法（必须在 backend 目录下，脚本自己会切过去）：

    PYTHONPATH= venv/Scripts/python.exe tools/recorder_smoke.py     # Linux: venv/bin/python
    PYTHONPATH= F:/Prism/venv/Scripts/python.exe tools/recorder_smoke.py

失败先看它打印出来的会话日志尾巴 —— bridge 的全部报错都落在那儿。
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_BACKEND_ROOT))

from app.services import browser_recorder  # noqa: E402
from app.services.codegen_parser import parse_codegen_script  # noqa: E402

VIEWPORT = (1280, 720)
# 视口坐标是绝对的（页面用 absolute 定位），所以这些点就是「按钮中央 / 输入框中央」
BUTTON_POINT = (100, 60)
INPUT_POINT = (100, 130)
TYPED = "abc"

FIXTURE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>录制冒烟</title>
<style>
  body { margin: 0; font-family: sans-serif; }
  #btn { position: absolute; left: 40px; top: 40px; width: 160px; height: 48px; }
  #btn:hover { background: #ffd; }
  #name { position: absolute; left: 40px; top: 120px; width: 240px; height: 36px; }
  #echo { position: absolute; left: 40px; top: 180px; }
</style></head>
<body>
  <!-- data-testid 是候选优先级的第一位：脚本里出现 [data-testid="go-btn"] 才说明
       候选顺序没被别的（更弱的）候选顶掉 -->
  <button id="btn" data-testid="go-btn" onclick="clicked()">登录</button>
  <input id="name" placeholder="请输入用户名" oninput="echo()">
  <p id="echo">未操作</p>
<script>
  function clicked() {
    document.getElementById('btn').textContent = '已登录';
    document.getElementById('echo').textContent = '点过了';
  }
  function echo() {
    document.getElementById('echo').textContent = '输入：' + document.getElementById('name').value;
  }
</script>
</body></html>
"""


def _fixture_url() -> str:
    """fixture 落系统临时目录，用 file:// 打开（不依赖任何网络与被测系统）。"""
    path = browser_recorder._sessions_dir() / "smoke-page.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(FIXTURE, encoding="utf-8")
    return path.as_uri()


def _wait_for(predicate, timeout: float, what: str):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.1)
    raise AssertionError(f"等待超时（{timeout:.0f}s）：{what}")


def _click(x: int, y: int) -> list[dict]:
    return [
        {"type": "mouse", "action": "move", "x": x, "y": y},
        {"type": "mouse", "action": "down", "x": x, "y": y, "button": "left", "clickCount": 1},
        {"type": "mouse", "action": "up", "x": x, "y": y, "button": "left", "clickCount": 1},
    ]


def _log_tail(session) -> str:
    return browser_recorder.read_log_tail(session.log_path, 2000)


def main() -> int:
    os.chdir(_BACKEND_ROOT)  # `.env` 与 `-m app.runner.recorder_bridge` 都以它为基准
    url = _fixture_url()
    session = browser_recorder.start(project_id=1, name="冒烟-登录", url=url)
    print(f"[ok] 会话就绪 id={session.id} viewport={session.viewport}")
    try:
        assert session.viewport == {"width": VIEWPORT[0], "height": VIEWPORT[1]}, session.viewport

        # 1) 画面：CDP 只在画面变化时出帧，所以先等第一帧（页面首次绘制）
        first = _wait_for(lambda: browser_recorder.latest_frame(session.id, 0), 20, "第一帧画面")
        seq, frame = first
        assert frame[:2] == b"\xff\xd8", f"不是 JPEG：{frame[:8]!r}"
        print(f"[ok] 画面 seq={seq} {len(frame)} 字节（JPEG）")

        # 2) 输入：点按钮 → 再点输入框 → 打三个字
        accepted = browser_recorder.submit_input(session.id, _click(*BUTTON_POINT))
        assert accepted == 3, accepted
        accepted = browser_recorder.submit_input(session.id, _click(*INPUT_POINT))
        assert accepted == 3, accepted
        assert browser_recorder.submit_input(
            session.id, [{"type": "text", "text": TYPED}]
        ) == 1, "文本输入没被接受"

        # 3) 动作：点击有 220ms 延迟上报、输入有 500ms 空闲合并，等步骤出现
        info = _wait_for(
            lambda: (lambda i: i if i["step_count"] >= 3 else None)(browser_recorder.info(session.id)),
            20,
            "三步动作（goto/click/fill）",
        )
        print(f"[ok] 步骤 {info['step_count']} 条：" + " | ".join(s["title"] for s in info["steps"]))

        # 4) 画面确实跟着变了（点按钮会改文本 → 重绘 → 新帧）
        second = _wait_for(
            lambda: browser_recorder.latest_frame(session.id, seq), 10, "点击后的新帧"
        )
        assert second[0] > seq, second[0]
        print(f"[ok] 点击后新帧 seq={second[0]}")

        # 5) 脚本：由动作纯函数生成，且能被执行侧解析回同样的步骤
        session, script = browser_recorder.stop(session.id)
        parsed = parse_codegen_script(script)
        assert not parsed.warnings, parsed.warnings
        # 两次点发生在**不同**元素上、相隔几毫秒：两次都得留下。前一次的 220ms 延迟里若被
        # 后一次顶掉，这里就会少一个 click —— 那是采集侧真掉过一次的 bug。
        actions = [step.action for step in parsed.steps]
        assert actions == ["goto", "click", "click", "fill"], actions
        clicks = [step.locator.locator_value for step in parsed.steps if step.action == "click"]
        # 候选优先级：按钮带 data-testid，就该用它（回落到 #btn 说明优先级被顶掉了）
        assert clicks == ['[data-testid="go-btn"]', "#name"], clicks
        assert parsed.steps[-1].value == TYPED, parsed.steps[-1].value
        out = browser_recorder._sessions_dir() / "smoke-recording.py"
        out.write_text(script, encoding="utf-8")
        print(f"[ok] 脚本 {len(parsed.steps)} 步，已写到 {out}")
    except BaseException:
        print("---- 会话日志（尾部）----")
        print(_log_tail(session))
        raise
    finally:
        browser_recorder.close_all()
    assert session.process is not None and session.process.poll() is not None, "录制进程没收干净"
    print("[ok] 录制进程已退出，冒烟通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
