"""接口资产 `body` 存储形态的解析口径（`app.core.body`）与发送方式的接线锁定。

历史偏移：`exec_engine.build_plan` 里写的是 `"body": _jload(a.body, None)`——**没解析**。
Body 页签选「表单」/「raw」时，库里存的是 `{"_t":"form"/"raw", …}` 这种平台内部包装对象，
于是被当 JSON 体原样发给被测接口；被测系统回的是语义无关的 400/422，真因不出现在任何一条
报文里。选「JSON」的存的就是裸文本，所以这条路在 JSON 上永远撞不出来。

调试端点（`POST /design/apis/debug`）一直是解析的，执行引擎一直不是——"调试能过"与
"执行能过"于是互相证明不了对方。本文件锁四件事：

1. 四种存储形态各自解析成什么 kind（并覆盖脏数据）；
2. `_t` 这套标记是**前后端契约**：前端 `serializeBody` 写出的标记后端全认（读 TS 源码钉）；
3. 两条路共用同一份实现（接线断言：谁把其中一处改回自己解析，这条红）；
4. kind 一路带到发送侧，决定用 httpx 的哪个关键字（`_split_body` 的行为见
   tests/test_api_runner.py，这里只钉"带没带上"）。
"""
from __future__ import annotations

import inspect
import json
import re
from pathlib import Path

import pytest

from app.core.body import KIND_CONTENT, KIND_DATA, KIND_JSON, KIND_NONE, parse_body_payload


def test_editor_body_types_map_to_httpx_keywords():
    """接口编辑器四种 Body 类型 → 四种发送方式。"""
    # 无
    assert parse_body_payload(None) == (KIND_NONE, None)
    assert parse_body_payload("   ") == (KIND_NONE, None)
    # JSON：存的是裸文本
    assert parse_body_payload('{"a":1}') == (KIND_JSON, {"a": 1})
    assert parse_body_payload("[1,2]") == (KIND_JSON, [1, 2])
    # 表单：KV 行数组 → urlencode 用的 dict
    form = json.dumps({"_t": "form", "content": "", "form": [
        {"key": "user", "value": "admin", "comment": "注释不上线"},
        {"key": "pwd", "value": "p@ss 1", "comment": ""},
    ]})
    assert parse_body_payload(form) == (KIND_DATA, {"user": "admin", "pwd": "p@ss 1"})
    # raw：原文
    assert parse_body_payload(json.dumps({"_t": "raw", "content": "<xml/>"})) == (
        KIND_CONTENT, "<xml/>",
    )


def test_raw_json_looking_content_stays_raw():
    """raw 里躲着一段合法 JSON 时仍是 content——猜成 JSON 就等于把用户的选择静默改掉。"""
    kind, data = parse_body_payload(json.dumps({"_t": "raw", "content": '{"a":1}'}))
    assert (kind, data) == (KIND_CONTENT, '{"a":1}')


def test_form_rows_drop_empty_keys_and_stringify():
    """空 key 行不上线（编辑器里的空行）；值一律字符串（urlencode 不接受别的）。"""
    form = json.dumps({"_t": "form", "form": [
        {"key": "", "value": "没名字"},
        {"key": "  ", "value": "只有空格"},
        {"key": "n", "value": 1},
        "不是对象",
    ]})
    assert parse_body_payload(form) == (KIND_DATA, {"n": "1"})
    # 一行都没有 → 空 dict，httpx 那边 falsy 会退化成不带体（与调试端点一致）
    assert parse_body_payload(json.dumps({"_t": "form", "form": []})) == (KIND_DATA, {})


def test_dirty_storage_never_leaks_internal_wrapper():
    """脏数据也不许把平台内部结构当请求体发出去。"""
    # 非 JSON 文本 → 原样发（XML / query string / 纯文本都走这条）
    assert parse_body_payload("a=1&b=2") == (KIND_CONTENT, "a=1&b=2")
    # JSON 页签里手写的东西不合法 → 发那段内容本身，让被测系统的报错指向真正的内容
    assert parse_body_payload(json.dumps({"_t": "json", "content": "{坏了"})) == (
        KIND_CONTENT, "{坏了",
    )
    assert parse_body_payload(json.dumps({"_t": "json", "content": ""})) == (KIND_JSON, {})
    # 未知 _t：整个对象序列化后当原文发，绝不能走 json= 假装它是业务体
    kind, data = parse_body_payload(json.dumps({"_t": "以后新增的类型", "content": "x"}))
    assert kind == KIND_CONTENT and isinstance(data, str)
    # 标量（"123" / "true"）：JSON 合法但不是体，按原文发
    assert parse_body_payload("123") == (KIND_CONTENT, "123")


def test_frontend_wrapper_tags_are_all_understood():
    """前端 `serializeBody` 写出的 `_t` 标记，后端必须全认。

    前端加一种 Body 类型而后端漏认，症状是"界面上能选、发出去是一坨内部结构"——
    落到未知兜底会把整个 `{"_t":…}` 当原文发，报文里带 `_t` 就是这个漏认的指纹。
    """
    ts = Path(__file__).resolve().parents[2] / "frontend/src/components/api-editor/model.ts"
    if not ts.exists():  # 纯后端部署里没有前端源码
        pytest.skip("frontend 源码不在这台机器上")
    block = ts.read_text(encoding="utf-8").split("export function serializeBody")[1]
    block = block.split("\n}")[0]
    tags = set(re.findall(r'_t:\s*"(\w+)"', block))
    assert tags, "serializeBody 里找不到 _t 标记，前端存储形态变了"
    for tag in sorted(tags):
        _kind, data = parse_body_payload(json.dumps({
            "_t": tag, "content": "x=1", "form": [{"key": "a", "value": "1"}],
        }))
        assert "_t" not in str(data), f'_t="{tag}" 落到了未知兜底，平台内部结构会被发出去'


def test_debug_endpoint_and_exec_engine_share_one_parser():
    """接线锁：解析只能有这一处，两条路都调它。"""
    from app.api.v1 import testdesign
    from app.services import exec_engine

    assert testdesign._body_payload is parse_body_payload, "调试端点又自己解析了一份"

    src = inspect.getsource(exec_engine.build_plan)
    assert "parse_body_payload(a.body)" in src, "接口模板的 body 没走解析口径"
    assert "_jload(a.body" not in src, "改回 _jload 了：表单/raw 会被当 JSON 体发出去"
    assert '"body_kind": body_kind' in src, "kind 没带上，发送侧只能回去按内容猜"


def test_body_kind_is_threaded_to_the_sender():
    """接线锁：kind 从接口模板一路带到 `_split_body`，中间不许断。"""
    from app.runner.api_runner import ApiCaseRunner

    steps_src = inspect.getsource(ApiCaseRunner._run_steps)
    assert 'tmpl.get("body_kind")' in steps_src, "步骤没从接口模板取 kind"
    assert '"body_kind": body_kind' in steps_src

    send_src = inspect.getsource(ApiCaseRunner._do_request)
    assert '_split_body(body, req.get("body_kind"))' in send_src
    # 三个关键字同时递给 httpx，由 httpx 的优先级挑（content > data > json）
    assert "data=form_data" in send_src and "content=raw_body" in send_src


def test_report_labels_how_the_body_was_sent():
    """报告里标出发送方式；老记录没有 body_kind 时退回不带后缀的「请求体」。"""
    from app.services.report_detail import _body_label

    assert _body_label({"body_kind": "data"}) == "请求体（表单）"
    assert _body_label({"body_kind": "json"}) == "请求体（JSON）"
    assert _body_label({"body_kind": "content"}) == "请求体（原文）"
    assert _body_label({"body_kind": "auto"}) == "请求体"
    assert _body_label({}) == "请求体" and _body_label(None) == "请求体"
