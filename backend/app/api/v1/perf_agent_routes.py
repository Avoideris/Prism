"""施压 Agent 协议与主机管理路由。"""
import secrets
from typing import Any

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import get_current_user_dep, require_permission
from app.config import settings
from app.core.exceptions import BadRequestError, ConflictError, NotFoundError, UnauthorizedError
from app.database import get_db
from app.models.perf_agent_hosts import PerfAgentHost
from app.models.perf_agents import PerfAgent
from app.models.system import User
from app.services import perf_agents, perf_ssh_hosts

router = APIRouter()


# ==================== 施压机机群（PPA）====================
# 守护进程（services/perf_agent）跑在每台施压机上，**出站**长轮询后端领任务、逐秒回 tick、
# 收工交终帧。后端不主动连施压机：容器网络里没有稳定的入站方向，反过来还会把 NAT/防火墙
# 变成部署前提（这也是 services/perf_agents 模块头第 1 条的理由）。
#
# 认证与用户 JWT 分开：施压机是**机器身份**，既没有用户凭据，也不该借用某个用户的令牌去
# 跑压测。失败一律 401（不是 require_permission 的 403）——这是"令牌不对"，不是"权限不够"，
# 两者对排障的含义完全不同。
_AGENT_HOLD_MAX_SEC = 60.0
_agent_bearer = HTTPBearer(auto_error=False)
_check_perf_run = require_permission("perf:run")


class AgentRegisterIn(BaseModel):
    """登记一台施压机。`capabilities`/`host_info` 是自由 JSON，只做展示，不参与调度。"""

    name: str
    capabilities: dict[str, Any] | None = None
    host_info: dict[str, Any] | None = None


class AgentHeartbeatIn(BaseModel):
    """心跳上报。状态由后端按 `current_run_id` 推导；`status` 只在需要强改时给。"""

    status: str | None = None
    capabilities: dict[str, Any] | None = None
    host_info: dict[str, Any] | None = None


class AgentNextTaskIn(BaseModel):
    """领任务请求。`hold_sec` 不给就用服务端默认（长轮询挂多久）。"""

    hold_sec: float | None = None


class AgentTickIn(BaseModel):
    """逐秒 tick 批量上报。一帧 7 键，见 perf_agents.merge_tick_frames。"""

    run_id: int
    ticks: list[dict[str, Any]] = []


class AgentResultIn(BaseModel):
    """终帧上报。字段与既有引擎的 `summarize` 结果同形，跨机聚合由服务端做。"""

    run_id: int
    final: dict[str, Any]


async def require_register_auth(
    creds: HTTPAuthorizationCredentials | None = Depends(_agent_bearer),
    register_token: str | None = Header(None, alias="X-Register-Token"),
    db: AsyncSession = Depends(get_db),
) -> User | None:
    """登记鉴权：共享登记令牌 **或** 带 `perf:run` 的用户 JWT，任一即可。

    守护进程没有用户凭据，只能走共享令牌；运维手工补登一台机器走 JWT 更自然，也没必要
    为此把共享密钥发给每个人。两条路都留着。

    共享令牌留空时这条路径直接关闭（fail closed）——否则等于谁都能往机群里塞机器。
    """
    expected = settings.PERF_AGENT_REGISTER_TOKEN
    if expected and register_token and secrets.compare_digest(register_token, expected):
        return None
    if creds is None:
        raise UnauthorizedError("需要 Bearer JWT（perf:run）或有效的 X-Register-Token")
    # 复用既有 JWT 解析与权限判定：在这里另写一份角色遍历，必然与 auth.py 漂移
    return await _check_perf_run(await get_current_user_dep(creds, db))


async def require_agent(
    token: str | None = Header(None, alias="X-Agent-Token"),
    db: AsyncSession = Depends(get_db),
) -> PerfAgent:
    """施压机身份：`X-Agent-Token` 换成 perf_agents 里的一行。失败 401。"""
    if not token:
        raise UnauthorizedError("缺少 X-Agent-Token")
    agent = await perf_agents.find_agent_by_token(db, token)
    if agent is None:
        raise UnauthorizedError("无效的施压机令牌")
    return agent


@router.post("/agents/register")
async def register_perf_agent(
    payload: AgentRegisterIn,
    _: User | None = Depends(require_register_auth),
    db: AsyncSession = Depends(get_db),
):
    """登记一台施压机（按名字幂等），返回**仅此一次**下发的明文令牌。

    库中只有 sha256，之后任何端点都读不回明文；重新登记同一名字会换发新令牌，旧令牌立即
    失效——这正是"机器重装后旧凭据不该还能用"该有的默认行为。
    """
    name = (payload.name or "").strip()
    if not name:
        raise BadRequestError("name 不能为空")
    agent, token = await perf_agents.register_agent(
        db, name, capabilities=payload.capabilities, host_info=payload.host_info
    )
    await db.commit()
    return {
        "code": 200,
        "message": "success",
        "data": {
            "agent_id": agent.id,
            "name": agent.name,
            "token": token,
            "note": "令牌仅本次下发；请落到施压机的 /tmp/perf_agent_token（0600）",
        },
    }


@router.post("/agents/heartbeat")
async def perf_agent_heartbeat(
    payload: AgentHeartbeatIn,
    agent: PerfAgent = Depends(require_agent),
    db: AsyncSession = Depends(get_db),
):
    """心跳：刷新在线时间，回服务端时间与建议的长轮询时长。请求体可为 `{}`。

    独立端点、不夹在 tick 里：施压机被 CPU 压满时心跳仍得跳得动，否则会被误判掉线
    （与 services/perf_agents 模块头第 1 条同一条理由）。
    """
    data = await perf_agents.heartbeat(
        db,
        agent,
        status=payload.status,
        capabilities=payload.capabilities,
        host_info=payload.host_info,
    )
    await db.commit()
    return {"code": 200, "message": "success", "data": data}


@router.post("/agents/next-task")
async def perf_agent_next_task(
    payload: AgentNextTaskIn,
    agent: PerfAgent = Depends(require_agent),
):
    """长轮询领任务：有活立刻回，没活挂 `hold_sec` 秒后回 **204**。

    204 而不是空 200、也不是让连接挂到客户端超时：204 的语义就是"这次没内容"，agent 不必
    先解析再判空；而一直挂着会把"后端活着、只是没活"变成"后端像死了"。
    """
    hold = (
        float(payload.hold_sec)
        if payload.hold_sec and payload.hold_sec > 0
        else perf_agents.DEFAULT_HOLD_SEC
    )
    # 上限必须有：hold 由客户端给，给个 1e9 就等于长期占着一条悬挂请求（每台机器一条）
    task = await perf_agents.await_next_task(
        agent.id, hold_sec=min(hold, _AGENT_HOLD_MAX_SEC)
    )
    if task is None:
        return Response(status_code=204)
    return {"code": 200, "message": "success", "data": task}


@router.post("/agents/tick")
async def perf_agent_tick(
    payload: AgentTickIn,
    agent: PerfAgent = Depends(require_agent),
):
    """逐秒 tick 上报：服务端**跨机合并**后推进既有 SSE 曲线。

    `agent.id` 取自令牌而不是请求体——否则任何一台施压机都能替另一台报数，`agents[]`
    名单与掉线判定随之失真。

    tick 是尽力而为的遥测：协调态已结束（跑完/后端重启过）时静默丢弃并如实回 `accepted`，
    不报错——agent 比后端慢半拍是常态，不是故障。
    """
    accepted = 0
    for frame in payload.ticks:
        if perf_agents.ingest_tick(payload.run_id, agent.id, frame) is not None:
            accepted += 1
    return {
        "code": 200,
        "message": "success",
        "data": {"received": len(payload.ticks), "accepted": accepted},
    }


@router.post("/agents/result")
async def perf_agent_result(
    payload: AgentResultIn,
    agent: PerfAgent = Depends(require_agent),
):
    """交终帧（本机这次压测的完整指标）。协调态不存在则 404。

    终帧是权威数据，与 tick 的宽容不同：运行已经聚合完/后端重启过，这台机器的结果就没有
    归属了，静默收下只会让"少了一台机器的数据"变成看不见。
    """
    if not perf_agents.ingest_final(payload.run_id, agent.id, payload.final):
        raise NotFoundError(
            f"运行 {payload.run_id} 的机群协调态不存在（已结束或后端重启过）"
        )
    return {
        "code": 200,
        "message": "success",
        "data": {"run_id": payload.run_id, "agent_id": agent.id},
    }


@router.get("/agents")
async def list_perf_agents(
    status: str | None = None,
    _: User = Depends(require_permission("perf:run")),
    db: AsyncSession = Depends(get_db),
):
    """施压机列表（前端"压测机群"页的数据源）。`status` 可选 online/busy/offline。"""
    agents = await perf_agents.list_agents(db, status=status)
    return {
        "code": 200,
        "message": "success",
        "data": [perf_agents.agent_to_dict(a) for a in agents],
    }


# ==================== SSH 托管施压机 ====================
class AgentHostIn(BaseModel):
    name: str
    host: str
    port: int = 22
    username: str = "root"
    password: str


def _clean_host_input(data: AgentHostIn) -> dict[str, Any]:
    values = {
        "name": data.name.strip(),
        "host": data.host.strip(),
        "username": data.username.strip(),
        "password": data.password,
    }
    if not values["name"] or len(values["name"]) > 128:
        raise BadRequestError("机器名称为 1~128 个字符")
    if not values["host"] or len(values["host"]) > 255:
        raise BadRequestError("IP / 主机名为 1~255 个字符")
    if not values["username"] or len(values["username"]) > 128:
        raise BadRequestError("SSH 账号不能为空")
    if not values["password"]:
        raise BadRequestError("SSH 密码不能为空")
    if not 1 <= data.port <= 65535:
        raise BadRequestError("SSH 端口必须在 1~65535 之间")
    if any("\n" in str(v) or "\r" in str(v) for v in values.values()):
        raise BadRequestError("输入不能包含换行符")
    values["port"] = data.port
    return values


def _agent_public_url(request: Request) -> str:
    """远程 agent 要回连浏览器可达的 3066，不能拿容器内 backend:3088。"""
    forwarded_host = request.headers.get("x-forwarded-host")
    host = forwarded_host or request.headers.get("host") or ""
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme or "http"
    if host.startswith(("backend:", "127.0.0.1:", "localhost:")) or not host:
        return "http://192.168.0.11:3066"
    return f"{proto}://{host}".rstrip("/")


@router.get("/agent-hosts")
async def list_perf_agent_hosts(
    _: User = Depends(require_permission("perf:run")),
    db: AsyncSession = Depends(get_db),
):
    return {
        "code": 200,
        "message": "success",
        "data": await perf_ssh_hosts.list_hosts(db),
    }


@router.post("/agent-hosts")
async def create_perf_agent_host(
    payload: AgentHostIn,
    current: User = Depends(require_permission("perf:run")),
    db: AsyncSession = Depends(get_db),
):
    """保存凭据并探测 SSH；部署仅由显式 deploy 请求触发。"""
    values = _clean_host_input(payload)
    exists = await db.execute(
        select(PerfAgentHost.id).where(PerfAgentHost.name == values["name"])
    )
    if exists.scalar_one_or_none() is not None:
        raise ConflictError("机器名称已存在，请换一个名称")
    from app.core.crypto import encrypt

    row = PerfAgentHost(
        name=values["name"],
        host=values["host"],
        port=values["port"],
        username=values["username"],
        password_encrypted=encrypt(values["password"]),
        ssh_status="unknown",
        deploy_status="pending",
        created_by=current.id,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    data = await perf_ssh_hosts.probe_host(db, row)
    await db.commit()
    return {
        "code": 200,
        "message": "SSH 已连接，待手动部署" if row.ssh_status == "online" else "已保存，SSH 连接失败，请检查凭据或网络后重试",
        "data": data,
    }


@router.post("/agent-hosts/{host_id}/probe")
async def probe_perf_agent_host(
    host_id: int,
    _: User = Depends(require_permission("perf:run")),
    db: AsyncSession = Depends(get_db),
):
    row = await db.get(PerfAgentHost, host_id)
    if not row:
        raise NotFoundError("SSH 施压机不存在")
    data = await perf_ssh_hosts.probe_host(db, row)
    await db.commit()
    return {"code": 200, "message": "SSH 检测完成", "data": data}


@router.post("/agent-hosts/{host_id}/deploy")
async def deploy_perf_agent_host(
    host_id: int,
    request: Request,
    _: User = Depends(require_permission("perf:run")),
    db: AsyncSession = Depends(get_db),
):
    row = await db.get(PerfAgentHost, host_id)
    if not row:
        raise NotFoundError("SSH 施压机不存在")
    if row.deploy_status == "provisioning":
        return {
            "code": 200, "message": "该机器正在部署中",
            "data": {"id": host_id, "started": False},
        }
    await perf_ssh_hosts.probe_host(db, row)
    await db.commit()
    if row.ssh_status != "online":
        raise BadRequestError("SSH 连接失败，请检查连接状态后重试部署")
    row.deploy_status = "pending"
    row.last_error = None
    await db.commit()
    started = perf_ssh_hosts.schedule_provision(host_id, _agent_public_url(request))
    return {
        "code": 200,
        "message": "已开始重新部署" if started else "该机器正在部署中",
        "data": {"id": host_id, "started": started},
    }


@router.delete("/agent-hosts/{host_id}")
async def delete_perf_agent_host(
    host_id: int,
    _: User = Depends(require_permission("perf:run")),
    db: AsyncSession = Depends(get_db),
):
    row = await db.get(PerfAgentHost, host_id)
    if not row:
        raise NotFoundError("SSH 施压机不存在")
    if row.deploy_status == "provisioning":
        raise ConflictError("正在部署，请等待完成后再移除")
    agent_row = (
        await db.execute(select(PerfAgent).where(PerfAgent.name == row.name))
    ).scalar_one_or_none()
    if agent_row and agent_row.current_run_id is not None:
        raise ConflictError("该施压机正在执行压测，不能移除")
    try:
        await perf_ssh_hosts.stop_remote_agent(row)
    except Exception as exc:  # noqa: BLE001 - 保留记录，避免远程 agent 变成无主守护进程
        raise BadRequestError(f"未能停止远程 agent，已保留配置：{exc}") from exc
    if agent_row:
        await db.delete(agent_row)
    await db.delete(row)
    await db.commit()
    return {"code": 200, "message": "已停止远程 agent 并移出机群", "data": {"id": host_id}}
