"""`scripts/_clean_gate_records.py` 的取数路径（§1.12d）。

## 为什么一个一次性脚本值得有测试

因为它**曾经静默地什么都没干，还报成功**：

    脚本调 ``GET /execution/records?page_size=200``，而当时的端点签名是
    ``limit: int = 50`` —— `page_size` 是未知查询参数，FastAPI 不报错、直接忽略，
    实拿 50 条。它拿这 50 条找门禁造数，打印「复查：还剩 0 条」，
    **以退出码 0 结束**。第 51 条之后的门禁造数一条都没删。

那个 bug 的成因有两层，两层都要被钉住：

1. **取数只发一次请求**（`fetch_all_records` 必须按 `pages` 翻完）；
2. **形状不对时静默返回空列表**（旧 `unwrap` 的 `return []`）——
   于是"没接上"和"库里没有"长得一模一样。现在必须抛。

这两条都不是"接口返回得对不对"的问题：脚本不在 app 里，端到端测试覆盖不到它。
所以直接打 `fetch_all_records`，用假的 `call` 喂响应。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "_clean_gate_records.py"


def _load_script():
    """按路径加载脚本模块（`scripts/` 不是包，没有 `__init__.py`）。

    **每次加载一个全新的模块对象**，不复用 `sys.modules` 里的缓存：
    夹具要 monkeypatch 它的 `call`，缓存会让上一个用例的补丁漏到下一个。
    """
    spec = importlib.util.spec_from_file_location("_clean_gate_records", SCRIPT)
    assert spec and spec.loader, f"加载不了 {SCRIPT}"
    mod = importlib.util.module_from_spec(spec)
    # 先塞进 sys.modules 再 exec：模块里若有自引用/装饰器需要解析模块名，缺这步会炸
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class _Harness:
    """脚本 + 可编排的假 `call`。

    直接换掉模块级的 `call`：`fetch_all_records` 只通过这个名字发请求，
    换掉它就等于换掉了整个网络层，不必起 HTTP。
    """

    def __init__(self, mod, monkeypatch):
        self.mod = mod
        self._mp = monkeypatch
        self.calls: list[str] = []

    def serve(self, handler) -> list[str]:
        """让每次 `call` 走 `handler(path)`，返回累计的请求路径列表。"""

        def fake_call(method, path, body=None, tok=None):
            self.calls.append(path)
            return handler(path)

        self._mp.setattr(self.mod, "call", fake_call)
        return self.calls

    def fetch_all(self, tok: str = "tok"):
        return self.mod.fetch_all_records(tok)


@pytest.fixture
def script(monkeypatch) -> _Harness:
    return _Harness(_load_script(), monkeypatch)


def _page(items, *, page, pages, total=None):
    return 200, {
        "items": items,
        "total": total if total is not None else pages * len(items),
        "page": page,
        "page_size": 200,
        "pages": pages,
    }


def test_fetch_all_records_walks_every_page(script):
    """**缺陷的直接回归锁。**

    老实现只发一次请求。库里 450 条（3 页）时它只看到前 200 条，
    后 250 条里的门禁造数一条都不会被删，而脚本报「还剩 0 条」+ 退出码 0。
    所以这里断的是**条数与请求次数**：只拉第一页时条数是 200 ≠ 450。
    """
    all_items = [{"id": i, "name": f"rec-{i}"} for i in range(450)]
    by_page = {1: all_items[:200], 2: all_items[200:400], 3: all_items[400:]}
    calls = script.serve(
        lambda path: _page(by_page[int(path.split("page=")[1].split("&")[0])], page=1, pages=3)
    )

    got = script.fetch_all("tok")

    assert len(got) == 450, f"只拿到 {len(got)} 条 —— 没翻完页"
    assert len(calls) == 3, f"发了 {len(calls)} 次请求：{calls}"
    assert [i["id"] for i in got] == list(range(450))


def test_fetch_all_records_stops_after_the_last_page(script):
    """`pages` 为 1 时只发一次请求，不要多要一页。

    多要一页不致命（后端对越界页返回空 `items`），但它会让"到底拉完了没有"
    变成一个要靠"这页是不是空的"去猜的问题 —— 而 `pages` 已经把答案给了。
    """
    calls = script.serve(lambda path: _page([{"id": 1}], page=1, pages=1))
    assert script.fetch_all("tok") == [{"id": 1}]
    assert len(calls) == 1


def test_fetch_all_records_sends_page_and_page_size(script):
    """请求里必须**同时**有 `page` 与 `page_size`。

    老实现只有 `page_size`（还是端点当时不认的那个参数名）。少了 `page` 就永远
    停在第一页，无论翻几轮都是同一批数据 —— 条数看着对（每页都满），内容全是重复的。
    """
    calls = script.serve(lambda path: _page([{"id": 1}], page=1, pages=1))
    script.fetch_all("tok")
    assert "page=1" in calls[0] and "page_size=" in calls[0]


def test_fetch_all_records_refuses_a_non_envelope_response(script):
    """形状不对必须**抛**，不能当成"没有数据"。

    老 `unwrap` 在形状不认识的 `return []`：端点哪天改了响应形状，脚本不是报错，
    而是「执行记录共 0 条」→「待删 0 条」→「复查：还剩 0 条」→ 退出码 0。
    **这正是它当年骗过所有人的那个机制**，所以这一条比"翻页"更该被钉住。
    """
    script.serve(lambda path: (200, [{"id": 1}, {"id": 2}]))
    with pytest.raises(SystemExit) as ei:
        script.fetch_all("tok")
    assert "分页信封" in str(ei.value)


def test_fetch_all_records_refuses_a_missing_pages_key(script):
    """`items` 在、`pages` 不在时也要抛。

    少了 `pages` 就无从判断"拉完了没有"。把"没有 pages"当成"就一页"的话，
    库里有 3 页时脚本只清掉第 1 页 —— 又是一个静默的半途而废。
    """
    script.serve(lambda path: (200, {"items": [{"id": 1}]}))
    with pytest.raises(SystemExit) as ei:
        script.fetch_all("tok")
    assert "pages" in str(ei.value)


def test_fetch_all_records_raises_on_http_error(script):
    """HTTP 非 200 直接退，不把错误响应当数据。"""
    script.serve(lambda path: (500, {"detail": "boom"}))
    with pytest.raises(SystemExit) as ei:
        script.fetch_all("tok")
    assert "500" in str(ei.value)


def test_the_silent_unwrap_helper_is_gone():
    """旧 `unwrap` 不许回来。

    用 `hasattr` 而不是扫源码文本：源码扫描会被解释这个 bug 的 docstring 命中
    （那里面写着 `` `unwrap` `` 这个名字），而"函数还在不在"是**结构性**事实。
    """
    mod = _load_script()
    assert not hasattr(mod, "unwrap"), (
        "`unwrap` 又回来了 —— 它形状不认识时 `return []`，"
        "会让脚本报成功但一条都没清"
    )
