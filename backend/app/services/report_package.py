"""报告下载 / 离线打包（§3.14 报告生命周期的最后一段）。

`reports.py` 只交出可访问 URL（只能"打开"），而报告的真实用途是存档与转发。四种报告产物形态不同，
下载分两个动作：

| 报告类型 | 磁盘形态 | `/download` | `/package` |
|---|---|---|---|
| ``json``        | 无产物 | 现导出摘要 JSON | 摘要 + 说明 |
| ``xhtml``       | 单文件 report.html（self-contained，截图 data: URI） | 原文件 | 原文件 + 摘要 |
| ``builtin``     | 单文件 report.html（截图 /uploads URL） | 原文件 | 原文件 + 截图本地化 |
| ``native_html`` | 单文件 native.html（同上） | 原文件 | 原文件 + 截图本地化 |
| ``allure``      | 一整个目录 | 拒绝（见下） | 整棵目录树 |

allure 不给单文件下载：数据全在同目录的 `data/`/`widgets/`，单下 index.html 是永远转圈的空白页。
截图本地化：builtin/native_html 的截图走 /uploads 相对 URL（平台在跑才解析得开），打包时把引到的截图
收进 `assets/uploads/` 并就地改写引用；xhtml 已是 data: URI、不用动。
截图文件已删/引用越界时保留原样 /uploads 链接并在备注报数（改成打不开的相对路径会把"图没了"伪装成"路径写错"）。
"""
from __future__ import annotations

import io
import json
import os
import re
import zipfile
from typing import Any

from app.config import settings
from app.core.exceptions import BadRequestError
from app.core.paths import safe_join
from app.services.allure import ALLURE_MOUNT, ALLURE_ROOT
from app.services.html_report import HTML_MOUNT, HTML_ROOT

# 报告类型 → 产物形态。**未列出的类型一律当"不认识"**：`POST /reports/generate` 的
# report_type 是外部字符串、没有白名单校验（历史行为），下载侧不能假定它只有这几种。
SINGLE_FILE_TYPES = frozenset({"xhtml", "builtin", "native_html"})
DIR_TYPES = frozenset({"allure"})
SUMMARY_ONLY_TYPES = frozenset({"json"})

# 打包体积上限：先按文件大小求和判定、再动手压，避免在内存里堆出一个几百兆的 zip。
MAX_PACKAGE_BYTES = 200 * 1024 * 1024

# 包内固定文件一律带 `prism-` 前缀：allure 官方报告的目录里本来就有一堆 index.html /
# app.js / widgets/summary.json，前缀是为了**永远不可能**与它们撞名（撞名后 zip 里会
# 出现两个同名条目，解压时谁覆盖谁看实现，人打开的可能是我们写的那份）。
SUMMARY_NAME = "prism-summary.json"
README_NAME = "prism-README.txt"
ASSET_DIR = "assets/uploads"

# 报告 HTML 里的截图引用：`<img src='/uploads/ui-screenshots/x.png'>` 与外层的 `<a href=...>`。
# 单双引号都认（`report_detail` 用单引号，别处未必）。带 ? 或 # 的地址不改写（见模块注释）。
_UPLOAD_PREFIX = settings.UPLOAD_PUBLIC_PREFIX.rstrip("/") or "/uploads"
_REF_RE = re.compile(
    r"(?P<attr>\b(?:src|href))(?P<eq>\s*=\s*)(?P<q>['\"])(?P<url>"
    + re.escape(_UPLOAD_PREFIX)
    + r"/[^'\"]+)(?P=q)"
)

# 只有这两个挂载点下面才有报告产物；落库的 report_path 必须能落到其中一个之内。
_MOUNTS: tuple[tuple[str, str], ...] = (
    (HTML_MOUNT, HTML_ROOT),
    (ALLURE_MOUNT, ALLURE_ROOT),
)


def artifact_kind(report_type: str | None) -> str:
    """报告类型 → 产物形态：``single`` / ``dir`` / ``summary`` / ``unknown``。"""
    if report_type in SINGLE_FILE_TYPES:
        return "single"
    if report_type in DIR_TYPES:
        return "dir"
    if report_type in SUMMARY_ONLY_TYPES:
        return "summary"
    return "unknown"


def resolve_report_target(report_path: str | None) -> str | None:
    """把落库的 `report_path` 还原成磁盘上的**绝对**路径；形态不认识回 ``None``。

    两种形态都要认（历史落库口径就是两种，见 `reports.generate_allure`）：

    - **可访问 URL**：``/html-reports/record-3/native.html``、
      ``/allure-reports/record-3/html/index.html`` —— 按挂载点前缀换成对应磁盘根；
    - **磁盘相对路径**：``reports_output/allure/record-3/results`` —— allure 没能出
      HTML 时落库的是 `results_dir`。

    越界一律拒绝，不是"返回 None 然后当没这回事"：
    `safe_join` 遇到 `..` 抛 `BadRequestError`（400 而不是静默读到报告根之外的文件），
    根之外的绝对路径（`/etc/passwd`、`C:\\Windows\\win.ini`）回 None。**这道闸是必须的**：
    `report_path` 虽然目前全由服务端写，但它是一列普通 TEXT，改库或未来新增写入点都能塞进来。
    """
    if not report_path:
        return None
    raw = report_path.replace("\\", "/").strip()
    if not raw:
        return None

    for mount, root in _MOUNTS:
        prefix = mount.rstrip("/") + "/"
        if raw.startswith(prefix):
            segs = [s for s in raw[len(prefix):].split("/") if s]
            if not segs:
                return None
            return safe_join(root, *segs)

    target = os.path.abspath(raw)
    for _, root in _MOUNTS:
        base = os.path.abspath(root)
        if target == base or target.startswith(base + os.sep):
            return target
    return None


def download_filename(report_id: int, record_id: int, report_type: str | None, ext: str) -> str:
    """下载文件名：**纯 ASCII、可预测**。

    不用报告名/记录名拼：那两个字段是用户输入的中文（还可能带 `/`、引号、换行），
    进 `Content-Disposition` 要么被浏览器截断、要么要跟 RFC 5987 编码纠缠一轮。
    `report_type` 同样是外部字符串（`generate` 端点不校验），所以照样过一遍白名单挤压。
    """
    kind = re.sub(r"[^A-Za-z0-9_.-]", "_", str(report_type or "report"))[:32] or "report"
    return f"prism-report-{report_id}-record-{record_id}-{kind}.{ext}"


def _iter_tree(root: str) -> list[tuple[str, str]]:
    """目录树 → [(zip 内相对路径, 磁盘绝对路径)]，按路径排序（包内顺序稳定）。"""
    out: list[tuple[str, str]] = []
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            out.append((rel, full))
    return sorted(out)


def _total_size(entries: list[tuple[str, str]]) -> int:
    total = 0
    for _arc, full in entries:
        try:
            total += os.path.getsize(full)
        except OSError:
            continue
    return total


def _human_size(n: int) -> str:
    """体积说人话。整除到 MB 会把 4KB 写成 `0MB`，错误信息里那是句废话。"""
    if n >= 1024 * 1024:
        return f"{n / 1024 / 1024:.1f}MB"
    if n >= 1024:
        return f"{n / 1024:.1f}KB"
    return f"{n}B"


def _localize_assets(
    html: str,
    zf: zipfile.ZipFile,
    added: set[str],
    notes: dict[str, int],
    package_size: list[int],
) -> str:
    """把 HTML 里的 `/uploads/...` 引用收进包内 ``assets/uploads/``并就地改写。

    改写只发生在**文件真被收进包里**的那一刻（`added` 记账去重，同一张图被 `<a>` 与
    `<img>` 各引一次也只存一份）。收不进来的原样留着 + 计数，由调用方如实报给用户。
    """

    def _sub(m: re.Match[str]) -> str:
        url = m.group("url")
        if "?" in url or "#" in url:
            notes["skipped"] += 1
            return m.group(0)
        rel = url[len(_UPLOAD_PREFIX):].lstrip("/")
        segs = [s for s in rel.split("/") if s]
        if not segs:
            notes["skipped"] += 1
            return m.group(0)
        arc = f"{ASSET_DIR}/" + "/".join(segs)
        if arc not in added:
            try:
                src = safe_join(settings.UPLOAD_DIR, *segs)
            except BadRequestError:
                # HTML 里出现越界引用（`/uploads/../../x`）：不收、不改写，计进 skipped。
                notes["skipped"] += 1
                return m.group(0)
            if not os.path.isfile(src):
                notes["missing"] += 1
                return m.group(0)
            try:
                asset_size = os.path.getsize(src)
            except OSError:
                notes["missing"] += 1
                return m.group(0)
            if package_size[0] + asset_size > MAX_PACKAGE_BYTES:
                notes["skipped"] += 1
                return m.group(0)
            try:
                zf.write(src, arc)
            except OSError:
                notes["missing"] += 1
                return m.group(0)
            package_size[0] += asset_size
            added.add(arc)
            notes["copied"] += 1
        return f"{m.group('attr')}{m.group('eq')}{m.group('q')}{arc}{m.group('q')}"

    return _REF_RE.sub(_sub, html)


def _readme(
    *,
    report_id: int,
    record_id: int,
    report_type: str | None,
    kind: str,
    entry: str | None,
    notes: dict[str, int],
    target: str | None,
) -> str:
    lines = [
        "Prism 测试报告离线包",
        "",
        f"报告记录：#{report_id}（执行记录 #{record_id}）",
        f"报告类型：{report_type or '未知'}",
        f"包内摘要：{SUMMARY_NAME}（平台按执行记录算出的通过率/耗时/失败明细）",
    ]
    if entry:
        lines.append(f"打开方式：解压后打开 {entry}")
    elif kind == "summary":
        lines.append(
            "打开方式：本报告类型（json 摘要）没有 HTML 产物，包内只有摘要与本说明。"
        )
    else:
        lines.append(
            "打开方式：本报告在服务器磁盘上已经没有产物文件，包内只有摘要与本说明。"
        )

    if kind == "dir":
        lines += [
            "",
            "【Allure 报告必须整目录一起看】",
            "index.html 只是个壳，数据在同目录的 data/ 与 widgets/ 里。",
            "请解压整个包后再打开 index.html，不要只把 index.html 单独拷走。",
        ]
    if notes["copied"]:
        lines += [
            "",
            f"【截图已随包本地化 {notes['copied']} 张】",
            f"报告里的 /uploads/... 引用已改写成包内 {ASSET_DIR}/ 下的相对路径，",
            "因此离线打开也能看到截图，不需要平台在跑。",
        ]
    if notes["missing"] or notes["skipped"]:
        lines += [
            "",
            f"【有 {notes['missing'] + notes['skipped']} 处截图未能随包带走】",
            "这些引用**保持原样**（仍是 /uploads/... 的平台地址），没有改成包内路径——",
            "改了会把「图已不在磁盘上」伪装成「路径写错了」。",
            "想补回截图：在平台内打开这份报告，或重跑一次该用例。",
        ]
    if target and kind == "single":
        lines += ["", f"源文件：{os.path.basename(target)}"]
    lines += [
        "",
        "本包由 Prism 平台生成，内容即服务器磁盘上报告产物的原样拷贝（截图引用除外）。",
    ]
    return "\n".join(lines) + "\n"


def build_report_zip(
    *,
    report_id: int,
    record_id: int,
    report_type: str | None,
    report_path: str | None,
    summary: dict[str, Any] | None,
) -> tuple[bytes, dict[str, Any]]:
    """打一个**可离线打开**的报告 zip。

    :return: ``(zip 字节, info)``；`info` 含 `entry`（包内入口文件）/ `files`（条目数）/
        `copied` / `missing` / `skipped`（截图三态计数）/ `bytes`（包大小），供调用方
        据实拼提示文案——"下载好了"与"下载好了但 2 张图没跟来"是两句不同的话。

    体积超限抛 `BadRequestError`（不是压完再说"太大了"：那样已经吃掉一份内存）。
    """
    kind = artifact_kind(report_type)
    target = resolve_report_target(report_path)

    entries: list[tuple[str, str]] = []
    if target and os.path.isdir(target):
        entries = _iter_tree(target)
    elif target and os.path.isfile(target) and kind == "dir":
        # **allure 落库的是 `.../html/index.html` 这个文件，产物却是它所在的整棵树**。
        # 只收那一个 index.html，解压出来就是一张永远转圈的空白页（数据在 data/ 与
        # widgets/ 里）——那正是这一支不给单文件下载的理由，打包侧不能自己再犯一遍。
        entries = _iter_tree(os.path.dirname(target))
    elif target and os.path.isfile(target):
        entries = [(os.path.basename(target), target)]

    size = _total_size(entries)
    if size > MAX_PACKAGE_BYTES:
        raise BadRequestError(
            f"报告产物 {_human_size(size)}，超过打包上限 {_human_size(MAX_PACKAGE_BYTES)}；"
            f"请直接在服务器上取 {target}（或先清掉该目录下的历史产物）。"
        )

    notes = {"copied": 0, "missing": 0, "skipped": 0}
    package_size = [size]
    added: set[str] = set()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arc, full in entries:
            if arc.lower().endswith((".html", ".htm")):
                try:
                    with open(full, "r", encoding="utf-8", errors="replace") as f:
                        html = f.read()
                except OSError:
                    # 报告文件读不动就跳过这一条，不要让整包失败（其余文件仍有价值）
                    continue
                localized = _localize_assets(html, zf, added, notes, package_size)
                zf.writestr(arc, localized)
            else:
                try:
                    zf.write(full, arc)
                except OSError:
                    continue
            added.add(arc)

        # 入口文件：目录型优先 index.html，单文件型就是它自己
        entry = None
        if kind == "dir":
            entry = "index.html" if "index.html" in added else None
        elif entries:
            entry = entries[0][0]

        zf.writestr(
            SUMMARY_NAME,
            json.dumps(summary or {}, ensure_ascii=False, indent=2),
        )
        zf.writestr(
            README_NAME,
            _readme(
                report_id=report_id,
                record_id=record_id,
                report_type=report_type,
                kind=kind,
                entry=entry,
                notes=notes,
                target=target,
            ),
        )

    data = buf.getvalue()
    return data, {
        "entry": entry,
        "files": len(added) + 2,
        "bytes": len(data),
        **notes,
    }
