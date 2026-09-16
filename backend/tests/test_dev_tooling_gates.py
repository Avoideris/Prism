"""开发工具链门禁（§1.13）：ESLint 配置、CI workflow、Pydantic v2 配置形态。

这三件事的共同点是「**少了、错了都不报错**」：

- `frontend/` 里没有 ESLint 配置文件时，`npm run lint`（= 裸 `next lint`）**不会报错**，
  它会进入**交互式初始化**问你要 Strict 还是 Base。本机手跑看不出问题（人看得见提示、
  随手选一个就过去了），CI 上 stdin 是关闭的 → 退出码 1，而"为什么红"要翻日志才知道。
- CI workflow 里写了 `npm run type-check` 而 `package.json` 里叫 `typecheck` 时，
  只有真推到远端才发现（本仓此前**根本没有 `.github/`**，等于没人跑过）。
- Pydantic v2 的 `class Config` 只**打一条 `DeprecationWarning`**，用例照样全绿；
  等 Pydantic v3 才变成硬错误。告警不是错误，所以没人会被红逼着改。

三条判据都刻意落在**语法结构**上（JSON 解析 / `ast.parse`），不靠"文件里出现过这个词"
—— 后者会被注释与 import 名单骗过。
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "backend"
FRONTEND = REPO / "frontend"
WORKFLOWS = REPO / ".github" / "workflows"

# Next 认得的 ESLint 配置文件名（`.eslintrc*` 旧式 + `eslint.config.*` 扁平式）。
ESLINT_CONFIGS = (
    ".eslintrc.json",
    ".eslintrc.js",
    ".eslintrc.cjs",
    ".eslintrc.yaml",
    ".eslintrc.yml",
    "eslint.config.js",
    "eslint.config.mjs",
    "eslint.config.cjs",
)


# ==================== 前端 ESLint 配置 ====================
def _eslint_config() -> Path | None:
    for name in ESLINT_CONFIGS:
        p = FRONTEND / name
        if p.is_file():
            return p
    return None


def _strip_js_comments(src: str) -> str:
    """去掉 `//` 与 `/* */` 注释。

    **不剥字符串字面量** —— 这里要找的正是 `"next/core-web-vitals"` 这个字符串。
    已知局限：会误伤字符串里的 `//`（如 `"http://…"`），ESLint 配置里不会出现。
    """
    src = re.sub(r"/\*.*?\*/", " ", src, flags=re.S)
    return re.sub(r"//[^\n]*", " ", src)


def test_frontend_has_an_eslint_config():
    """`frontend/` 下必须有 ESLint 配置文件，否则 `next lint` 会进交互式初始化。

    实测（2026-09-16，stdin 关闭）：`npm run lint` 打印
    `? How would you like to configure ESLint?` 后以**退出码 1** 结束。
    """
    if not FRONTEND.is_dir():  # 后端可以脱离前端目录单独部署
        pytest.skip("frontend/ 不存在，跳过前端工具链校验")
    assert _eslint_config() is not None, (
        f"frontend/ 下没有任何 ESLint 配置（找过 {list(ESLINT_CONFIGS)}）—— "
        "`npm run lint` 会进入交互式初始化，CI 上直接退出码 1"
    )


def test_the_eslint_config_extends_a_next_preset():
    """配置里必须挂 Next 的预设。

    只"存在一个配置文件"是不够的：`{}` 也能让 `next lint` 不再提问，但 Next 自己的规则
    （`@next/next/no-img-element`、`@next/next/no-html-link-for-pages` 等）一条都不会跑，
    而 `next lint` 只会打印一句"recommend adding the Next.js ESLint plugin"当提示。
    """
    if not FRONTEND.is_dir():
        pytest.skip("frontend/ 不存在，跳过前端工具链校验")
    path = _eslint_config()
    if path is None:
        pytest.skip("没有 ESLint 配置（由 test_frontend_has_an_eslint_config 负责报红）")

    raw = path.read_text(encoding="utf-8")
    if path.suffix == ".json":
        # JSON 不允许注释，解析本身就是一次结构校验；再序列化回去统一成一种形态
        text = json.dumps(json.loads(raw), ensure_ascii=False)
    else:
        text = _strip_js_comments(raw)

    assert re.search(r"""["']next[/"']""", text), (
        f"{path.name} 里没有 Next 预设（如 \"next/core-web-vitals\"）—— "
        "Next 专属规则不会生效"
    )


# ==================== CI workflow ====================
def _workflow_files() -> list[Path]:
    if not WORKFLOWS.is_dir():
        return []
    return sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")])


def test_there_is_a_ci_workflow():
    """仓里必须有 CI workflow（远端是 GitHub）。"""
    if not WORKFLOWS.is_dir():
        pytest.skip(".github/workflows 不存在，跳过 CI 校验")
    assert _workflow_files(), f"{WORKFLOWS} 里没有任何 .yml/.yaml"


def test_every_npm_command_in_ci_maps_to_a_real_script():
    """CI 里出现的 `npm run <x>` / `npm test` 必须在 `frontend/package.json` 里存在。

    npm 对不存在的 script 是**报错退出**的，所以这条不是"防静默"而是"防只在远端才发现"
    —— 本仓此前没有 `.github/`，这类错字没有本地落点。
    """
    if not WORKFLOWS.is_dir():
        pytest.skip(".github/workflows 不存在，跳过 CI 校验")
    scripts = set(json.loads((FRONTEND / "package.json").read_text(encoding="utf-8"))["scripts"])

    # npm 自带子命令（不查 package.json）。`test` **不**在列 —— 它是 `npm test` 的 script 别名。
    builtin = {
        "ci", "install", "i", "add", "remove", "rm", "update", "audit", "fund",
        "publish", "exec", "init", "ls", "outdated", "prune", "rebuild", "run",
        "link", "pack", "version", "view", "config", "cache", "doctor", "explain",
        "help", "why", "dedupe", "login", "logout", "ping", "root", "prefix",
    }

    bad: list[str] = []
    for wf in _workflow_files():
        text = wf.read_text(encoding="utf-8")
        for name in re.findall(r"\bnpm (?:run )?([A-Za-z0-9:_-]+)", text):
            if name in builtin:
                continue
            if name not in scripts:
                bad.append(f"{wf.name}: npm run {name}")
    assert not bad, f"CI 引用了不存在的 npm script：{bad}（可用：{sorted(scripts)}）"


def test_every_working_directory_in_ci_exists():
    """CI 里的 `working-directory:` 必须是真的目录。

    写错时 GitHub 的行为是**在该目录创建失败后仍继续**，报错停在后面某一步
    （"no such file or directory" 指向 `npm ci` 之类），根因被埋掉。
    """
    if not WORKFLOWS.is_dir():
        pytest.skip(".github/workflows 不存在，跳过 CI 校验")
    missing: list[str] = []
    for wf in _workflow_files():
        text = wf.read_text(encoding="utf-8")
        for value in re.findall(r"working-directory:\s*([^\s#]+)", text):
            if "${{" in value:  # 表达式，静态判不了
                continue
            if not (REPO / value).is_dir():
                missing.append(f"{wf.name}: {value}")
    assert not missing, f"CI 引用了不存在的 working-directory：{missing}"


def test_ci_filters_the_same_linux_hostile_packages_as_the_dockerfile():
    """CI 安装后端依赖时的过滤正则，必须与 `backend/Dockerfile` 的**同一条**。

    为什么值得一条守卫：`ddddocr` / `quickjs` / `dmPython` 在 Linux 上不一定有现成 wheel，
    代码对它们全是探测式降级，所以 Docker 构建会 `grep -vE` 掉。CI 若自己再写一份清单，
    两处漂移的后果是"本地能跑、CI 不能"或反过来，而且**两边都不报错**，只是结果不同。
    """
    if not WORKFLOWS.is_dir():
        pytest.skip(".github/workflows 不存在，跳过 CI 校验")
    dockerfile = (BACKEND / "Dockerfile").read_text(encoding="utf-8")
    m = re.search(r"grep -vE '([^']+)'", dockerfile)
    assert m, "backend/Dockerfile 里找不到 `grep -vE '<过滤正则>'` —— 过滤约定被改掉了？"
    expected = m.group(1)

    patterns: list[tuple[str, str]] = []
    for wf in _workflow_files():
        for p in re.findall(r"grep -vE '([^']+)'", wf.read_text(encoding="utf-8")):
            patterns.append((wf.name, p))

    assert patterns, (
        "CI 里没有任何 `grep -vE` 过滤 —— 若确实换了安装方式（预构建镜像 / 单独清单），"
        "请同步更新这条守卫，别让它变成空判据"
    )
    diff = [(name, p) for name, p in patterns if p != expected]
    assert not diff, (
        f"CI 的过滤正则与 backend/Dockerfile 不一致：{diff}，Dockerfile 里是 {expected!r}"
    )


# ==================== Pydantic v2 配置形态 ====================
def _nested_config_classes(src: str) -> list[tuple[str, int]]:
    """源码里**嵌套**的 `class Config`：返回 [(外层类名, 行号)]。

    用 `ast.parse` 而不是搜字符串 —— 搜字符串会匹配到注释、docstring 与本文档自己的
    示例文本。判据落在"有一个 ClassDef 直接嵌在另一个 ClassDef 体内"这个语法结构上，
    Pydantic v1 的 `class Config` 正是这个形状（v2 的正确写法是类属性 `model_config`）。
    """
    out: list[tuple[str, int]] = []
    for node in ast.walk(ast.parse(src)):
        if not isinstance(node, ast.ClassDef):
            continue
        for child in node.body:
            if isinstance(child, ast.ClassDef) and child.name == "Config":
                out.append((node.name, child.lineno))
    return out


def test_the_nested_class_scanner_actually_sees_a_nested_class():
    """反向判据：扫描器本身得是活的。

    没有这条，"扫描器写坏 → 永远返回空 → 主判据恒绿"是看不出来的 —— 而恒绿看起来
    和"仓库很干净"一模一样。这里喂一段**合成的** v1 风格模型，它必须被认出来。
    """
    sample = (
        "class Foo(BaseModel):\n"
        "    x: int\n"
        "\n"
        "    class Config:\n"
        "        from_attributes = True\n"
    )
    assert _nested_config_classes(sample) == [("Foo", 4)]


def test_no_pydantic_v1_style_class_config_remains():
    """`app/` 下不得再有 Pydantic v1 风格的 `class Config`。

    v2 里它是兼容层，只打 `PydanticDeprecatedSince20`；用例全绿、接口全对，
    所以新写一个模型时很容易又照抄一遍旧写法（本仓 13 处就是这么攒下来的）。
    这条把它钉住：新模型必须写 `model_config = ConfigDict(...)`。
    """
    app_dir = BACKEND / "app"
    if not app_dir.is_dir():
        pytest.skip("backend/app 不存在，跳过 Pydantic 形态校验")
    found: list[str] = []
    for path in sorted(app_dir.rglob("*.py")):
        for outer, lineno in _nested_config_classes(path.read_text(encoding="utf-8")):
            found.append(f"{path.relative_to(REPO)}:{lineno}（{outer} 内）")
    assert not found, (
        "这些地方还在用 Pydantic v1 的 `class Config`（会打 DeprecationWarning，v3 会硬失败）："
        f"{found}；请改成 `model_config = ConfigDict(from_attributes=True)`"
    )
