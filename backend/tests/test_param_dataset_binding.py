"""§3.7 参数化数据集「显式绑定 + 真 pytest 参数化」的语义锁定。

与 `test_param_dataset.py` 的分工：那份锁**隐式** `${}` 兜底路径（`scope="param"`
变量），本份锁**显式绑定**路径（独立 `param_datasets` 表 + 用例绑定 + 行级 mark）。
两条路径必须共存且互不干扰——已显式绑定的用例不能再被隐式命中二次展开。

锁六件事：
1. 归一化与列名校验：行 id 补齐且不重排、值转文本、脏数据降级不抛、列名必须能当 ${} 用。
2. CSV / JSON 导入：列行还原，跳掉的列/键要留提示（不静默丢数据）。
3. SQL 取数：SELECT-only 守卫真的**不执行**被拒语句；行数上限生效。
4. 执行项编译：按行展开、勾选过滤、显式优先于隐式、0 可用行 → 一个理由非空的 skip 项。
5. mark 编译与记账：未启用 → mark.skip 且结果被补记（进度条走得满）；
   预期失败 → mark.xfail，失败不计 failed、不触发 on_failure=stop，通过则带 XPASS 提示。
6. UI 用例也吃参数化数据（不装 playwright 也能断到渲染后的步骤值）。
"""
from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from app.runner import pytest_driver
from app.runner.pytest_driver import ExecItem, ExecSession, run_session
from app.runner.test_atp_cases import _marks
from app.runner.ui_runner import run_ui_case
from app.services import param_data
from app.services.exec_engine import (
    PARAM_MAX_ROWS,
    ResolvedDataset,
    build_exec_items,
    resolve_bound_datasets,
)


@dataclass
class _DS:
    """ParamDataset ORM 的最小替身（resolve_rows 只读这几个字段）。"""

    name: str = "login"
    source: str = "manual"
    columns: object = None
    rows: object = None
    db_conn_id: int | None = None
    sql: str | None = None
    max_rows: int | None = None
    id: int = 1


def _case(cid: int = 1, name: str = "登录", **extra) -> dict:
    return {"id": cid, "name": name, "case_type": "api", "method": "GET", "url": "/login", **extra}


def _rows(*values: dict, **flags) -> list[dict]:
    """构造已归一化的数据行（id 从 1 起）。"""
    _, rows = param_data.normalize(
        [{"name": k} for k in (values[0] if values else {})],
        [{"values": v, **flags} for v in values],
    )
    return rows


# ==================== 1. 归一化与列名校验 ====================
def test_normalize_assigns_row_ids_and_keeps_existing_ones():
    """缺 id 的补号，已有 id **不重排**——重排会让用例的勾选全部错位。"""
    _, rows = param_data.normalize(
        [{"name": "u"}],
        [{"id": 7, "values": {"u": "a"}}, {"values": {"u": "b"}}, {"values": {"u": "c"}}],
    )
    assert [r["id"] for r in rows] == [7, 8, 9]


def test_normalize_coerces_values_to_text_and_fills_missing_columns():
    """值统一转文本、缺的列补空串：渲染与请求头都只吃字符串。"""
    _, rows = param_data.normalize(
        [{"name": "uid"}, {"name": "vip"}, {"name": "note_col"}],
        [{"values": {"uid": 7, "vip": True}}],
    )
    assert rows[0]["values"] == {"uid": "7", "vip": "true", "note_col": ""}


def test_normalize_degrades_dirty_data_without_raising():
    """脏数据一律降级：一条坏数据不该让数据管理页白屏或整次执行炸掉。"""
    cols, rows = param_data.normalize("{不是JSON", "也不是JSON")
    assert (cols, rows) == ([], [])
    _, rows2 = param_data.normalize([{"name": "u"}], [{"values": {"u": "a"}}, "垃圾", 42])
    assert len(rows2) == 1, "非法行被跳过，合法行仍在"


def test_normalize_forces_switches_to_bool():
    _, rows = param_data.normalize(
        [{"name": "u"}], [{"values": {"u": "a"}, "enabled": 0, "expect_fail": "yes"}]
    )
    assert rows[0]["enabled"] is False and rows[0]["expect_fail"] is True


@pytest.mark.parametrize("bad", ["", "  ", "user name", "u$er", "a{b}", None])
def test_validate_column_name_rejects_unrenderable_names(bad):
    """列名要能写成 ${列名}：含空白或 $ { } 一律拒。"""
    assert param_data.validate_column_name(bad) is not None


def test_validate_columns_reports_duplicates():
    errors = param_data.validate_columns([{"name": "u"}, {"name": "u"}, {"name": "p w"}])
    assert len(errors) == 2 and any("重复" in e for e in errors)


# ==================== 2. CSV / JSON 导入 ====================
def test_parse_csv_restores_columns_and_rows():
    cols, rows, notes = param_data.parse_csv("username,pwd\r\na,1\r\nb,2\r\n\r\n")
    assert [c["name"] for c in cols] == ["username", "pwd"]
    assert [r["values"] for r in rows] == [
        {"username": "a", "pwd": "1"},
        {"username": "b", "pwd": "2"},
    ]
    assert notes == [], "全空尾行不算问题，不该产生提示"


def test_parse_csv_names_the_skipped_column():
    """非法表头不静默丢弃——静默丢列会让人以为数据都导进来了。"""
    cols, rows, notes = param_data.parse_csv("username,bad name\na,1\n")
    assert [c["name"] for c in cols] == ["username"]
    assert rows[0]["values"] == {"username": "a"}
    assert notes and "第 2 列已跳过" in notes[0]


def test_parse_json_object_array_keys_become_columns():
    cols, rows, _ = param_data.parse_json('[{"username":"a","pwd":"1"},{"username":"b","pwd":"2"}]')
    assert [c["name"] for c in cols] == ["username", "pwd"]
    assert len(rows) == 2 and rows[1]["values"]["username"] == "b"


def test_parse_json_accepts_full_export_shape():
    """本平台自己导出的 {columns, rows} 形态要能原样导回（含行开关）。"""
    cols, rows, _ = param_data.parse_json(
        '{"columns":[{"name":"u"}],'
        '"rows":[{"id":3,"values":{"u":"a"},"enabled":false,"expect_fail":true,"note":"坏数据"}]}'
    )
    assert [c["name"] for c in cols] == ["u"]
    assert rows[0]["id"] == 3 and rows[0]["enabled"] is False and rows[0]["expect_fail"] is True


def test_parse_json_reports_broken_text():
    cols, rows, notes = param_data.parse_json("[{")
    assert (cols, rows) == ([], []) and notes and "JSON 解析失败" in notes[0]


# ==================== 3. SQL 取数守卫 ====================
def _sqlite_db(tmp_path) -> str:
    import sqlite3

    path = tmp_path / "probe.sqlite"
    conn = sqlite3.connect(path)
    conn.execute("create table t (username text, pwd text)")
    conn.executemany("insert into t values (?,?)", [("a", "1"), ("b", "2"), ("c", "3")])
    conn.commit()
    conn.close()
    return f"sqlite:///{path.as_posix()}"


@pytest.mark.parametrize(
    "sql",
    [
        "delete from t",
        "update t set pwd='x'",
        "select * from t; delete from t",
        "-- select\ndrop table t",
        "  ",
    ],
)
def test_guard_rejects_everything_but_a_single_select(sql):
    assert param_data.guard_select_only(sql) is not None


@pytest.mark.parametrize("sql", ["select 1", "  SELECT * from t ", "with x as (select 1) select * from x", "select 1;"])
def test_guard_allows_a_single_select_or_cte(sql):
    assert param_data.guard_select_only(sql) is None


def test_fetch_sql_rows_reads_columns_and_rows(tmp_path):
    url = _sqlite_db(tmp_path)
    cols, rows, err = param_data.fetch_sql_rows(url, "select username, pwd from t")
    assert err is None
    assert [c["name"] for c in cols] == ["username", "pwd"]
    assert [r["values"]["username"] for r in rows] == ["a", "b", "c"]
    assert [r["id"] for r in rows] == [1, 2, 3]


def test_fetch_sql_rows_honours_limit(tmp_path):
    _, rows, err = param_data.fetch_sql_rows(_sqlite_db(tmp_path), "select * from t", limit=2)
    assert err is None and len(rows) == 2


def test_rejected_sql_is_never_executed(tmp_path):
    """被守卫拒掉的语句必须**没跑过**：库里的数据得一行不少。"""
    import sqlite3

    url = _sqlite_db(tmp_path)
    cols, rows, err = param_data.fetch_sql_rows(url, "delete from t")
    assert (cols, rows) == ([], []) and err and "SELECT" in err

    path = url.replace("sqlite:///", "")
    conn = sqlite3.connect(path)
    assert conn.execute("select count(*) from t").fetchone()[0] == 3, "DELETE 竟然被执行了"
    conn.close()


def test_resolve_rows_of_sql_dataset_reports_guard_error(tmp_path):
    ds = _DS(source="sql", sql="delete from t", db_conn_id=5)
    rows, notes = param_data.resolve_rows(ds, db_urls={5: _sqlite_db(tmp_path)})
    assert rows == [] and notes and "取数失败" in notes[0]


def test_resolve_rows_truncates_at_the_global_cap():
    """数据集自己的 max_rows 只能把全局硬上限调小，不能突破。"""
    many = [{"values": {"u": str(i)}} for i in range(PARAM_MAX_ROWS + 10)]
    rows, notes = param_data.resolve_rows(_DS(columns=[{"name": "u"}], rows=many, max_rows=999))
    assert len(rows) == PARAM_MAX_ROWS and notes and "上限" in notes[0]

    rows2, notes2 = param_data.resolve_rows(_DS(columns=[{"name": "u"}], rows=many, max_rows=3))
    assert len(rows2) == 3 and notes2


def test_resolve_rows_keeps_disabled_rows():
    """未启用的行**不在取数时剔除**：它要作为 mark.skip 的测试项出现在报告里。"""
    rows, _ = param_data.resolve_rows(
        _DS(
            columns=[{"name": "u"}],
            rows=[{"values": {"u": "a"}, "enabled": False}, {"values": {"u": "b"}}],
        )
    )
    assert len(rows) == 2 and rows[0]["enabled"] is False


async def test_resolve_bound_datasets_marks_empty_dataset_with_a_reason():
    """空数据集要带上原因，绑定它的用例才能给出可读的 skip 理由。"""
    resolved, notes = await resolve_bound_datasets([_DS(id=4, name="空集", rows=[])], {})
    assert resolved[4].rows == [] and resolved[4].error
    assert notes and "没有数据行" in notes[0]


# ==================== 4. 执行项编译 ====================
def _resolved(*values: dict, name: str = "login", ds_id: int = 1, **flags) -> ResolvedDataset:
    return ResolvedDataset(id=ds_id, name=name, rows=_rows(*values, **flags))


def test_bound_case_expands_one_item_per_row():
    case = _case(param_dataset_id=1)
    items, notes = build_exec_items(
        [case], {1: _resolved({"u": "a"}, {"u": "b"}, {"u": "c"})}, {}
    )
    assert len(items) == 3
    assert [it.case["param_values"]["u"] for it in items] == ["a", "b", "c"]
    assert [it.case["param_index"] for it in items] == [1, 2, 3]
    assert all(it.case["param_total"] == 3 for it in items)
    assert all(it.case["id"] == 1 for it in items), "展开项仍指向同一个用例 id"
    assert items[0].case["name"] == "登录 [login:a]"
    assert items[0].pytest_id == "登录#1-row1", "pytest 测试项 id 要能定位到行"
    assert notes and "展开为 3 个执行项" in notes[-1]


def test_row_label_prefers_note_over_first_value():
    items, _ = build_exec_items(
        [_case(param_dataset_id=1)],
        {1: ResolvedDataset(id=1, name="login", rows=_rows({"u": "a"}, note="正常登录"))},
        {},
    )
    assert items[0].row_label == "正常登录"
    assert items[0].case["name"] == "登录 [login:正常登录]"


def test_param_row_ids_filters_the_rows():
    case = _case(param_dataset_id=1, param_row_ids=[1, 3])
    items, _ = build_exec_items([case], {1: _resolved({"u": "a"}, {"u": "b"}, {"u": "c"})}, {})
    assert [it.case["param_values"]["u"] for it in items] == ["a", "c"]


def test_missing_picked_rows_are_reported_not_silently_dropped():
    case = _case(param_dataset_id=1, param_row_ids=[1, 99])
    items, notes = build_exec_items([case], {1: _resolved({"u": "a"})}, {})
    assert len(items) == 1
    assert any("已不存在" in n for n in notes), f"少跑的行没留提示: {notes}"


def test_explicit_binding_wins_over_implicit_reference():
    """显式绑定的用例不再参与隐式 ${} 命中，避免同一条用例被展开两遍。"""
    case = _case(param_dataset_id=1, url="/login?u=${u}")
    param_sets = {"legacy": [{"u": "x"}, {"u": "y"}, {"u": "z"}, {"u": "w"}]}
    items, _ = build_exec_items([case], {1: _resolved({"u": "a"}, {"u": "b"})}, param_sets)
    assert len(items) == 2, "被隐式路径二次展开了"
    assert [it.case["param_values"]["u"] for it in items] == ["a", "b"]


def test_unbound_case_still_takes_the_implicit_path():
    """未绑定数据集的用例保持既有隐式行为（这是本改动敢上线的前提）。"""
    items, notes = build_exec_items(
        [_case(url="/login?u=${u}")], {}, {"legacy": [{"u": "x"}, {"u": "y"}]}
    )
    assert len(items) == 2
    assert [it.case["param_values"]["u"] for it in items] == ["x", "y"]
    assert all(not it.skip_reason and not it.xfail_reason for it in items)
    assert notes and "展开为 2 次执行" in notes[0]


def test_plain_case_becomes_exactly_one_item():
    items, notes = build_exec_items([_case()], {}, {})
    assert len(items) == 1 and items[0].case is not None and notes == []


def test_case_order_is_preserved_across_both_paths():
    cases = [
        _case(1, "甲"),
        _case(2, "乙", param_dataset_id=1),
        _case(3, "丙", url="/x?u=${u}"),
    ]
    items, _ = build_exec_items(
        cases, {1: _resolved({"u": "a"}, {"u": "b"})}, {"legacy": [{"u": "x"}]}
    )
    assert [it.case["id"] for it in items] == [1, 2, 2, 3]


def test_dataset_with_no_usable_rows_yields_one_explicit_skip_item():
    """0 可用行 → 一个理由非空的 skip 项。

    刻意不退回「无参数跑一次」也不产出零项：前者会把本该跑 50 行的用例变成一次
    静默通过，后者会让这条用例从执行记录里整个消失。
    """
    case = _case(param_dataset_id=1)
    empty = ResolvedDataset(id=1, name="login", rows=[], error="数据集「login」SQL 取数失败：连不上")
    items, notes = build_exec_items([case], {1: empty}, {})
    assert len(items) == 1
    assert items[0].skip_reason and "连不上" in items[0].skip_reason
    assert "param_values" not in items[0].case
    assert any("无可用数据行" in n for n in notes)


def test_binding_a_deleted_dataset_skips_loudly():
    items, notes = build_exec_items([_case(param_dataset_id=404)], {}, {})
    assert len(items) == 1 and "不存在" in items[0].skip_reason
    assert notes and "不存在" in notes[0]


# ==================== 5. mark 编译与记账 ====================
def test_disabled_row_compiles_to_skip_mark():
    items, notes = build_exec_items(
        [_case(param_dataset_id=1)],
        {
            1: ResolvedDataset(
                id=1,
                name="login",
                rows=param_data.normalize(
                    [{"name": "u"}],
                    [{"values": {"u": "a"}}, {"values": {"u": "b"}, "enabled": False}],
                )[1],
            )
        },
        {},
    )
    assert items[0].skip_reason == "" and "未启用" in items[1].skip_reason
    marks = _marks(items[1])
    assert [m.name for m in marks] == ["skip"]
    assert "未启用" in marks[0].kwargs["reason"]
    assert any("1 行未启用" in n for n in notes)


def test_expect_fail_row_compiles_to_non_strict_xfail_mark():
    """strict=False：预期失败的行万一通过了记 XPASS，不能反过来把执行判失败。"""
    items, _ = build_exec_items(
        [_case(param_dataset_id=1)],
        {
            1: ResolvedDataset(
                id=1,
                name="login",
                rows=param_data.normalize(
                    [{"name": "u"}],
                    [{"values": {"u": "a"}, "expect_fail": True, "note": "已知缺陷 BUG-9"}],
                )[1],
            )
        },
        {},
    )
    assert "BUG-9" in items[0].xfail_reason
    marks = _marks(items[0])
    assert [m.name for m in marks] == ["xfail"]
    assert marks[0].kwargs["strict"] is False


def _result(cid: int, status: str, name: str = "用例") -> dict:
    return {
        "case_id": cid, "name": name, "status": status, "duration_ms": 1,
        "extracted": {}, "case_type": "api", "steps": [],
    }


def _items(*specs: tuple[int, str, str]) -> list[ExecItem]:
    """(id, skip_reason, xfail_reason) → ExecItem 列表。"""
    return [
        ExecItem(case=_case(cid, f"用例{cid}"), pytest_id=f"item{cid}", skip_reason=skip, xfail_reason=xfail)
        for cid, skip, xfail in specs
    ]


def test_skip_marked_items_are_recorded_so_progress_reaches_total(monkeypatch):
    """mark.skip 的项不进测试体，结果必须由插件补记——否则进度条永远走不满。"""
    monkeypatch.setattr(pytest_driver, "exec_case", lambda s, cd: _result(cd["id"], "passed"))

    items = _items((1, "", ""), (2, "数据行「b」未启用", ""), (3, "", ""))
    session = ExecSession(cases=[], items=items, case_map={})
    info = run_session(session)

    assert info["engine"] == "pytest", f"没走 pytest 引擎: {info}"
    assert len(session.results) == len(items), f"结果条数与执行项数不符: {session.results}"
    assert session.passed == 2 and session.skipped == 1 and session.failed == 0
    skipped = [r for r in session.results if r["status"] == "skipped"]
    assert "未启用" in skipped[0]["error"], "跳过理由丢了"


def test_expected_failure_row_is_not_counted_as_failed(monkeypatch):
    """xfail 行实际失败：记 skipped 不计 failed，且**不**触发 on_failure=stop。"""
    monkeypatch.setattr(
        pytest_driver,
        "exec_case",
        lambda s, cd: _result(cd["id"], "failed" if cd["id"] == 1 else "passed"),
    )

    items = _items((1, "", "数据行「坏数据」标记为预期失败"), (2, "", ""))
    session = ExecSession(cases=[], items=items, case_map={}, on_failure="stop")
    run_session(session)

    assert session.failed == 0, f"预期失败的行被计入 failed: {session.results}"
    assert session.skipped == 1 and session.passed == 1
    assert session.aborted is False, "预期失败的行不该中止整个套件"
    xfailed = session.results[0]
    assert xfailed["param_xfail"] is True and "预期失败" in xfailed["error"]


def test_expected_failure_row_that_passes_is_flagged_as_xpass(monkeypatch):
    """xfail 行实际通过：保持 passed，另给 XPASS 提示（缺陷可能已修好）。"""
    monkeypatch.setattr(pytest_driver, "exec_case", lambda s, cd: _result(cd["id"], "passed"))

    session = ExecSession(cases=[], items=_items((1, "", "已知缺陷 BUG-9")), case_map={})
    run_session(session)

    assert session.passed == 1 and session.failed == 0
    res = session.results[0]
    assert res["param_xpass"] is True and "BUG-9" in res["param_note"]
    assert not res.get("error"), "XPASS 不该写进 error（结果页会当失败标红）"


def test_direct_fallback_honours_skip_and_xfail_without_pytest(monkeypatch):
    """没装 pytest 的降级路径也得守住两个开关，不能悄悄全跑一遍。"""
    monkeypatch.setattr(pytest_driver, "pytest_available", lambda: False)
    monkeypatch.setattr(
        pytest_driver, "exec_case", lambda s, cd: _result(cd["id"], "failed")
    )

    items = _items((1, "行未启用", ""), (2, "", "预期失败"), (3, "", ""))
    session = ExecSession(cases=[], items=items, case_map={}, on_failure="stop")
    info = run_session(session)

    assert info["engine"] == "direct"
    assert session.results[0]["error"] == "行未启用", "skip 开关在降级路径失效"
    assert session.results[1]["param_xfail"] is True, "xfail 开关在降级路径失效"
    assert session.results[2]["status"] == "failed"
    assert session.failed == 1 and session.skipped == 2


def test_parallel_mode_keeps_row_marks(monkeypatch):
    """并发模式每个 worker 用独立会话，行级 mark 仍取自原始执行项。"""
    monkeypatch.setattr(pytest_driver, "exec_case", lambda s, cd: _result(cd["id"], "failed"))

    items = _items((1, "行未启用", ""), (2, "", "预期失败"))
    session = ExecSession(cases=[], items=items, case_map={}, workers=2)
    run_session(session)

    assert session.failed == 0 and session.skipped == 2
    assert session.results[0]["error"] == "行未启用"
    assert session.results[1]["param_xfail"] is True


def test_session_derives_items_from_cases_when_not_parameterized():
    """只传 cases 的调用方（含既有测试）行为不变：一条用例一项，无 mark。"""
    session = ExecSession(cases=[_case(1), _case(2)], case_map={})
    assert [it.case["id"] for it in session.items] == [1, 2]
    assert all(not it.skip_reason and not it.xfail_reason for it in session.items)


# ==================== 6. UI 用例吃参数化数据 ====================
def test_ui_case_renders_param_values_into_step_values(monkeypatch):
    """UI 用例的步骤值也要渲染 ${列名}，否则字面量会被填进输入框。"""
    import app.runner.ui_runner as mod

    monkeypatch.setattr(mod, "playwright_available", lambda: False)
    res = run_ui_case(
        {
            "id": 1,
            "name": "登录",
            "url": "/login?tenant=${tenant}",
            "ui_steps": [{"action": "fill", "value": "${username}"}],
        },
        elements={},
        variables={"username": "alice", "tenant": "t1"},
    )
    assert res.steps[0].value == "alice"


def test_ui_case_leaves_unmatched_placeholder_intact(monkeypatch):
    """没命中的占位符原样保留：静默换成空串会伪装成「参数填了却传空值」。"""
    import app.runner.ui_runner as mod

    monkeypatch.setattr(mod, "playwright_available", lambda: False)
    res = run_ui_case(
        {"id": 1, "name": "登录", "ui_steps": [{"action": "fill", "value": "${nope}"}]},
        elements={},
        variables={"username": "alice"},
    )
    assert res.steps[0].value == "${nope}"


def test_ui_exec_merges_param_values_over_session_variables(monkeypatch):
    """执行侧口径：会话变量垫底，本行数据覆盖同名键。"""
    captured: dict = {}

    # **_ 吃掉 headless/browser_channel：本条只关心变量合并口径，
    # 签名写窄了 TypeError 会被外层吞成 status="error"，断言报的却是 KeyError。
    def fake_run_ui_case(case, elements, base_url, variables=None, **_):
        captured.update(variables or {})

        @dataclass
        class _R:
            case_id: int = 0
            name: str = "ui"
            status: str = "passed"
            duration_ms: int = 0
            steps: list = field(default_factory=list)

        return _R()

    monkeypatch.setattr(pytest_driver, "run_ui_case", fake_run_ui_case)
    session = ExecSession(cases=[], case_map={}, variables={"tenant": "t1", "username": "global"})
    pytest_driver.exec_case(
        session,
        {"id": 1, "name": "ui", "case_type": "ui", "param_values": {"username": "alice"}},
    )

    assert captured["tenant"] == "t1", "会话变量没垫底"
    assert captured["username"] == "alice", "参数行没覆盖同名会话变量"
