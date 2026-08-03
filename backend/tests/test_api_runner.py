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
