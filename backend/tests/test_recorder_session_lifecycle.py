"""录制会话的生命周期收尾（不起真进程）：日志清理 + 限额占坑。

真起一场录制要真浏览器与真内核（见 test_recording_api.py），这里只钉住两件
**不依赖子进程**的收尾纪律：
* 会话被清扫时连它的 `recording-<id>.log` 一起删掉，别让临时目录无限堆积；
* 并发限额检查与占坑在同一段锁内完成（占坑靠 status=starting 计入 alive），
  否则两发并排 start 会双双通过限额检查。
"""
from __future__ import annotations

from app.services import browser_recorder as br


def _mk_session(tmp_path, sid="abc123", status="stopped"):
    log = tmp_path / f"recording-{sid}.log"
    log.write_bytes(b"some log tail\n")
    s = br.Session(
        id=sid,
        project_id=1,
        name="流程",
        url="http://x",
        started_at=0.0,
        status=status,
    )
    s.log_path = log
    return s, log


def test_delete_log_removes_file_and_clears_path(tmp_path):
    s, log = _mk_session(tmp_path)
    assert log.is_file()
    br._delete_log(s)
    assert not log.exists()
    assert s.log_path is None


def test_delete_log_is_idempotent(tmp_path):
    s, log = _mk_session(tmp_path)
    br._delete_log(s)
    # 第二次：path 已置 None，纯 no-op，不该抛
    br._delete_log(s)
    assert s.log_path is None


def test_delete_log_survives_missing_file(tmp_path):
    s, log = _mk_session(tmp_path)
    log.unlink()  # 文件先没了（比如被别的清理删过）
    br._delete_log(s)  # missing_ok：不抛
    assert s.log_path is None


def test_starting_session_counts_as_live(monkeypatch):
    """占坑靠 status=starting 就计入 alive —— 这是限额 TOCTOU 修复的地基：
    start() 在锁内把 status=starting 的占位塞进 _sessions 后，它必须立刻被
    后续并发 start 的存活计数看见。"""
    s = br.Session(
        id="s1", project_id=1, name="n", url="u", started_at=0.0, status="starting"
    )
    assert s.alive is True
    s.status = "ready"
    assert s.alive is True
    s.status = "stopped"
    assert s.alive is False
    s.status = "error"
    assert s.alive is False


def test_steps_are_cached_by_actions_version():
    """状态轮询每拍都调 _steps：动作没变时必须命中缓存（同一对象），别每拍重跑解析；
    actions_version 一变（有新动作/改 popup_after）就重算并刷新缓存。"""
    s = br.Session(id="c1", project_id=1, name="n", url="u", started_at=0.0)

    first = br._steps(s)
    assert s._steps_cache_version == s.actions_version  # 已落缓存
    second = br._steps(s)
    assert second is first  # 版本没变 → 命中缓存，返回同一对象（没重跑解析）

    # 模拟 _handle_action 里的一次动作变更：版本 +1 应让缓存失效、重算。
    s.actions_version += 1
    third = br._steps(s)
    assert third is not first
    assert s._steps_cache_version == s.actions_version
