"""接口调试端点也跑前置脚本（`POST /design/apis/debug`）。

为什么要有这条：调试端点原来只做变量渲染，前置脚本一概不跑。于是"跑起来才有"的变量
（验证码 `${captcha_code}`、登录 token…）在调试里**永远未命中**，界面回的是"占位符未命中，
未发送请求"——用户看到的现象是"引用不了前置返回的数据"，而真因只是这条路径不跑前置。
更糟的是它让"调试通了"证明不了"执行能通"，本仓在 body 解析、变量替换口径上已经栽过两次。

本文件锁住：

1. 前置产出的变量参与渲染（body 里 ``${名}`` 真被替换成脚本 set 的值）；
2. 顺序：前置在拒发闸门与发请求**之前**（否则拿不到变量就先被拒发了）；
3. 用的是执行期同一个沙箱函数（``run_pre_python``），不是另起一套；
4. 前置真失败 → 不发请求，错误带「前置条件执行失败」前缀；
5. 名字写错时（脚本 set 的是 A、body 引的是 B）仍然拒发，但回执里能看到脚本实际交出去的
   名字清单 —— 这正是用户定位问题需要的那一条信息；
6. 未知语言按 skipped 处理、不阻断（与执行期一致）；
7. 不带 pre_script 时行为与以前一字不差（``pre`` 为 None）。
"""
from __future__ import annotations

import inspect

from app.api.v1.testdesign import ApiDebugReq, debug_api

# 连不上的地址：让请求在发送阶段失败，从而不依赖任何被测服务。
# 失败分支照样回 `request` 回声（地址/渲染后的 body 都在里面），断言够用。
DEAD = "http://127.0.0.1:9/login"


async def _debug(**kw):
    return await debug_api(ApiDebugReq(**kw), _=None, db=None)  # type: ignore[arg-type]


# ==================== 1. 前置变量参与渲染 ====================
async def test_pre_script_vars_are_rendered_into_the_body():
    res = await _debug(
        method="POST",
        path=DEAD,
        body='{"captcha": "${captcha_code}", "uuid": "${captcha_uuid}"}',
        pre_script='set_var("captcha_code", "abcd")\nset_var("captcha_uuid", "u-1")',
    )
    # 请求发不出去（127.0.0.1:9 没人听），但渲染已经完成，回声里就是真实发出的内容
    assert res["request"]["body"] == {"captcha": "abcd", "uuid": "u-1"}
    assert res["pre"]["ok"] is True
    assert sorted(res["pre"]["set_vars"]) == ["captcha_code", "captcha_uuid"]


async def test_pre_script_print_comes_back_so_values_can_be_eyeballed():
    """值只能靠 print 看：`set_vars` 只回名字（同 /scripts/debug 的不回显口径）。"""
    res = await _debug(path=DEAD, pre_script='print("code =", "wxyz")')
    assert "code = wxyz" in res["pre"]["output"]


# ==================== 2/3. 顺序与实现共用（接线断言） ====================
def test_pre_runs_before_the_gate_and_before_sending():
    src = inspect.getsource(debug_api)
    assert "payload.pre_script" in src, "调试端点没接前置脚本"
    i_pre = src.index("payload.pre_script")
    assert i_pre < src.index("unresolved_error("), "前置在拒发闸门之后跑：变量还没产出就先被拒发了"
    assert i_pre < src.index("httpx.AsyncClient"), "前置在发请求之后跑"
    assert i_pre < src.index("render_vars(payload.path"), "前置在渲染之后跑：产出的变量替不进去"


def test_pre_uses_the_same_sandbox_as_the_executor():
    """另起一套解释器的话，"调试通了"就证明不了"执行也能通"。"""
    src = inspect.getsource(debug_api)
    assert "run_pre_python" in src and "run_pre_js" in src
    assert "asyncio.to_thread" in src, "沙箱是阻塞的，直接 await 会摁住整个事件循环"


# ==================== 4. 前置失败不发请求 ====================
async def test_pre_failure_aborts_before_sending():
    res = await _debug(
        method="POST",
        path=DEAD,
        body='{"captcha": "${captcha_code}"}',
        pre_script='raise RuntimeError("识别 3 次都不是 4 位")',
    )
    assert res["ok"] is False
    assert res["error"].startswith("前置条件执行失败")
    assert "识别 3 次都不是 4 位" in res["error"]
    assert res["request"] is None, "前置失败还发了请求"
    assert res["pre"]["ok"] is False


# ==================== 5. 名字写错时的可定位性 ====================
async def test_wrong_variable_name_still_refuses_but_shows_what_the_script_set():
    """用户的原始故障：脚本 set 的是 captcha_code，body 里引的是 ${code}。

    拒发是对的（宁可不发也不把字面量当密码发出去），但光说"未命中"没法定位；
    回执里带上脚本**实际交出去的名字**，一眼就能看出是名字对不上，不是前置没跑。
    """
    res = await _debug(
        method="POST",
        path=DEAD,
        body='{"captcha": "${code}"}',
        pre_script='set_var("captcha_code", "abcd")',
    )
    assert res["ok"] is False
    assert res["unresolved"] == ["${code}"]
    assert res["pre"]["set_vars"] == ["captcha_code"], "拒发分支丢了前置回执"


# ==================== 6/7. 边界 ====================
async def test_unknown_language_is_skipped_and_does_not_abort():
    res = await _debug(path=DEAD, pre_script='print("x")', pre_language="ruby")
    assert res["pre"]["skipped"] is True
    assert "ruby" in res["pre"]["error"]
    # skipped 不阻断：请求照发（这里因地址不可达而失败，但已经发出过）
    assert res["request"] is not None


async def test_without_pre_script_the_response_shape_is_unchanged():
    res = await _debug(path=DEAD, pre_script="   ")
    assert res["pre"] is None, "没给脚本却造了个前置回执"


async def test_pre_script_cannot_see_the_project_variable_table_writes():
    """调试只验不写：脚本 set 的值不落库（端点里没有任何写库动作）。"""
    src = inspect.getsource(debug_api)
    assert "db.add(" not in src and "db.commit(" not in src, "调试端点开始写库了"
