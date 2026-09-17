"""录制走本机 Chrome 的回归。

锁住三件「错了不会立刻报错、只会在用户点下去时才炸」的事：

1. `browser_channel` 空串**不能**拼成 `--channel=`。codegen 会拿空串去找一个叫空串的
   发行版并直接退出——症状是「点了录制，浏览器闪一下就没了」，和改动前的默认行为
   完全不同却又不报错。
2. `RecordingStartIn.browser_channel` 必须有默认值。浏览器里缓存着旧 JS 的前端不会带
   这个字段，没默认值就是 422，用户看到的是「录制坏了」。
3. 真的能拉起本机 Chrome。只断言参数拼对了不够——命令拼对而浏览器起不来是最常见的情况。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.real_machine

from app.api.v1.testdesign import RECORD_CHANNELS, RecordingStartIn
from app.core import process_tree
from app.services import browser_recorder


@pytest.fixture
def captured(monkeypatch):
    """截下 Popen 的 argv，不真的起进程。"""
    seen: dict = {}

    class FakeProcess:
        returncode = None

        def poll(self):
            return None  # 一直活着 → 探活通过

        def wait(self, timeout=None):
            return 0

    def fake_popen(command, **kwargs):
        seen["command"] = command
        seen["kwargs"] = kwargs
        return FakeProcess()

    monkeypatch.setattr(browser_recorder.subprocess, "Popen", fake_popen)
    return seen


def test_default_keeps_the_bundled_chromium(captured):
    """不传 channel 时命令行里绝不能出现 --channel（保持改动前的行为）。"""
    browser_recorder.start_recording(1, "用例", "https://example.com")
    command = captured["command"]
    assert not any(str(part).startswith("--channel") for part in command)
    assert command[-1] == "https://example.com", "URL 必须是最后一个位置参数"


def test_empty_channel_is_not_passed_as_blank(captured):
    """空串当真拼成 `--channel=` 会让 codegen 去找一个叫空串的发行版。"""
    browser_recorder.start_recording(1, "用例", "https://example.com", "")
    assert not any("--channel" in str(part) for part in captured["command"])


@pytest.mark.parametrize("channel", ["chrome", "msedge"])
def test_local_channel_is_passed_through(captured, channel):
    browser_recorder.start_recording(1, "用例", "https://example.com", channel)
    command = captured["command"]
    assert f"--channel={channel}" in command
    # 顺序要求：--channel 在 URL 之前，否则 codegen 会把它当成第二个 URL
    assert command.index(f"--channel={channel}") < command.index("https://example.com")


def test_request_model_defaults_the_channel():
    """旧前端不带这个字段，没默认值就是 422。"""
    payload = RecordingStartIn(project_id=1, name="n", url="https://x.com")
    assert payload.browser_channel == ""


def test_allowed_channels_are_exactly_three():
    assert RECORD_CHANNELS == {"", "chrome", "msedge"}


def test_output_path_stays_absolute(captured):
    """--output 必须是绝对路径：node driver 会按它自己的 cwd 再解析一次。"""
    browser_recorder.start_recording(1, "用例", "https://example.com", "chrome")
    output = next(p for p in captured["command"] if str(p).startswith("--output="))
    assert Path(str(output).split("=", 1)[1]).is_absolute()


# ── 真机验证：本机 Chrome 到底能不能被 codegen 拉起来 ──

def _chrome_present() -> bool:
    return bool(shutil.which("chrome")) or Path(
        r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    ).exists()


@pytest.mark.skipif(not _chrome_present(), reason="本机没装 Chrome")
def test_codegen_really_accepts_channel_chrome(tmp_path):
    """只断言参数拼对了不够——命令对但浏览器起不来才是最常见的失败。

    起真的 codegen，2 秒后杀掉：活过 2 秒就说明 Chrome 被成功拉起。
    """
    output = tmp_path / "rec.py"
    process = subprocess.Popen(
        [sys.executable, "-m", "playwright", "codegen", "--target=python-pytest",
         f"--output={output}", "--channel=chrome", "about:blank"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        try:
            out, _ = process.communicate(timeout=6)
            pytest.fail(
                f"codegen 带 --channel=chrome 提前退出（码 {process.returncode}）："
                f"{out.decode('utf-8', 'replace')[-500:]}"
            )
        except subprocess.TimeoutExpired:
            pass  # 还活着 = Chrome 起来了，这才是期望结果
    finally:
        process_tree.kill_tree(process)


# ── 录制器面板（Inspector）：那个 about:blank 页签 ──

def test_inspector_is_disabled(captured):
    """不关面板，codegen 会另起一个 `--app=data:text/html,` 实例，启动 URL 是 about:blank。

    用户看到的就是「怎么多了个空白页签」。实测自带内核与本机 Chrome 都会出现，与
    --channel 无关，所以只能靠这个环境变量关掉。
    """
    browser_recorder.start_recording(1, "用例", "https://example.com")
    env = captured["kwargs"].get("env")
    assert env is not None, "必须显式传 env，否则子进程继承不到这个开关"
    assert env.get("PW_CODEGEN_NO_INSPECTOR") == "1"


def test_child_env_keeps_the_rest_of_the_environment(captured):
    """只传一个变量会把 PATH / SystemRoot 一起抹掉，Windows 上 python 子进程直接起不来。"""
    browser_recorder.start_recording(1, "用例", "https://example.com")
    env = captured["kwargs"]["env"]
    for key in os.environ:
        assert key in env, f"环境变量 {key} 被丢掉了"


def test_env_does_not_leak_into_the_parent_process(captured):
    """改的是子进程的 env 副本，不能污染后端自己的 os.environ。"""
    had = "PW_CODEGEN_NO_INSPECTOR" in os.environ
    browser_recorder.start_recording(1, "用例", "https://example.com")
    assert ("PW_CODEGEN_NO_INSPECTOR" in os.environ) == had
