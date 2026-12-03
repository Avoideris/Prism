"""测试报告 API：基于执行记录生成报告摘要 + 查询。

四种报告并存，来源与产出时机各不相同：
- ``json``        —— 本模块从 `record.logs` 现算的摘要（通过率、耗时分布、失败明细）。
- ``allure``      —— `POST /reports/allure` 写标准 allure-results；装了 Java+CLI 再生成官方 HTML。
- ``html``        —— **执行期**由 pytest-xhtml 直接产出（见 services/html_report）。本模块只做
  引用与收编：它没法事后生成，所以遇到没报告的记录如实回错。
- ``native_html`` —— **平台原生报告**（见 services/native_report），只吃 `record.logs`，
  任何时候都能重画一份（XTestRunner 风格：环形图+通过率+状态筛选+逐用例卡片）。这支正是
  为了补上「pytest-xhtml 事后补不出来」那个死路——报告管理页点一下就有。
"""
import json
import os
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.config import settings
from app.core.audit import mark_audit
from app.core.exceptions import BadRequestError, NotFoundError
from app.core.csv_export import (
    EXPORT_FORMATS,
    csv_response,
    ensure_exportable,
    json_response,
    stamped_filename,
)
from app.core.exec_vocab import REPORT_TYPES
from app.core.pagination import PageParams, page_params, page_payload, paginate
from app.core.query import blank_to_none, check_vocabulary
from app.database import get_db
from app.models.execution import ExecutionRecord, TestReport
from app.models.system import User
from app.schemas.common import PageOut
from app.schemas.execution import ReportOut
from app.services.allure import build_allure_report, purge_generated_report
from app.services.native_report import build_native_report, purge_native_report
from app.services.report_detail import inline_legacy_screenshot_urls
from app.services.report_package import (
    artifact_kind,
    build_report_zip,
    download_filename,
    resolve_report_target,
)

router = APIRouter(prefix="/reports", tags=["报告管理"])


class GenerateIn(BaseModel):
    record_id: int
    # json / allure / html（收编执行期的 pytest-xhtml 产物）/ native_html（平台原生，可事后生成）
    report_type: str = "json"


def _parse_summary(raw: str | None) -> dict:
    """报告行里存的摘要 JSON → dict；坏数据不抛。

    三个读口（列表 / 详情 / 下载）共用这一份：摘要是一列 TEXT，它坏了不该连带
    报告列表打不开、报告文件下不了。
    """
    try:
        return json.loads(raw) if raw else {}
    except Exception:  # noqa: BLE001
        return {}


def _build_summary(record: ExecutionRecord) -> dict:
    """从执行记录构建报告摘要。"""
    try:
        results = json.loads(record.logs) if record.logs else []
    except Exception:  # noqa: BLE001
        results = []

    durations = [r.get("duration_ms", 0) for r in results if isinstance(r, dict)]
    failed_cases = [
        {
            "case_id": r.get("case_id"),
            "name": r.get("name"),
            "status": r.get("status"),
            "error": r.get("error"),
        }
        for r in results
        if isinstance(r, dict) and r.get("status") != "passed"
    ]

    pass_rate = round(record.passed / record.total * 100, 2) if record.total else 0.0
    return {
        "record_id": record.id,
        "name": record.name,
        "status": record.status,
        "total": record.total,
        "passed": record.passed,
        "failed": record.failed,
        "pass_rate": pass_rate,
        "duration_ms": record.duration_ms,
        "avg_case_ms": round(sum(durations) / len(durations), 2) if durations else 0,
        "max_case_ms": max(durations) if durations else 0,
        "failed_cases": failed_cases,
        "triggered_by": record.triggered_by,
        # HTML 报告（§3.14）：执行期产出，报告管理只做引用/下载，不能事后生成
        "report_html": record.report_html,
        "report_html_kind": record.report_html_kind,
    }


def report_filters(
    report_type: Annotated[str | None, Query(
        description="json / allure / xhtml / builtin / native_html（落库的那一套）"
    )] = None,
    record_id: Annotated[int | None, Query(description="只看某条执行记录的报告")] = None,
    start: Annotated[datetime | None, Query(
        description="起始时间（含）。不带时区偏移时按 UTC 解释"
    )] = None,
    end: Annotated[datetime | None, Query(description="结束时间（含）。同上")] = None,
) -> dict:
    """报告的过滤参数 —— **列表与导出共用这一份**（§1.12h）。

    各写一遍的症状：**导出出来的行与列表筛出来的行不一致，而两边都不报错**。

    空串归一排在取值域校验**之前**：否则 `?report_type=` 会被当成非法值拒掉。
    """
    report_type = blank_to_none(report_type)
    check_vocabulary("report_type", report_type, REPORT_TYPES)
    return {
        "report_type": report_type,
        "record_id": record_id,
        "start": start,
        "end": end,
    }


def _build_reports_stmt(f: dict):
    """把过滤条件翻成 `select(TestReport)` 语句（**不含**排序与分页）。"""
    stmt = select(TestReport)
    if f["report_type"] is not None:
        stmt = stmt.where(TestReport.report_type == f["report_type"])
    if f["record_id"] is not None:
        stmt = stmt.where(TestReport.record_id == f["record_id"])
    if f["start"] is not None:
        stmt = stmt.where(TestReport.created_at >= f["start"])
    if f["end"] is not None:
        stmt = stmt.where(TestReport.created_at <= f["end"])
    return stmt


#: CSV 表头。与 ReportOut 的字段一一对应，顺序也照它。
REPORTS_CSV_HEADER = [
    "id", "执行记录id", "记录还在", "报告类型", "名称", "状态",
    "总数", "通过", "失败", "通过率", "耗时ms", "磁盘产物", "创建时间",
]

#: JSON 导出的键（与 _report_csv_row 的列同序等长；中文表头不能当机读键）
REPORTS_JSON_KEYS = [
    "id", "record_id", "record_exists", "report_type", "name", "status",
    "total", "passed", "failed", "pass_rate", "duration_ms", "report_path",
    "created_at",
]


def _report_csv_row(r: TestReport, summary: dict, alive: bool) -> list:
    """一行报告。`summary` 是快照 JSON（可能缺键 → 空单元格）。"""
    return [
        r.id, r.record_id, alive, r.report_type, summary.get("name"),
        summary.get("status"), summary.get("total"), summary.get("passed"),
        summary.get("failed"), summary.get("pass_rate"), summary.get("duration_ms"),
        r.report_path, r.created_at,
    ]


@router.get("", response_model=PageOut[ReportOut])
async def list_reports(
    params: PageParams = Depends(page_params),
    f: dict = Depends(report_filters),
    _: User = Depends(require_permission("exec:view")),
    db: AsyncSession = Depends(get_db),
):
    """报告列表（分页 + 过滤，§1.12d / §1.12g）。

    `test_reports` 只增不减（每跑一次执行就可能多一条），原先这里是
    ``limit: int = 50`` —— 无上限、无 `total`，前端拿 50 条就以为全部，
    第 51 条之后的报告**在界面上永远不存在**。现在统一到 `core/pagination`。

    过滤的取值域走 `check_vocabulary`（域外 400 并列出合法值）：`?report_type=allur`
    拼错会拼出 `WHERE report_type = 'allur'` **静默返回空列表**，用户以为"没生成过"。
    **注意这里校验的是"落库的那一套"（5 个）而不是请求参数那一套（4 个）** ——
    请求可以传 `html`，但它落库前会被翻译成 `xhtml` / `builtin`，
    所以库里永远没有 `html`（详见 `core/exec_vocab.py::REPORT_TYPES` 的注释）。
    """
    stmt = _build_reports_stmt(f).order_by(TestReport.id.desc())
    reports, total = await paginate(db, stmt, params)

    # 记录还在不在要如实告诉前端：历史上删记录没清报告行（SQLite 外键约束关闭，CASCADE 从未触发），
    # 存量孤儿报告的 report_path 指向已删目录、点开就是 404。只查本页出现的 record_id，避免两张表分页边界不同导致误判
    record_ids = {r.record_id for r in reports}
    alive: set[int] = set()
    if record_ids:
        alive = set(
            (
                await db.execute(
                    select(ExecutionRecord.id).where(ExecutionRecord.id.in_(record_ids))
                )
            )
            .scalars()
            .all()
        )

    out = []
    for r in reports:
        summary = _parse_summary(r.summary)
        out.append(
            ReportOut(
                id=r.id,
                record_id=r.record_id,
                record_exists=r.record_id in alive,
                report_type=r.report_type,
                report_path=r.report_path,
                name=summary.get("name"),
                status=summary.get("status"),
                total=summary.get("total", 0),
                passed=summary.get("passed", 0),
                failed=summary.get("failed", 0),
                pass_rate=summary.get("pass_rate", 0),
                duration_ms=summary.get("duration_ms", 0),
                created_at=r.created_at.isoformat() if r.created_at else None,
            )
        )
    return page_payload(out, total, params)


@router.post("/generate")
async def generate_report(
    payload: GenerateIn,
    _: User = Depends(require_permission("exec:run")),
    db: AsyncSession = Depends(get_db),
):
    """为指定执行记录生成报告。

    - ``report_type="html"`` **不生成**任何东西，只把执行期已产出的 HTML 报告（pytest-xhtml
      或并发/降级的自绘兜底页）收编成一条报告记录：pytest-xhtml 是执行期插件，事后拿 logs
      补不出来。记录本身没有 HTML 报告时如实回错，不画一张假的。
    - ``report_type="native_html"`` 则**现画一份平台原生报告**：只吃 `record.logs`，任何
      时候都能重画，这正是它相对 pytest-xhtml 的意义（补上「事后补不出来」那个死路）。
    """
    record = await db.get(ExecutionRecord, payload.record_id)
    if not record:
        raise NotFoundError("执行记录不存在")

    summary = _build_summary(record)
    report_type = payload.report_type
    report_path = None
    if report_type == "html":
        if not record.report_html:
            raise BadRequestError(
                "该执行记录没有 HTML 报告。pytest-xhtml 只能在执行时产出，无法事后生成——"
                "以 workers=1 重跑一次即可拿到；或改用「生成 HTML 报告」按平台原生报告导出。"
            )
        # 报告类型跟着记录的来源走：xhtml 是真 pytest-xhtml 产物，builtin 是平台自绘兜底页
        report_type = record.report_html_kind or "builtin"
        report_path = record.report_html
    elif report_type == "native_html":
        try:
            results = json.loads(record.logs) if record.logs else []
        except Exception:  # noqa: BLE001
            results = []
        # 时间在后端按本地时区转成字符串再进报告：报告是服务端渲染的静态 HTML，不能靠 JS new Date()（naive 串会差 8 小时）
        meta = {"duration_ms": record.duration_ms, "triggered_by": record.triggered_by}
        if record.created_at:
            try:
                meta["started"] = record.created_at.astimezone().strftime("%Y-%m-%d %H:%M:%S")
            except (ValueError, OSError):
                pass
        # 会话级夹具不落库、事后重画不出来（已知保真缺口）；用例级夹具仍从 logs 渲染
        report_path = build_native_report(
            record.id, record.name, results, meta=meta
        )

    report = TestReport(
        record_id=record.id,
        report_type=report_type,
        report_path=report_path,
        summary=json.dumps(summary, ensure_ascii=False),
    )
    db.add(report)
    await db.flush()
    await db.refresh(report)

    return {
        "code": 200,
        "message": "报告已生成",
        "data": {"id": report.id, "summary": summary},
    }


@router.get("/export")
async def export_reports(
    request: Request,
    f: dict = Depends(report_filters),
    format: Annotated[str, Query(description="导出格式：csv（默认）/ json")] = "csv",
    _: User = Depends(require_permission("exec:view")),
    db: AsyncSession = Depends(get_db),
):
    """把**当前筛选下的全部**报告导出成 CSV 或 JSON（`?format=`，§1.12h）。

    > **必须声明在 `/{report_id}` 之前**：FastAPI 按声明顺序匹配，反过来的话
    > `/reports/export` 会被动态段吃掉（`export` 转不成 int → 422），
    > 而报错是"参数不合法"，看不出是**顺序**问题。

    与列表端点同构：**不分页**、**有上限且超限响亮报错**（绝不静默截断）、
    **权限点与列表相同**（`exec:view`）。

    名称/状态/通过率等来自 `summary` 这个 JSON 列（**是快照，可能缺键**）——
    缺键的列在 CSV 里是**空单元格**，不是 `0`：与 §1.12f 同一条纪律。
    """
    fmt = blank_to_none(format) or "csv"
    check_vocabulary("format", fmt, EXPORT_FORMATS)
    stmt = _build_reports_stmt(f)
    total = await db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    # 敏感的读：显式标注强制留痕（GET 默认不记）。标在 ensure_exportable 之前，
    # 超限被 400 拒掉的尝试同样留痕（与 audit.export 同一条纪律）。
    mark_audit(
        request,
        action="report.export",
        target_type="test_report",
        summary=f"导出测试报告 {total} 条",
        detail={"rows": total, "filters": f, "format": fmt},
    )
    ensure_exportable(total, what="报告")

    rows = (
        await db.execute(stmt.order_by(TestReport.id.desc()))
    ).scalars().all()
    # 记录还在不在：与列表端点同一判据（只查本次出现的 record_id）
    record_ids = {r.record_id for r in rows}
    alive: set[int] = set()
    if record_ids:
        alive = set(
            (await db.execute(
                select(ExecutionRecord.id).where(ExecutionRecord.id.in_(record_ids))
            )).scalars().all()
        )
    body = (
        _report_csv_row(r, _parse_summary(r.summary), r.record_id in alive)
        for r in rows
    )
    if fmt == "json":
        return json_response(
            stamped_filename("reports", ext="json"), REPORTS_JSON_KEYS, body
        )
    return csv_response(
        stamped_filename("reports"), REPORTS_CSV_HEADER, body
    )


@router.get("/{report_id}")
async def get_report(
    report_id: int,
    _: User = Depends(require_permission("exec:view")),
    db: AsyncSession = Depends(get_db),
):
    """报告详情。"""
    r = await db.get(TestReport, report_id)
    if not r:
        raise NotFoundError("报告不存在")
    summary = _parse_summary(r.summary)
    return {
        "code": 200,
        "message": "success",
        "data": {
            "id": r.id,
            "record_id": r.record_id,
            "report_type": r.report_type,
            "report_path": r.report_path,
            "summary": summary,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        },
    }


def _missing_file_hint(report_type: str | None) -> str:
    """产物在库里登记着、磁盘上却没了——下一步动作按类型分，不能只说「文件丢失」。"""
    if report_type == "native_html":
        return (
            "报告文件已不在服务器磁盘上（可能被清理，或随执行记录删除）。"
            "平台原生报告只吃执行日志，重新「生成 HTML 报告」即可拿到一份新的。"
        )
    if report_type in ("xhtml", "builtin"):
        return (
            "报告文件已不在服务器磁盘上（可能被清理，或随执行记录删除）。"
            "这份是**执行期**产出的，事后补不出来——以 workers=1 重跑一次，"
            "或改用「生成 HTML 报告」按平台原生报告导出。"
        )
    return "报告文件已不在服务器磁盘上（可能被清理，或随执行记录删除）；请重新生成一次报告。"


def _artifact_path(report: TestReport, *, allow_dir: bool = False) -> str:
    """取报告产物在磁盘上的绝对路径，取不到就按「取不到的原因」如实报错。

    三种拿不到分开报：**没登记路径**（要重新生成）、**登记了但形态不认识**（数据异常，
    别让人以为是文件没了）、**文件真没了**（按类型给下一步）。合成一句「下载失败」的话，
    人无法判断该重跑、该重画，还是该找管理员看库。
    """
    if not report.report_path:
        raise NotFoundError(
            "该报告没有登记磁盘产物（report_path 为空）：它只是一条摘要记录。"
            "需要可下载的文件请重新生成一次报告。"
        )
    # 越界路径由 resolve_report_target 里的 safe_join 直接抛 400，不在这里兜
    target = resolve_report_target(report.report_path)
    if not target:
        raise BadRequestError(
            f"报告登记的产物路径不在报告根目录内（{report.report_path}），拒绝下载。"
            "这条记录的 report_path 不是平台写的形态，请核对数据库。"
        )
    if allow_dir:
        # 目录型（allure）落库的可能是目录（results_dir）也可能是 index.html（html_url），只判 isdir 会把后者误报成「报告没了」
        if not os.path.exists(target):
            raise NotFoundError(_missing_file_hint(report.report_type))
    elif not os.path.isfile(target):
        raise NotFoundError(_missing_file_hint(report.report_type))
    return target


@router.get("/{report_id}/download")
async def download_report(
    report_id: int,
    _: User = Depends(require_permission("exec:view")),
    db: AsyncSession = Depends(get_db),
):
    """下载报告本体（§3.14 报告生命周期：能打开，也要能拿走）。

    - ``json``：库里的摘要现导出成 `.json`（这一类本来就没有磁盘产物）；
    - ``xhtml`` / ``builtin`` / ``native_html``：原样回那个单文件 HTML；
    - ``allure``：**拒绝**并点名去 `/package`。官方报告的 `index.html` 只是壳，数据在
      同目录 `data/`、`widgets/` 里，单独下一个 index.html 是一张永远转圈的空白页——
      给一个打不开的文件比明说「要打包」更坏。
    """
    r = await db.get(TestReport, report_id)
    if not r:
        raise NotFoundError("报告不存在")

    kind = artifact_kind(r.report_type)
    if kind == "summary":
        body = json.dumps(_parse_summary(r.summary), ensure_ascii=False, indent=2)
        name = download_filename(r.id, r.record_id, r.report_type, "json")
        return Response(
            content=body.encode("utf-8"),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )
    if kind == "dir":
        raise BadRequestError(
            "Allure 报告是一整个目录（index.html + data/ + widgets/），单个文件下载下来"
            "打开是空白页。请用「打包下载」取 zip，解压后打开 index.html。"
        )
    if kind != "single":
        raise BadRequestError(
            f"报告类型「{r.report_type}」没有可下载的文件产物；可下载的类型为 "
            "json（摘要）/ xhtml / builtin / native_html（单文件 HTML）/ allure（打包）。"
        )

    target = _artifact_path(r)
    if os.path.splitext(target)[1].lower() in {".html", ".htm"}:
        with open(target, encoding="utf-8", errors="replace") as report_file:
            body = report_file.read()
        inlined = inline_legacy_screenshot_urls(
            body, settings.UPLOAD_DIR, settings.UPLOAD_PUBLIC_PREFIX
        )
        if inlined != body:
            name = download_filename(r.id, r.record_id, r.report_type, "html")
            return Response(
                content=inlined,
                media_type="text/html",
                headers={"Content-Disposition": f'attachment; filename="{name}"'},
            )
    return FileResponse(
        target,
        filename=download_filename(r.id, r.record_id, r.report_type, "html"),
        media_type="text/html",
    )


@router.get("/{report_id}/package")
async def package_report(
    report_id: int,
    _: User = Depends(require_permission("exec:view")),
    db: AsyncSession = Depends(get_db),
):
    """打包下载：zip = 报告产物 + 摘要 + 说明，**截图一并本地化**。

    对 `builtin` / `native_html` 两支尤其必要：它们的截图是 `/uploads/...` 相对 URL，
    单把 HTML 发给别人，图全是破的（见 services/report_package 模块注释）。

    产物在库里登记着而磁盘上没了时**不给一个只装着摘要的 zip**：那是拿「下载成功」
    盖住「报告没了」。此处照 `/download` 的同一套话术 404，人才知道下一步该重跑还是重画。
    """
    r = await db.get(TestReport, report_id)
    if not r:
        raise NotFoundError("报告不存在")

    kind = artifact_kind(r.report_type)
    if kind in ("single", "dir"):
        _artifact_path(r, allow_dir=kind == "dir")
    elif kind != "summary":
        raise BadRequestError(
            f"报告类型「{r.report_type}」没有可打包的产物；可打包的类型为 "
            "json（仅摘要）/ xhtml / builtin / native_html / allure。"
        )

    data, info = build_report_zip(
        report_id=r.id,
        record_id=r.record_id,
        report_type=r.report_type,
        report_path=r.report_path,
        summary=_parse_summary(r.summary),
    )
    name = download_filename(r.id, r.record_id, r.report_type, "zip")
    return Response(
        content=data,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            # 直接打接口的人看不到包里的 README，三态计数就放在响应头上（同源代理，前端也读得到）
            "X-Prism-Package-Entry": str(info.get("entry") or ""),
            "X-Prism-Shots-Copied": str(info.get("copied", 0)),
            "X-Prism-Shots-Missing": str(info.get("missing", 0) + info.get("skipped", 0)),
        },
    )


@router.delete("/{report_id}")
async def delete_report(
    report_id: int,
    _: User = Depends(require_permission("exec:run")),
    db: AsyncSession = Depends(get_db),
):
    """删除报告，并清掉**为这条报告生成**的磁盘产物（否则 allure/html 目录成孤儿）。

    只清报告自己的产物、绝不误删执行期拥有的东西——报告目录按 record 号共享：
    - ``allure``      → 只删 results/（重建源）+ html/（报告），**保留** pytest-results/
      （执行期 ``--alluredir`` 产物，归执行记录）。
    - ``native_html`` → 只删 native.html，**保留**同目录 report.html（执行期 pytest-xhtml/
      兜底产物，归执行记录）。
    - ``xhtml`` / ``builtin`` → report.html 归执行记录（删记录时才清），不动。
    - ``json``        → 无磁盘产物。

    且产物按 record 共享、可能被多条同类型报告行引用，故先查同 record 同类型的兄弟行——
    还有兄弟就不清盘，免得把别人还在用的产物带走（记录级整目录清理走 execution.delete_record）。
    """
    r = await db.get(TestReport, report_id)
    if not r:
        raise NotFoundError("报告不存在")

    record_id, report_type = r.record_id, r.report_type
    sib = await db.execute(
        select(TestReport.id)
        .where(
            TestReport.record_id == record_id,
            TestReport.report_type == report_type,
            TestReport.id != r.id,
        )
        .limit(1)
    )
    last_of_type = sib.first() is None

    await db.delete(r)

    # 查兄弟 → 删行 → 清盘：早退（404）与「还有兄弟」都不碰磁盘
    if last_of_type:
        if report_type == "allure":
            purge_generated_report(record_id)
        elif report_type == "native_html":
            purge_native_report(record_id)

    return {"code": 200, "message": "已删除", "data": {"id": report_id}}


@router.post("/allure")
async def generate_allure(
    payload: GenerateIn,
    _: User = Depends(require_permission("exec:run")),
    db: AsyncSession = Depends(get_db),
):
    """为执行记录生成 Allure 报告。

    以 `record.logs`（平台自己的执行记录：真用例名/步骤/请求响应/断言/提取）为**规范源**
    重建 allure-results；仅在 logs 缺失（崩在落库前等罕见情形）时才退回执行期 pytest-results
    兜底——那份是本夹具的无语义机械转储（见 services/allure.py）。装了 allure CLI + JRE
    则产出**官方** HTML，否则降级为自报家门的结果预览页（绝不冒充官方 Allure）。
    """
    record = await db.get(ExecutionRecord, payload.record_id)
    if not record:
        raise NotFoundError("执行记录不存在")

    try:
        results = json.loads(record.logs) if record.logs else []
    except Exception:  # noqa: BLE001
        results = []

    # 重建路径时间基准取执行记录创建时刻（有真结果则被忽略）。best-effort：拿不到就从当前时刻顺序排，相对时间轴仍真
    started_ms = None
    try:
        if record.created_at:
            started_ms = int(record.created_at.timestamp() * 1000)
    except Exception:  # noqa: BLE001
        started_ms = None

    summary = _build_summary(record)
    allure_info = build_allure_report(
        record_id=record.id, name=record.name, results=results, started_ms=started_ms
    )

    report = TestReport(
        record_id=record.id,
        report_type="allure",
        report_path=allure_info.get("html_url") or allure_info.get("results_dir"),
        summary=json.dumps(summary, ensure_ascii=False),
    )
    db.add(report)
    await db.flush()
    await db.refresh(report)

    # 文案分三档，据实说清数据源（日志重建 vs 执行期兜底）与「官方 vs 预览」，不含糊不冒充
    src_note = "日志缺失·退执行期结果兜底" if allure_info.get("source") == "pytest-results" else "按执行日志重建"
    if allure_info.get("html_official"):
        message = f"Allure 官方报告已生成（{src_note}）"
    elif allure_info.get("html_generated"):
        message = f"已生成 Allure 结果预览（非官方报告，{src_note}）：{allure_info.get('html_reason', '')}"
    else:
        message = "Allure 结果已写出，但未能生成 HTML"

    return {
        "code": 200,
        "message": message,
        "data": {
            "id": report.id,
            "summary": summary,
            "allure": allure_info,
        },
    }
