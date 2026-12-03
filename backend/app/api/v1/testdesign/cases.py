"""用例（TestCase）CRUD 与步骤重解析、前置脚本模板（TestScript）与脚本调试。"""
import asyncio
import json
import time
from datetime import datetime
from typing import Any
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.v1.auth import require_permission
from app.core.exceptions import NotFoundError
from app.core.exceptions import BadRequestError
from app.database import get_db
from app.models.system import User
from app.models.ai_testing import AITestCaseCredential
from app.models.testdesign import CaseFolder, TestCase, TestScript
from app.runner.precondition import is_js, run_pre_js, run_pre_python, unknown_language_note
from app.schemas.testdesign import CaseCreate, CaseOut, CaseUpdate
from app.services.variables import load_project_variables
from app.services.ui_case_safety import has_screenshot
from app.services.case_folders import assign_folder, descendants, validate_folder
from .recording import _materialize_recorded_steps
from ._shared import _validate_case_links
router = APIRouter()


async def _reject_bound_screenshot(db: AsyncSession, case: TestCase, ui_steps: str | None) -> None:
    if not has_screenshot(ui_steps):
        return
    bound = await db.scalar(select(AITestCaseCredential.case_id).where(
        AITestCaseCredential.case_id == case.id
    ))
    if bound is not None:
        raise BadRequestError("绑定了登录凭据的用例不能包含截图步骤")


# ==================== 用例 TestCase ====================
@router.get("/cases", response_model=list[CaseOut])
async def list_cases(
    project_id: int | None = None,
    keyword: str | None = None,
    folder_id: int | None = None,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    """用例列表。"""
    stmt = select(TestCase)
    if project_id is not None:
        stmt = stmt.where(TestCase.project_id == project_id)
    if keyword:
        stmt = stmt.where(TestCase.name.contains(keyword))
    if folder_id is not None:
        if project_id is None:
            raise BadRequestError("按目录筛选时必须指定项目")
        if folder_id == 0:
            stmt = stmt.where(TestCase.folder_id.is_(None))
        else:
            await validate_folder(db, folder_id, project_id)
            folders = (await db.execute(select(CaseFolder).where(CaseFolder.project_id == project_id))).scalars().all()
            stmt = stmt.where(TestCase.folder_id.in_(descendants(folders, folder_id)))
    stmt = stmt.order_by(TestCase.id.desc())
    result = await db.execute(stmt)
    return result.scalars().all()


@router.get("/cases/{case_id}", response_model=CaseOut)
async def get_case(
    case_id: int,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    """用例详情（供详情页加载）。"""
    case = await db.get(TestCase, case_id)
    if not case:
        raise NotFoundError("用例不存在")
    return case


@router.post("/cases", response_model=CaseOut)
async def create_case(
    data: CaseCreate,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    """新建用例。"""
    await _validate_case_links(
        db,
        project_id=data.project_id,
        api_id=data.api_id,
        api_steps=data.api_steps,
        pre_ref_case_id=data.pre_ref_case_id,
        db_conn_id=data.db_conn_id,
        post_db_conn_id=data.post_db_conn_id,
        param_dataset_id=data.param_dataset_id,
    )
    payload = data.model_dump()
    payload["folder_id"] = await assign_folder(db, data.project_id, data.name, data.folder_id)
    case = TestCase(**payload)
    db.add(case)
    await db.flush()
    await db.refresh(case)
    return case


@router.put("/cases/{case_id}", response_model=CaseOut)
async def update_case(
    case_id: int,
    data: CaseUpdate,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    """更新用例。"""
    case = await db.get(TestCase, case_id)
    if not case:
        raise NotFoundError("用例不存在")
    payload = data.model_dump(exclude_unset=True)
    if "folder_id" in payload:
        payload["folder_id"] = await assign_folder(db, case.project_id, case.name, payload["folder_id"] or 0)
    if "ui_steps" in payload:
        await _reject_bound_screenshot(db, case, payload["ui_steps"])
    await _validate_case_links(
        db,
        project_id=case.project_id,
        api_id=payload.get("api_id", case.api_id),
        api_steps=payload.get("api_steps", case.api_steps),
        pre_ref_case_id=payload.get("pre_ref_case_id", case.pre_ref_case_id),
        db_conn_id=payload.get("db_conn_id", case.db_conn_id),
        post_db_conn_id=payload.get("post_db_conn_id", case.post_db_conn_id),
        param_dataset_id=payload.get("param_dataset_id", case.param_dataset_id),
        current_case_id=case.id,
    )
    for k, v in payload.items():
        setattr(case, k, v)
    await db.flush()
    await db.refresh(case)
    return case


@router.delete("/cases/{case_id}")
async def delete_case(
    case_id: int,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    """删除用例。"""
    case = await db.get(TestCase, case_id)
    if not case:
        raise NotFoundError("用例不存在")
    await db.delete(case)
    return {"code": 200, "message": "已删除", "data": {"id": case_id}}


@router.post("/cases/{case_id}/reparse-steps")
async def reparse_recorded_steps(
    case_id: int,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    """按用例已存的录制脚本重新生成 UI 步骤（覆盖现有步骤）。

    两种情况下缺了这个入口就只能重录一遍：
    1. 解析器（`codegen_parser`）上线前录的用例 —— `script_source` 有内容，但 `ui_steps`
       当年是写死的 `"[]"`，「UI 步骤」页签一条都看不到。
    2. 用户在「录制脚本」页签手改了脚本 —— 步骤不会自己跟着变。

    解析不出任何步骤时**不清空**原有步骤：用户手写的步骤比一个空数组值钱得多，
    宁可回 400 让他看见 warnings。
    """
    case = await db.get(TestCase, case_id)
    if not case:
        raise NotFoundError("用例不存在")
    script = (case.script_source or "").strip()
    if not script:
        return {"code": 400, "message": "该用例没有录制脚本，无法生成步骤", "data": None}
    ui_steps, warnings = await _materialize_recorded_steps(
        db, case.project_id, f"{case.name}（录制）", script
    )
    step_count = len(json.loads(ui_steps))
    if step_count == 0:
        return {
            "code": 400,
            "message": "脚本里没有解析出可执行步骤，已保留原有步骤",
            "data": {"step_count": 0, "warnings": warnings, "ui_steps": case.ui_steps or "[]"},
        }
    await _reject_bound_screenshot(db, case, ui_steps)
    case.ui_steps = ui_steps
    await db.flush()
    return {
        "code": 200,
        "message": f"已按脚本生成 {step_count} 个步骤",
        "data": {"step_count": step_count, "warnings": warnings, "ui_steps": ui_steps},
    }


# ==================== 前置脚本模板 TestScript ====================
# 用例可"引用"脚本模板：引用时把 content 复制进 TestCase.pre_script，之后编辑用例不影响原始模板
class ScriptCreate(BaseModel):
    project_id: int
    name: str
    language: str = "python"  # python / js
    content: str = ""
    dependencies: str | None = None  # JSON 数组字符串


class ScriptUpdate(BaseModel):
    name: str | None = None
    language: str | None = None
    content: str | None = None
    dependencies: str | None = None


class ScriptOut(BaseModel):
    id: int
    project_id: int
    name: str
    language: str
    content: str
    dependencies: str | None
    # manual = 人写的前置脚本；recording = UI 录制落下的 codegen 存档
    source: str = "manual"
    created_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)


@router.get("/scripts", response_model=list[ScriptOut])
async def list_scripts(
    project_id: int | None = None,
    source: str | None = "manual",
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    """前置脚本模板列表。

    ``source`` 默认 ``manual``：这个端点的唯一消费方是前置条件的可引用脚本库，
    而 UI 录制产物同居这张表、却不是用来被前置引用的（一整段 playwright
    codegen）。默认就挡掉比让每个调用方各自记得传参可靠。
    传 ``source=recording`` 取录制存档，``source=all`` 取全部。
    """
    stmt = select(TestScript)
    if project_id is not None:
        stmt = stmt.where(TestScript.project_id == project_id)
    if source and source != "all":
        stmt = stmt.where(TestScript.source == source)
    stmt = stmt.order_by(TestScript.id.desc())
    result = await db.execute(stmt)
    return result.scalars().all()


@router.post("/scripts", response_model=ScriptOut)
async def create_script(
    data: ScriptCreate,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    s = TestScript(**data.model_dump())
    db.add(s)
    await db.flush()
    await db.refresh(s)
    return s


@router.put("/scripts/{script_id}", response_model=ScriptOut)
async def update_script(
    script_id: int,
    data: ScriptUpdate,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    s = await db.get(TestScript, script_id)
    if not s:
        raise NotFoundError("脚本不存在")
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(s, k, v)
    await db.flush()
    await db.refresh(s)
    return s


@router.delete("/scripts/{script_id}")
async def delete_script(
    script_id: int,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    s = await db.get(TestScript, script_id)
    if not s:
        raise NotFoundError("脚本不存在")
    await db.delete(s)
    return {"code": 200, "message": "已删除", "data": {"id": script_id}}


# ==================== 脚本模板调试 ====================
class ScriptDebugReq(BaseModel):
    """脚本调试请求。

    ``content`` 是**编辑器里的当前内容**，不是库里已存的那份：不然"先保存再调试"
    就成了必经一步，改一版存一版，脚本库里全是调试残留。
    """
    language: str = "python"
    content: str = ""
    project_id: int | None = None


@router.post("/scripts/debug")
async def debug_script(
    payload: ScriptDebugReq,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    """跑一遍前置脚本看结果：不落库、不写变量表、不产生执行记录。

    沙箱用的是**执行期同一个函数**（``runner/precondition.run_pre_python`` /
    ``run_pre_js``，与 ``api_runner._exec_pre_script`` 完全一致）——另起一套解释器的话，
    "调试通了"就证明不了"执行也能通"，本仓在替换口径、拒发闸门上都栽过这条。
    受限内置白名单、隔离方式、30 秒超时因此都是执行期的原样（Python 走受限子进程，
    JS 走 QuickJS 上下文——后者在本进程内，但那个上下文里没有 IO、没有 require）。

    变量表取自 ``services/variables.load_project_variables``（同样是执行侧那份），
    所以脚本里 ``variables['token']`` 在调试里能不能取到，与正式跑一致。

    返回 ``{ok, skipped, error, output, elapsed_ms, available, set_vars}``：

    - ``output``：脚本 ``print`` 的内容（沙箱已把它与 JSON 通道隔开）。
    - ``available``：喂进沙箱的变量**名**列表。**只回名字不回值**——项目变量里有令牌、
      密码这类东西，调试端点顺手回显一份就成了读密钥的 oracle（本仓 §5.15 栽过）。
      脚本自己 print 出来的算作者自己的输出，不在此列。
    - ``set_vars``：脚本赋过的变量，``kind`` 为 new（新增）/ changed（改了原值）/
      same（赋了个与原值相同的值）。same 单独标出来是因为纯做差看不出它，
      而"我明明 set_var 了却什么都没显示"只会让人怀疑沙箱。
    """
    script = payload.content or ""
    lang = (payload.language or "python").lower()
    base: dict[str, Any] = {}
    if payload.project_id is not None:
        base, _sets, _notes = await load_project_variables(db, payload.project_id)
    available = sorted(base.keys())

    if not script.strip():
        return {
            "ok": False,
            "skipped": False,
            "error": "脚本内容为空，没有可调试的内容",
            "output": "",
            "elapsed_ms": 0,
            "available": available,
            "set_vars": [],
        }

    started = time.time()
    # 沙箱是阻塞的（subprocess.run + 30s 超时），挪到线程里跑以免卡住事件循环。传副本：下面拿 base 做差，沙箱失败分支会原样回传收到的 dict
    if lang == "python":
        res = await asyncio.to_thread(run_pre_python, script, dict(base))
    elif is_js(lang):
        res = await asyncio.to_thread(run_pre_js, script, dict(base))
    else:
        # 未知语言显式留痕，与执行期三条路共用同一份话术（precondition.unknown_language_note），避免各写一句、改语言表只改一处
        return {
            "ok": False,
            "skipped": True,
            "error": unknown_language_note(lang),
            "output": "",
            "elapsed_ms": 0,
            "available": available,
            "set_vars": [],
        }
    elapsed_ms = int((time.time() - started) * 1000)

    after = res.get("variables")
    after = after if isinstance(after, dict) else {}
    set_keys = res.get("set_keys")
    set_keys = [str(k) for k in set_keys] if isinstance(set_keys, list) else []

    set_vars: list[dict] = []
    for name, value in after.items():
        if name not in base:
            set_vars.append({"name": str(name), "value": value, "kind": "new"})
        elif base[name] != value:
            set_vars.append({"name": str(name), "value": value, "kind": "changed"})
    seen = {row["name"] for row in set_vars}
    for name in set_keys:
        if name not in seen:
            set_vars.append({"name": name, "value": after.get(name), "kind": "same"})

    return {
        "ok": bool(res.get("ok")),
        "skipped": bool(res.get("skipped")),
        "error": res.get("error"),
        "output": res.get("output") or "",
        "elapsed_ms": elapsed_ms,
        "available": available,
        "set_vars": set_vars,
    }

