"""审计页面与后端的一致性（§1.12e · PRD `OBS-01`）。

§1.12b 把审计的**后端**做完了：`GET /api/v1/audit-logs`、`audit:view` 权限点、
`audit_logs` 表、中间件兜底 + 端点标注。但当时没有菜单也没有页面 ——
管理员在角色页勾得到 `audit:view`，勾完却没有任何入口能点进去。

这一组钉住"页面接上去了"这件事，以及两处**跨端**约定：

1. **过滤取值域**：`outcome` / `actor_type` 是后端**校验**的（域外直接 400），
   前端下拉抄错一个值不是"少一个选项"而是"选它就报错"。所以集合必须相等。
2. **时间筛选**：`<input type="datetime-local">` 给的是不带偏移量的本地时间串，
   而后端 `Query(None)` 的 `datetime` 对不带偏移量的串**按 UTC 解释** ——
   不转换就是 8 小时时差，"今天 10 点之后"变成"今天 18 点之后"，查出来空一片。

方向沿用 `test_pagination.py` 与 `conftest.permission_vocabulary`：**后端测试解析前端源码**，
而不是在前端测试里 import 后端 —— 唯一权威在后端，且后端支持脱离前端单独部署
（那种部署形态下这些用例 `skip`，不是红）。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.core.audit import ACTOR_TYPES, OUTCOMES

FRONTEND_SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"
AUDIT_HOOK = FRONTEND_SRC / "lib" / "hooks" / "audit.ts"
AUDIT_PAGE = FRONTEND_SRC / "app" / "(main)" / "system" / "audit" / "page.tsx"

#: 匹配一段 import 语句（含多行的大括号名单）。用 `re.S` 让 `[^}]*` 跨行。
_IMPORT_BLOCK = re.compile(
    r"import\s+(?:type\s+)?(?:\{[^}]*\}|\w+|\*\s+as\s+\w+)\s+from\s+\"[^\"]+\";?",
    re.S,
)


def _skip_without_frontend() -> None:
    if not AUDIT_HOOK.exists() or not AUDIT_PAGE.exists():
        pytest.skip("前端目录不存在（后端可脱离前端单独部署）")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _frontend_array(src: str, const_name: str) -> set[str]:
    """抠出 `export const NAME = ["a", "b"] as const;` 里的字符串集合。

    解析不出来返回**空集**（而不是抛），让调用方自己判"是不是解析失败" ——
    解析失败时如果直接拿空集去比，报错会变成"集合不相等"，看着像取值域写错了。
    """
    m = re.search(rf"{const_name}\s*=\s*\[(.*?)\]\s*as const", src, re.S)
    if not m:
        return set()
    return set(re.findall(r'"([^"]+)"', m.group(1)))


def _strip_comments_and_strings(src: str) -> str:
    """去掉**注释**（`//` 与 `/* */`）与**字符串字面量**后的源码。

    为什么非去不可（§1.12e 变异 B15 打出来的）：审计页的注释里写着
    "……必须过 `toIsoFromLocalInput`"，而 `_uses_outside_imports` 此前**只剥 import** ——
    于是"把真实调用删掉、只在注释里留个名字"这种退化**照样绿**。
    本仓对这条早有教训：**正则扫源码会匹配到你自己刚写的注释/docstring**，
    Python 侧靠 `ast.parse` 落语法结构；TSX 没有现成 parser，所以这里退一步：
    先把注释与字符串剥掉，再搜名字。

    字符串也一并替换成 `""` 占位：字符串里出现的名字同样不算"用了它"
    （`t("toIsoFromLocalInput")` 不构成接线）。

    已知局限：**不识别 JS 正则字面量**（`/a\\/b/` 里的 `//` 会被当行注释）。
    当前两个文件里没有正则字面量，且
    `test_the_comment_stripper_does_not_eat_real_code` 钉住"没剥过头" ——
    剥过头会让接线断言恒假，而**恒假看起来也是红**，红的原因却是判据坏了。
    """
    out: list[str] = []
    i, n = 0, len(src)
    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            j = src.find("\n", i)
            i = n if j == -1 else j
        elif ch == "/" and nxt == "*":
            j = src.find("*/", i + 2)
            i = n if j == -1 else j + 2
        elif ch in "\"'`":
            quote = ch
            i += 1
            while i < n:
                if src[i] == "\\":
                    i += 2
                    continue
                if src[i] == quote:
                    i += 1
                    break
                i += 1
            out.append('""')
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _strip_imports(src: str) -> str:
    """去掉全部 import 语句与注释后的源码。

    为什么要这一步：只查"文件里出现过这个名字"会被 **import 本身**或**注释**骗过 ——
    导入了但没调用照样命中，而那正是"接线漏了"的形态。
    顺序不能反：`_IMPORT_BLOCK` 要匹配 `from "..."` 的引号内容，
    所以**先剥 import、再剥注释与字符串**。
    """
    return _strip_comments_and_strings(_IMPORT_BLOCK.sub("", src))


def _uses_outside_imports(src: str, name: str) -> bool:
    """`name` 是否在 import 语句之外被用到（即真的接了线）。"""
    return re.search(rf"\b{re.escape(name)}\b", _strip_imports(src)) is not None


# ==================== 1. 过滤取值域：与后端集合相等 ====================
def test_outcome_vocabulary_matches_the_backend():
    """前端的结果选项必须与 `core.audit.OUTCOMES` **集合相等**。

    只多不少：多一个值 → 用户选它就 400。只少不多：少一个值 → 那个结果
    **在界面上筛不出来**（不是"看不到这条记录"，而是"没法只看这一类"），
    且页面上没有任何线索说明少了什么。
    """
    _skip_without_frontend()
    parsed = _frontend_array(_read(AUDIT_HOOK), "AUDIT_OUTCOMES")
    assert parsed, "没在前端 audit.ts 里解析出 AUDIT_OUTCOMES —— 守卫判据已失效，别当成通过"
    assert parsed == set(OUTCOMES), (
        f"前端 AUDIT_OUTCOMES 与后端 OUTCOMES 不一致："
        f"前端多出 {sorted(parsed - set(OUTCOMES))}，缺少 {sorted(set(OUTCOMES) - parsed)}"
    )


def test_actor_type_vocabulary_matches_the_backend():
    _skip_without_frontend()
    parsed = _frontend_array(_read(AUDIT_HOOK), "AUDIT_ACTOR_TYPES")
    assert parsed, "没在前端 audit.ts 里解析出 AUDIT_ACTOR_TYPES —— 守卫判据已失效"
    assert parsed == set(ACTOR_TYPES), (
        f"前端 AUDIT_ACTOR_TYPES 与后端 ACTOR_TYPES 不一致："
        f"前端多出 {sorted(parsed - set(ACTOR_TYPES))}，"
        f"缺少 {sorted(set(ACTOR_TYPES) - parsed)}"
    )


def test_the_vocabulary_guard_would_notice_a_drift():
    """**判据变异**：合成一份"多了一个值"的前端源码，解析 + 比较必须能判出不等。

    上面两条建立在"正则能从 `as const` 数组里抠出字符串"上。抠不出来时
    `assert parsed` 会红（好），但**抠错了**（如把注释里的词也捞进来）时会绿 ——
    所以这里证明解析与比较都是活的。
    """
    drifted = 'export const AUDIT_OUTCOMES = ["success", "denied", "failure", "partial"] as const;'
    parsed = _frontend_array(drifted, "AUDIT_OUTCOMES")
    assert parsed == {"success", "denied", "failure", "partial"}
    assert parsed != set(OUTCOMES)

    # 少了值也要能判出来（"筛不出来"那一半）
    shrunk = 'export const AUDIT_OUTCOMES = ["success"] as const;'
    assert _frontend_array(shrunk, "AUDIT_OUTCOMES") != set(OUTCOMES)


# ==================== 2. 接线：页面真的用了数据层与分页条 ====================
def test_the_page_calls_the_audit_hook_and_renders_the_pagination_bar():
    """页面必须**调用** `useAuditLogs` 并**渲染** `Pagination`。

    两条各自对应一类退化：

    - 不调 hook：页面在，但列表是空的（或另起一份 fetch，于是分页/过滤口径分叉）；
    - 不渲染分页条：审计表只增不减，界面只给第一页而**没有任何提示** ——
      用户会以为"就这些"，而少看的那几页里可能就有那次越权试探。
      （这正是 §1.12d 在执行记录/报告列表上修掉的病。）
    """
    _skip_without_frontend()
    page = _read(AUDIT_PAGE)
    assert _uses_outside_imports(page, "useAuditLogs"), (
        "审计页没有真的调用 useAuditLogs（只 import 不算接线）"
    )
    assert _uses_outside_imports(page, "Pagination"), (
        "审计页没有渲染 Pagination —— 列表只给第一页且无提示，用户会以为看到了全部"
    )


def test_the_page_converts_local_time_before_sending_it():
    """时间筛选必须过 `toIsoFromLocalInput`（本地串 → 带时区的 ISO）。

    不转换的现场：`datetime-local` 给 `"2026-09-16T10:00"`（无偏移量），
    后端按 **UTC** 解释它 → 实际筛的是"今天 18:00 之后"（东八区）。
    查出来空一片，而用户只会怀疑自己记错了时间。
    """
    _skip_without_frontend()
    page = _read(AUDIT_PAGE)
    assert _uses_outside_imports(page, "toIsoFromLocalInput"), (
        "审计页没把 datetime-local 的本地时间转成带时区的 ISO —— 会差 8 小时"
    )


def test_the_wiring_guard_would_notice_a_missing_call():
    """**判据变异**：只 import 不调用的源码必须判为"没接线"。

    这条钉住 `_uses_outside_imports` 的去 import 逻辑：如果它退化成"全文搜名字"，
    上面两条会被 import 语句本身骗过（**导入了但没调用**照样绿），
    而那正是"接线漏了"最常见的形态。
    """
    only_import = (
        'import { useAuditLogs } from "@/lib/hooks";\n'
        'import { Pagination } from "@/components/ui";\n'
    )
    assert not _uses_outside_imports(only_import, "useAuditLogs")
    assert not _uses_outside_imports(only_import, "Pagination")

    # 多行大括号 import 也要被整段剥掉（本仓的 import 多数是多行形态）
    multiline = (
        "import {\n  useAuditLogs,\n  outcomeLabel,\n} from \"@/lib/hooks\";\n"
        "export default function P() {}\n"
    )
    assert not _uses_outside_imports(multiline, "useAuditLogs")
    assert not _uses_outside_imports(multiline, "outcomeLabel")

    # 真调用了才判真
    wired = only_import + "const { data } = useAuditLogs({}, 1, 20);\n"
    assert _uses_outside_imports(wired, "useAuditLogs")


def test_a_name_mentioned_only_in_a_comment_does_not_count_as_wiring():
    """**判据变异**：只在注释 / 字符串里出现的名字**不算**接线。

    这条是变异 **B15** 打出来的真缺陷（不是"判据不敏感"，是**判据本身漏了一类输入**）：
    把页面里两处 `toIsoFromLocalInput(...)` 换成裸的 `draft.startLocal` 之后，
    `test_the_page_converts_local_time_before_sending_it` **仍然绿** ——
    因为审计页的注释里写着"必须过 `toIsoFromLocalInput`"，而剥 import 的逻辑
    没剥注释，于是注释替真实调用"顶了包"。

    这正是本仓那条老规矩的现场：**正则扫源码会匹配到你自己刚写的注释/docstring**。
    """
    commented = (
        'import { toIsoFromLocalInput } from "@/lib/hooks";\n'
        "// 这里必须过 `toIsoFromLocalInput`，否则会差 8 小时\n"
        "/* toIsoFromLocalInput(draft.startLocal) */\n"
        "export default function P() {}\n"
    )
    assert not _uses_outside_imports(commented, "toIsoFromLocalInput")

    # 字符串里提到也不算（`t("toIsoFromLocalInput")` 不构成接线）
    in_string = 'const label = "toIsoFromLocalInput";\n'
    assert not _uses_outside_imports(in_string, "toIsoFromLocalInput")

    # 真的调用了仍然要判真（别为了挡注释把真调用也挡掉）
    assert _uses_outside_imports(
        commented + "const q = toIsoFromLocalInput(draft.startLocal);\n",
        "toIsoFromLocalInput",
    )


def test_the_comment_stripper_does_not_eat_real_code():
    """**判据变异（反向）**：剥注释别剥过头。

    剥过头的症状很隐蔽：整份源码被清空 → 接线断言**恒假** → 看起来也是红，
    但那红的原因是判据坏了，不是接线断了；反过来若被清空后断言写成 `not ...`，
    就会**恒真**。所以这里钉住"剥完之后主体代码还在"。
    """
    _skip_without_frontend()
    stripped = _strip_imports(_read(AUDIT_PAGE))
    for marker in ("export default", "return (", "useAuditLogs(", "<Pagination"):
        assert marker in stripped, f"剥注释剥过头了：主体代码里的 {marker!r} 不见了"
