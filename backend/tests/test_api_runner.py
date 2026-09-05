"""API 用例执行器单元测试。"""
from app.runner.api_runner import ApiCaseRunner


def test_jsonpath_extract():
    runner = ApiCaseRunner(base_url="http://x")
    data = {"data": {"token": "abc123"}}
    assert runner._jsonpath(data, "$.data.token") == "abc123"
    assert runner._jsonpath(data, "$.data.missing") is None


def test_variable_render():
    runner = ApiCaseRunner(base_url="http://x", variables={"id": 42})
    assert runner._render("/users/${id}") == "/users/42"


def test_assert_status_code():
    runner = ApiCaseRunner(base_url="http://x")
    case = {"assertions": [{"type": "status_code", "expected": 200}]}
    response = {"status_code": 200, "body": {}}
    results = runner._assert(case, response)
    assert results[0]["status"] == "passed"

    response_fail = {"status_code": 500, "body": {}}
    results = runner._assert(case, response_fail)
    assert results[0]["status"] == "failed"


def test_assert_gt_and_lt():
    runner = ApiCaseRunner(base_url="http://x")
    response = {"status_code": 200, "body": {"data": {"count": 10}}}

    case_gt = {"assertions": [{"type": "gt", "expr": "$.data.count", "expected": 5}]}
    assert runner._assert(case_gt, response)[0]["status"] == "passed"

    case_gt_fail = {"assertions": [{"type": "gt", "expr": "$.data.count", "expected": 50}]}
    assert runner._assert(case_gt_fail, response)[0]["status"] == "failed"

    case_lt = {"assertions": [{"type": "lt", "expr": "$.data.count", "expected": 50}]}
    assert runner._assert(case_lt, response)[0]["status"] == "passed"

    case_lt_fail = {"assertions": [{"type": "lt", "expr": "$.data.count", "expected": 5}]}
    assert runner._assert(case_lt_fail, response)[0]["status"] == "failed"


def test_assert_gt_non_numeric_is_failed_not_error():
    """取不到值 / 非数值 / body 非 dict 时判 failed，不抛异常。"""
    runner = ApiCaseRunner(base_url="http://x")
    case = {"assertions": [{"type": "gt", "expr": "$.data.count", "expected": 5}]}

    # 取不到值
    assert runner._assert(case, {"status_code": 200, "body": {}})[0]["status"] == "failed"
    # 值是字符串，无法比较大小
    resp_str = {"status_code": 200, "body": {"data": {"count": "abc"}}}
    assert runner._assert(case, resp_str)[0]["status"] == "failed"
    # body 根本不是 dict（非 JSON 响应）
    assert runner._assert(case, {"status_code": 200, "body": "plain text"})[0]["status"] == "failed"


def test_assert_regex():
    runner = ApiCaseRunner(base_url="http://x")
    case = {"assertions": [{"type": "regex", "expected": r"token[\"']?\s*:\s*[\"']abc"}]}

    resp_obj = {"status_code": 200, "body": {"token": "abc123"}}
    assert runner._assert(case, resp_obj)[0]["status"] == "passed"

    resp_text = {"status_code": 200, "body": 'raw token: "abc999"'}
    assert runner._assert(case, resp_text)[0]["status"] == "passed"

    resp_miss = {"status_code": 200, "body": {"token": "zzz"}}
    assert runner._assert(case, resp_miss)[0]["status"] == "failed"


def test_assert_regex_invalid_pattern_is_failed():
    """非法正则不应炸掉整条用例。"""
    runner = ApiCaseRunner(base_url="http://x")
    case = {"assertions": [{"type": "regex", "expected": "([unclosed"}]}
    assert runner._assert(case, {"status_code": 200, "body": "x"})[0]["status"] == "failed"


def test_assert_rt_lt_uses_duration():
    runner = ApiCaseRunner(base_url="http://x")
    case = {"assertions": [{"type": "rt_lt", "expected": 1000}]}
    response = {"status_code": 200, "body": {}}

    assert runner._assert(case, response, duration_ms=200)[0]["status"] == "passed"
    assert runner._assert(case, response, duration_ms=5000)[0]["status"] == "failed"
    # 不传 duration_ms 时默认 0，视为通过
    assert runner._assert(case, response)[0]["status"] == "passed"


def test_assert_duration_ms_is_optional_for_existing_types():
    """回归：老调用方不传 duration_ms 仍工作。"""
    runner = ApiCaseRunner(base_url="http://x")
    case = {"assertions": [{"type": "status_code", "expected": 200}]}
    assert runner._assert(case, {"status_code": 200, "body": {}})[0]["status"] == "passed"


def test_split_body_parses_text_json():
    """编辑器里手写的 JSON body 必须解析后再下发。

    回归：此前 `_do_request` 直接 `json=body`，而**用例级单请求**与**步骤级 body 覆盖**
    存的都是原始文本，于是被二次编码成一个 JSON 字符串下发，被测接口清一色回 422。
    参数化数据最常见的写法（往 JSON body 里塞 ${列名}）正好全踩在这条路上。
    """
    runner = ApiCaseRunner(base_url="http://x")

    assert runner._split_body('{"username":"admin","pwd":"1"}') == (
        {"username": "admin", "pwd": "1"},
        None,
        None,
    )
    # 已经是对象的（接口资产模板经 exec_engine 解析）原样走 json=
    assert runner._split_body({"a": 1}) == ({"a": 1}, None, None)
    assert runner._split_body([1, 2]) == ([1, 2], None, None)


def test_split_body_keeps_non_json_text_raw():
    """解析不了的文本按字节原样发，Content-Type 交给用户在 headers 里声明。"""
    runner = ApiCaseRunner(base_url="http://x")

    assert runner._split_body("a=1&b=2") == (None, None, b"a=1&b=2")
    assert runner._split_body("<xml/>") == (None, None, b"<xml/>")
    # 中文按 UTF-8 编码，不能落回 latin-1
    assert runner._split_body("名字=张三") == (None, None, "名字=张三".encode("utf-8"))


def test_split_body_empty_sends_nothing():
    """None / 空白文本都不带请求体，GET 之类不该被塞一个 null。"""
    runner = ApiCaseRunner(base_url="http://x")

    assert runner._split_body(None) == (None, None, None)
    assert runner._split_body("") == (None, None, None)
    assert runner._split_body("   \n") == (None, None, None)


# ---- body_kind：接口 Body 页签选了什么就按什么发 ---------------------------
# 2026-08-21：接口资产的 body 此前根本没解析（`_jload(a.body, None)`），选「表单」/「raw」
# 时把 {"_t":"form",…} 这种平台内部结构当 JSON 体发了出去。修法是 exec_engine 用
# app.core.body 解析出 (kind, payload)，kind 一路带到这里决定用哪个 httpx 关键字。
def test_split_body_form_kind_goes_to_data():
    """表单体走 data=（httpx 自己写 x-www-form-urlencoded），不是 json=。"""
    runner = ApiCaseRunner(base_url="http://x")

    assert runner._split_body({"u": "admin", "p": "1"}, "data") == (
        None,
        {"u": "admin", "p": "1"},
        None,
    )
    # 值一律转字符串：urlencode 不接受 None，数字也得可编码
    assert runner._split_body({"n": 1, "x": None}, "data") == (None, {"n": "1", "x": ""}, None)


def test_split_body_raw_kind_is_not_second_guessed():
    """raw 里躲着一段合法 JSON 时也照原样发——猜法与用户的选择相反。"""
    runner = ApiCaseRunner(base_url="http://x")

    assert runner._split_body('{"a":1}', "content") == (None, None, b'{"a":1}')
    # 同一段内容在 auto 下才走 json=
    assert runner._split_body('{"a":1}') == ({"a": 1}, None, None)


def test_split_body_none_kind_sends_nothing_and_dirty_kind_falls_back():
    """Body 页签选「无」→ 不带体；kind 与形态不符（脏数据）→ 退回按内容猜，别静默丢掉体。"""
    runner = ApiCaseRunner(base_url="http://x")

    assert runner._split_body("剩下的旧内容", "none") == (None, None, None)
    # kind 说表单、body 却是文本：按内容猜，而不是把它当空体发
    assert runner._split_body("a=1&b=2", "data") == (None, None, b"a=1&b=2")
    assert runner._split_body('{"a":1}', "json") == ({"a": 1}, None, None)
    assert runner._split_body(None, "data") == (None, None, None)


def test_form_body_reaches_the_wire_as_urlencoded(monkeypatch):
    """端到端到线上：表单体真的以 x-www-form-urlencoded 发出，且用户声明的 Content-Type 优先。

    只断 `_split_body` 的返回值不够——三个关键字同时递给 httpx 时，谁生效由 httpx 的
    优先级（content > data > json）决定，这条把那个约定也钉住。
    """
    import httpx as real_httpx

    import app.runner.api_runner as mod

    sent: list[real_httpx.Request] = []

    class FakeResp:
        status_code = 200
        headers: dict = {}
        cookies: dict = {}

        def json(self):
            return {"ok": True}

    class RecordingClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def request(self, method, url, **kw):
            # 用真 httpx 构造请求，让编码规则由 httpx 说话而不是由本测试复述
            sent.append(real_httpx.Request(method, url, **kw))
            return FakeResp()

    monkeypatch.setattr(mod.httpx, "Client", RecordingClient)

    runner = ApiCaseRunner(
        base_url="http://x",
        apis={
            7: {
                "id": 7,
                "method": "POST",
                "path": "/login",
                "body": {"user": "admin", "pwd": "p@ss 1"},
                "body_kind": "data",
            },
            8: {
                "id": 8,
                "method": "POST",
                "path": "/raw",
                "body": '{"looks":"like json"}',
                "body_kind": "content",
                "headers": {"Content-Type": "text/plain"},
            },
        },
    )
    runner.run({"id": 1, "name": "c", "api_steps": [{"api_id": 7}, {"api_id": 8}]})

    assert sent[0].headers["content-type"] == "application/x-www-form-urlencoded"
    assert sent[0].content == b"user=admin&pwd=p%40ss+1"
    # raw：字节原样、用户声明的 Content-Type 不被 httpx 覆盖
    assert sent[1].content == b'{"looks":"like json"}'
    assert sent[1].headers["content-type"] == "text/plain"
