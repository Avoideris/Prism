"""Chrome/Edge 浏览器自带录制器（DevTools → Recorder）导出的 JSON → Playwright pytest 文本。

**为什么需要这一层**：平台部署到远程服务器后，「服务器浏览器」那条路要么看不见窗口
（Linux 容器没有桌面），要么得给镜像塞一整套 noVNC；而「我的电脑」那条路要求每个用户
本机装 Python + playwright + 浏览器内核。浏览器自带的录制器是唯一**本机零安装**的入口：
Chrome / Edge 自带（F12 → 录制器/Recorder），录完导出一份 JSON，扔给平台即可。

**为什么翻成 pytest 文本而不是直接生成步骤 JSON**：录制与解析之间唯一的契约是
`--target=python-pytest` 文本（见 codegen_parser 模块注释）。翻成同一种文本后，下游
`parse_codegen_script` / `_materialize_recorded_steps` / 执行侧、以及「按脚本重新生成
步骤」全部零改动，脚本本身还能留档给用户对照——多一种录制来源，不多一条解析链路。

**Recorder JSON 长什么样**（即 @puppeteer/replay 格式）::

    {"title": "Recording 2026/9/5", "steps": [
      {"type": "setViewport", "width": 1200, "height": 800, ...},
      {"type": "navigate", "url": "http://127.0.0.1:3066/login"},
      {"type": "click", "target": "main",
       "selectors": [["aria/用户名"], ["#username"], ["xpath///*[@id=\\"username\\"]"]]},
      {"type": "change", "value": "admin", "selectors": [["#username"]]},
      {"type": "keyDown", "key": "Enter", "selectors": [["#password"]]},
      {"type": "keyUp", "key": "Enter", ...}
    ]}

`selectors` 是**多套候选**（同一个元素的不同定位法），每套本身又可能是多段
（穿 iframe / shadow root）。取哪一套见 `_pick_selector`。

**翻不了的照实报**：Recorder 的 scroll / 网络模拟 / 自定义步骤在本平台没有对应动作，
宁可留一行注释 + 一条 warning 让用户看见「这几步没进去」，也不要静默丢掉。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any


class RecorderImportError(ValueError):
    """导入的内容压根不是一份可用的 Recorder 录制（调用方转 400）。"""


@dataclass
class ConvertResult:
    """转换产物。`script` 直接喂给 `_materialize_recording`。"""

    script: str
    title: str
    url: str
    action_count: int
    warnings: list[str] = field(default_factory=list)


# Recorder 的选择器前缀。css 没有前缀，所以不在表里。
_PREFIX_XPATH = "xpath/"
_PREFIX_TEXT = "text/"
# aria/ 只给出可访问名、不给角色，映射不到 get_by_role；pierce/ 是 shadow 专用语法。
# 两者都不是 Playwright 的公开选择器引擎，宁可跳过也不要生成一条跑不起来的脚本。
_PREFIX_UNUSABLE = ("aria/", "pierce/")

# 只有这些键值得单独成一步。普通字符键由 change 步骤（整串 value）覆盖，
# 再按一次会把内容打两遍。
_SPECIAL_KEYS = {
    "Enter",
    "Tab",
    "Escape",
    "Backspace",
    "Delete",
    "ArrowUp",
    "ArrowDown",
    "ArrowLeft",
    "ArrowRight",
    "Home",
    "End",
    "PageUp",
    "PageDown",
}

# 选择器像 <select> 时改用 select_option：对 select 元素 fill() 会直接抛错。
# 只是启发式——JSON 里没有标签名信息，命中不了就退回 fill（用户可在步骤里改）。
_SELECT_TAG = re.compile(r"(?:^|[\s>+~(])select(?=[\s.#\[:>,)]|$)", re.IGNORECASE)


def _lit(text: str) -> str:
    """生成 Python 字符串字面量。

    走 json.dumps 而不是手写引号：选择器里带引号、反斜杠、换行、中文都很常见，
    手拼一定会拼出语法错误的脚本（而且那是可执行文本，不该有注入面）。
    """
    return json.dumps(text, ensure_ascii=False)


def _normalize_candidate(candidate: Any) -> list[str]:
    """一套候选 → 段列表。Recorder 里它可能是字符串，也可能是字符串数组。"""
    if isinstance(candidate, str):
        return [candidate]
    if isinstance(candidate, list):
        return [str(p) for p in candidate if isinstance(p, str) and p.strip()]
    return []


def _translate_part(part: str) -> str | None:
    """一段候选 → Playwright 选择器串。返回 None 表示这段用不了。"""
    if part.startswith(_PREFIX_UNUSABLE):
        return None
    if part.startswith(_PREFIX_XPATH):
        raw = part[len(_PREFIX_XPATH) :]
        if not raw:
            return None
        # parser 按开头判 xpath（// 或 xpath= 或 (//），相对路径要补前缀才认得
        return raw if raw.startswith(("//", "(/", "xpath=")) else f"xpath={raw}"
    if part.startswith(_PREFIX_TEXT):
        raw = part[len(_PREFIX_TEXT) :]
        return f"text={raw}" if raw else None
    return part


def _rank(part: str) -> int:
    """候选优先级：css 最好（元素管理里看得懂、改得动），其次 xpath，再次 text。"""
    if part.startswith(_PREFIX_UNUSABLE):
        return 99
    if part.startswith(_PREFIX_XPATH):
        return 1
    if part.startswith(_PREFIX_TEXT):
        return 2
    return 0


def _pick_selector(step: dict, index: int, warnings: list[str]) -> str | None:
    """从多套候选里挑一套，翻成 Playwright 选择器串。"""
    raw_candidates = step.get("selectors")
    if not isinstance(raw_candidates, list):
        return None

    ranked: list[tuple[int, list[str]]] = []
    for candidate in raw_candidates:
        parts = _normalize_candidate(candidate)
        if parts:
            ranked.append((_rank(parts[0]), parts))
    if not ranked:
        return None

    ranked.sort(key=lambda item: item[0])
    best_rank, parts = ranked[0]
    if best_rank == 99:
        warnings.append(
            f"第 {index} 步（{step.get('type')}）只录到 aria/pierce 选择器，无法转成可执行定位器，已跳过"
        )
        return None

    translated = [t for t in (_translate_part(p) for p in parts) if t]
    if not translated:
        return None
    if len(translated) > 1:
        # Playwright 的 >> 能串联选择器（含穿透 shadow root），但跨 iframe 不行
        warnings.append(
            f"第 {index} 步的定位器有 {len(translated)} 段（可能在 iframe 或 shadow DOM 里），"
            f"已按 ' >> ' 串联，执行前请在步骤里确认"
        )
    return " >> ".join(translated)


def _viewport_line(step: dict) -> str | None:
    width, height = step.get("width"), step.get("height")
    if isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0:
        # parser 的 _SKIP_METHODS 收了 set_viewport_size，不会变成步骤；
        # 但脚本要照实留着——录制时的窗口尺寸会影响响应式布局下的元素可见性。
        return f"page.set_viewport_size({{\"width\": {width}, \"height\": {height}}})"
    return None


def convert_recorder_json(raw: str | bytes | dict) -> ConvertResult:
    """Recorder JSON → pytest 脚本文本。

    失败只有一种：整份内容不是可用的录制（抛 `RecorderImportError`）。
    单个步骤翻不了一律记 warning 并继续——录出十步进去八步，也比一步都进不去有用。
    """
    if isinstance(raw, dict):
        data: Any = raw
    else:
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else (raw or "")
        if not text.strip():
            raise RecorderImportError("内容为空：请粘贴录制器导出的 JSON，或直接选择导出的 .json 文件")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise RecorderImportError(
                f"JSON 解析失败（第 {exc.lineno} 行第 {exc.colno} 列）：{exc.msg}。"
                "请确认用的是录制器的「导出 → JSON」，而不是导出成 Puppeteer 脚本"
            ) from exc

    if not isinstance(data, dict):
        raise RecorderImportError("这不是一份录制文件：顶层应该是对象，且带 steps 数组")
    steps = data.get("steps")
    if not isinstance(steps, list) or not steps:
        raise RecorderImportError("录制里没有 steps：请确认录制已停止并成功导出")

    title = str(data.get("title") or "").strip() or "浏览器录制"
    warnings: list[str] = []
    body: list[str] = []
    first_url = ""
    action_count = 0

    for position, item in enumerate(steps, start=1):
        if not isinstance(item, dict):
            warnings.append(f"第 {position} 步不是对象，已跳过")
            continue
        kind = str(item.get("type") or "")

        if kind == "setViewport":
            line = _viewport_line(item)
            if line:
                body.append(line)
            continue

        if kind == "navigate":
            url = str(item.get("url") or "").strip()
            if not url:
                warnings.append(f"第 {position} 步 navigate 没有 url，已跳过")
                continue
            first_url = first_url or url
            body.append(f"page.goto({_lit(url)})")
            action_count += 1
            continue

        if kind == "keyUp":
            continue  # 与 keyDown 成对出现，只按一次就够

        if kind == "keyDown":
            key = str(item.get("key") or "")
            if key not in _SPECIAL_KEYS:
                continue
            selector = _pick_selector(item, position, warnings)
            # 没有定位器时按在 body 上：Recorder 里全局快捷键就是这种形态
            target = _lit(selector) if selector else _lit("body")
            body.append(f"page.press({target}, {_lit(key)})")
            action_count += 1
            continue

        if kind in {"click", "doubleClick", "hover", "change"}:
            button = str(item.get("button") or "").strip()
            if kind == "click" and button and button != "primary":
                warnings.append(f"第 {position} 步是{button}键点击，平台没有对应动作，已跳过")
                continue
            selector = _pick_selector(item, position, warnings)
            if not selector:
                if item.get("selectors"):
                    continue  # _pick_selector 已经记过原因
                warnings.append(f"第 {position} 步（{kind}）没有定位器，已跳过")
                continue
            if kind == "click":
                body.append(f"page.click({_lit(selector)})")
            elif kind == "doubleClick":
                body.append(f"page.dblclick({_lit(selector)})")
            elif kind == "hover":
                body.append(f"page.hover({_lit(selector)})")
            else:
                value = str(item.get("value") or "")
                method = "select_option" if _SELECT_TAG.search(selector) else "fill"
                body.append(f"page.{method}({_lit(selector)}, {_lit(value)})")
            action_count += 1
            continue

        if kind == "waitForElement":
            selector = _pick_selector(item, position, warnings)
            if not selector:
                continue
            # 落成「断言可见」步骤：Recorder 的 waitForElement 默认就是等它出现
            body.append(f"expect(page.locator({_lit(selector)})).to_be_visible()")
            action_count += 1
            continue

        if kind == "waitForExpression":
            warnings.append(f"第 {position} 步是表达式等待（waitForExpression），平台没有对应动作，已跳过")
            body.append(f"# 未转换：waitForExpression {item.get('expression')!r}")
            continue

        if kind in {"close", "emulateNetworkConditions"}:
            continue  # 浏览器骨架动作，跟用户操作无关

        warnings.append(f"第 {position} 步是 {kind or '未知类型'}，平台没有对应动作，已跳过")
        body.append(f"# 未转换的录制步骤：{kind}")

    if action_count == 0:
        raise RecorderImportError(
            "这份录制里没有可转换的操作步骤（只有窗口尺寸/滚动之类），请录一段包含点击或输入的操作后再导入"
        )

    header = (
        "# 由浏览器自带录制器（DevTools Recorder）导入生成\n"
        f"# 原始录制名称：{title}\n"
        "from playwright.sync_api import Page, expect\n"
        "\n"
        "\n"
        "def test_imported_recording(page: Page) -> None:\n"
    )
    script = header + "".join(f"    {line}\n" for line in body)
    return ConvertResult(
        script=script,
        title=title,
        url=first_url,
        action_count=action_count,
        warnings=warnings,
    )
