"""Skills 市场：GitHub 导入（clone/download 降级）、本地导入、检查更新、更新、删除与批量删除。"""
from datetime import datetime, timezone
import asyncio
import io
import json
import os
import subprocess
import zipfile
from pathlib import Path
from fastapi import APIRouter, Depends, File, UploadFile
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.v1.auth import require_permission
from app.config import settings
from app.core.exceptions import BadRequestError, NotFoundError
from app.core.paths import safe_filename, safe_join
from app.core.uploads import UploadTooLargeError, read_upload_limited
from app.database import get_db
from app.models.ai import AppSetting, Skill, SkillArtifact, SkillRun
from app.models.system import User
from app.services.skill_runtime import (
    EXPORT_DEFAULT_KEY,
    export_session_reply,
    get_export_default_formats,
    load_contract,
    normalize_export_formats,
    parse_override,
    resolve_export_formats,
)
from ._shared import SKILLS_DIR, _CHECK_CONCURRENCY, _CLONE_TIMEOUT_SECONDS, _apply_github_mirror, _classify_clone_failure, _fresh_staging_path, _force_rmtree, _git_root, _local_sha, _manifest_metadata, _parse_github, _remote_sha, _safe_extract_zip, _skill_manifests
router = APIRouter()
# ==================== Skills 市场 ====================
@router.get("")
async def list_skills(
    _: User = Depends(require_permission("skill:manage")), db: AsyncSession = Depends(get_db)
):
    result = await db.execute(select(Skill).order_by(Skill.id.desc()))
    skills = result.scalars().all()
    # 全局默认只在列表里查一次：几十个技能逐个查同一行纯属浪费。
    default_formats = await get_export_default_formats(db)
    out = []
    for s in skills:
        artifact_count = await db.scalar(
            select(func.count(SkillArtifact.id)).where(SkillArtifact.skill_id == s.id)
        )
        contract, _ = load_contract(s)
        out.append(
            {
                "id": s.id,
                "name": s.name,
                "version": s.version,
                "source": s.source,
                "source_url": s.source_url,
                "description": s.description,
                "status": s.status,
                "status_reason": s.status_reason,
                "artifact_count": artifact_count or 0,
                "commit_sha": s.commit_sha,
                "remote_sha": s.remote_sha,
                "last_checked_at": s.last_checked_at.isoformat() if s.last_checked_at else None,
                # 现算而不是存字段，免得每次写 sha 都要记得同步。任一 sha 为空视为"判不出"，不闪红点
                "update_available": bool(
                    s.commit_sha and s.remote_sha and s.commit_sha != s.remote_sha
                ),
                # 该技能实际生效的导出格式（override > manifest > 全局默认）与
                # 技能级覆盖原文（null=没覆盖）。导出确认框与编辑弹框据此渲染。
                "export_formats": list(
                    resolve_export_formats(contract, s.export_override, default_formats)
                ),
                "export_override": _parse_override(s.export_override),
                "input_parameters": list(contract.parameters) if contract and contract.script else [],
                "created_at": s.created_at.isoformat() if s.created_at else None,
            }
        )
    return {"code": 200, "message": "success", "data": out}


def _parse_override(raw: str | None) -> list[str] | None:
    """兼容壳：解析逻辑单源在 skill_runtime.parse_override。"""
    return parse_override(raw)


class GithubImport(BaseModel):
    url: str  # 完整 URL 或 owner/repo
    description: str | None = None
    # 自定义技能名：不填则用清单里的 name（或目录名）。只对单技能导入生效
    name: str | None = None


class SkillRename(BaseModel):
    name: str | None = None
    description: str | None = None
    # 技能级导出格式覆盖：null = 清除覆盖（跟随全局默认）；数组 = 覆盖
    # （空数组 = 明确禁用该技能的回复导出）。
    export_override: list[str] | None = None
    clear_export_override: bool = False


def _git_clone(url: str, dest: str) -> None:
    """同步 git clone，供 ``asyncio.to_thread`` 调用。

    刻意保留 subprocess.run(...) 的直接调用形态：tests/test_child_env_guard.py 用 AST 扫描调用点守卫"子进程不许隐式继承全量环境"，写成参数会从扫描器消失。
    """
    subprocess.run(
        ["git", "clone", "--depth", "1", url, dest],
        check=True,
        capture_output=True,
        timeout=_CLONE_TIMEOUT_SECONDS,
    )


@router.post("/import/github")
async def import_from_github(
    payload: GithubImport,
    _: User = Depends(require_permission("skill:manage")),
    db: AsyncSession = Depends(get_db),
):
    """从 GitHub 导入 Skill。尝试 git clone，失败降级为登记。

    同一 URL 重复调用即「重试导入」：已登记的记录会被就地更新，不会产生重复条目。
    """
    repo_name, clone_url = _parse_github(payload.url)
    fetch_url = _apply_github_mirror(clone_url)
    os.makedirs(SKILLS_DIR, exist_ok=True)
    # repo_name 取 URL 最后一段，".../owner/.." 会得到 ".."：消毒后再拼路径，否则 install_path 指到 uploads/ 本身、清理会端掉整个上传目录
    repo_name = safe_filename(repo_name, fallback="skill")
    install_path = safe_join(SKILLS_DIR, repo_name)
    # 上一次失败留下的 staging 必须真清掉（Windows 只读 git 对象），否则重试死在 "destination path already exists"。清不掉就换空路径
    staging_path = _fresh_staging_path(install_path)

    status = "installed"
    msg = "导入成功"
    reason = None
    try:
        # git clone 是同步阻塞调用（最长 _CLONE_TIMEOUT_SECONDS），扔进线程池以免卡住事件循环里的其它请求与 SSE
        await asyncio.to_thread(_git_clone, fetch_url, staging_path)
        manifests = _skill_manifests(staging_path)
        if not manifests:
            raise ValueError("仓库中未找到 SKILL.md")
        if os.path.exists(install_path):
            # 只保留一份回滚副本：重试导入是常规操作，每次开新 .backupN 会永久堆积。先清上一份，清不掉才退到带序号路径
            backup_path = f"{install_path}.backup"
            if not _force_rmtree(backup_path):
                suffix = 1
                while os.path.exists(backup_path):
                    backup_path = f"{install_path}.backup{suffix}"
                    suffix += 1
            os.replace(install_path, backup_path)
        os.replace(staging_path, install_path)
    except Exception as e:  # noqa: BLE001
        # _force_rmtree 而非 ignore_errors：staging 里有只读 git pack 文件，忽略错误会把残留留给下次重试
        _force_rmtree(staging_path)
        status = "pending"
        reason = _classify_clone_failure(e, clone_url)
        msg = f"已登记，但未安装成功：{reason[:180]}"

    # 一个仓库可能装多个技能（顶层一目录一个最常见）。去重键 (source_url, name) 允许同仓库多条记录，这里全登记
    manifests = _skill_manifests(install_path) if status == "installed" else []
    install_root = Path(install_path).resolve()
    # 版本基线：此刻 install_path 是 clone 下来的仓库根。刚 clone 完等于刚对过账，remote_sha 与 last_checked_at 一起写，避免显示成"从未检查"
    installed_sha = _local_sha(Path(install_path)) if status == "installed" else None
    checked_at = datetime.now(timezone.utc) if installed_sha else None

    entries: list[dict] = []
    for manifest in manifests:
        manifest_name, manifest_description = _manifest_metadata(manifest)
        # 没有 YAML frontmatter 的清单退到所在目录名（约定即技能名）。退到 repo_name 会让同仓库多技能撞名被去重折叠成一条
        nested = manifest.parent.resolve() != install_root
        fallback = manifest.parent.name if nested else repo_name
        entries.append(
            {
                "name": manifest_name or fallback or repo_name,
                "description": manifest_description,
                # install_path 指向清单所在目录，指到具体技能目录才不会让同仓库技能互相串正文
                "install_path": str(manifest.parent),
            }
        )
    # 自定义名只对"导入结果恰好一个技能"生效；原始名保留进 original_name 作 description 为空时的回退
    if payload.name and payload.name.strip():
        if len(entries) == 1:
            entries[0]["original_name"] = entries[0]["name"]
            entries[0]["name"] = payload.name.strip()
        elif len(entries) > 1:
            # 多技能仓库套同一个名字会被 (source_url, name) 去重折叠，故忽略自定义名按原名落库
            pass
    if not entries:
        entries = [{"name": repo_name, "description": None, "install_path": None}]

    saved: list[dict] = []
    for entry in entries:
        existing = await db.scalar(
            select(Skill).where(Skill.source_url == clone_url, Skill.name == entry["name"])
        )
        if existing:
            if status == "installed":
                existing.install_path = entry["install_path"]
            existing.description = (
                payload.description or entry["description"] or existing.description
            )
            existing.status = status
            existing.status_reason = reason if status == "pending" else None
            if installed_sha:
                existing.commit_sha = installed_sha
                existing.remote_sha = installed_sha
                existing.last_checked_at = checked_at
            await db.flush()
            await db.refresh(existing)
            saved.append({"id": existing.id, "name": existing.name, "status": status})
            continue
        skill = Skill(
            name=entry["name"],
            source="github",
            source_url=clone_url,
            install_path=entry["install_path"],
            description=payload.description or entry["description"],
            status=status,
            status_reason=reason if status == "pending" else None,
            commit_sha=installed_sha,
            remote_sha=installed_sha,
            last_checked_at=checked_at,
        )
        db.add(skill)
        await db.flush()
        await db.refresh(skill)
        saved.append({"id": skill.id, "name": skill.name, "status": status})

    if status == "installed":
        # 清掉被本次成功导入取代的失败占位记录（早先扫不到清单会按仓库名落一条 pending）。只删同源且仍 pending 的
        kept = {s["name"] for s in saved}
        stale = await db.execute(
            select(Skill).where(
                Skill.source_url == clone_url,
                Skill.status == "pending",
                Skill.name.notin_(kept),
            )
        )
        for ghost in stale.scalars().all():
            await db.delete(ghost)
        await db.flush()
        if len(saved) > 1:
            names = "、".join(s["name"] for s in saved)
            msg = f"导入成功：识别到 {len(saved)} 个技能（{names}）"

    return {
        "code": 200,
        "message": msg,
        # data 保持单条形状不变（前端按此取值）；完整清单放 skills/count，不隐瞒真实数量
        "data": {**saved[0], "count": len(saved), "skills": saved},
    }


@router.post("/import/local")
async def import_local(
    file: UploadFile = File(...),
    _: User = Depends(require_permission("skill:manage")),
    db: AsyncSession = Depends(get_db),
):
    """本地导入 Skill 包。

    zip 包会解压到独立目录（与 GitHub 导入产出目录一致，技能文件方可被引用）；
    非 zip 的单文件则原样落盘。二者 install_path 均指向可用的技能根。
    """
    if not file.filename:
        raise BadRequestError("未接收到文件")
    os.makedirs(SKILLS_DIR, exist_ok=True)
    # 文件名是客户端给的，可能带 ../ 或盘符：压成纯文件名再 safe_join 兜底。install_path 会被清空，越界等于删仓库外目录
    upload_name = safe_filename(file.filename, fallback="skill")
    name = os.path.splitext(upload_name)[0] or "skill"
    try:
        raw = await read_upload_limited(
            file, settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
        )
    except UploadTooLargeError as exc:
        raise BadRequestError(
            f"文件超过限制（最大 {settings.MAX_UPLOAD_SIZE_MB}MB）"
        ) from exc
    if not raw:
        raise BadRequestError("文件为空")

    is_zip = upload_name.lower().endswith(".zip") or zipfile.is_zipfile(io.BytesIO(raw))
    if is_zip:
        # 解压到以包名命名的目录，已存在先清空避免残留。_force_rmtree 清不掉直接报错，不能解到脏目录上
        install_path = safe_join(SKILLS_DIR, name)
        if not _force_rmtree(install_path):
            raise BadRequestError(f"目标目录无法清空（可能有文件被占用）：{install_path}")
        os.makedirs(install_path, exist_ok=True)
        try:
            extracted = _safe_extract_zip(raw, install_path)
        except zipfile.BadZipFile:
            _force_rmtree(install_path)
            raise BadRequestError("无效的 zip 压缩包")
        except BadRequestError:
            _force_rmtree(install_path)
            raise
        except Exception:
            _force_rmtree(install_path)
            raise
        msg = f"本地导入成功（解压 {extracted} 个文件）"
    else:
        # 非压缩包：单文件原样保存
        install_path = safe_join(SKILLS_DIR, upload_name)
        with open(install_path, "wb") as f:
            f.write(raw)
        msg = "本地导入成功"

    skill = Skill(
        name=name,
        source="local",
        source_url=None,
        install_path=install_path,
        description=None,
        status="installed",
    )
    db.add(skill)
    await db.flush()
    await db.refresh(skill)
    return {"code": 200, "message": msg, "data": {"id": skill.id, "name": name}}


class CheckUpdatesRequest(BaseModel):
    # 缺省 = 检查所有 github 来源的技能
    skill_ids: list[int] | None = None


def _probe_repo(source_url: str, install_paths: list[str | None]) -> dict:
    """探一个仓库：本地 sha + 远端 sha。**在线程里跑**，不碰数据库。

    本地 sha 每次重新读磁盘而非信库里的 commit_sha（老记录该字段为 NULL，也能纠正目录被外部换过）。install_paths 传整组，任一条能定位到 .git 即可。
    """
    root = None
    for p in install_paths:
        root = _git_root(p)
        if root:
            break

    local = _local_sha(root) if root else None
    remote, error = _remote_sha(source_url)

    if local is None and error is None:
        # 远端探到了、本地读不出来：这不是网络问题，别让它套用网络故障的建议。
        error = "无法确定本地版本：安装目录里没有 .git（可能是手工放进去或被清理过），只能重装"
    return {"local": local, "remote": remote, "error": error}


@router.post("/check-updates")
async def check_updates(
    payload: CheckUpdatesRequest | None = None,
    _: User = Depends(require_permission("skill:manage")),
    db: AsyncSession = Depends(get_db),
):
    """检查远端是否有新版本。用 git ls-remote 比对 commit，不下载仓库内容。

    只处理 github 来源（本地导入无远端可比）。按 source_url 分组，一个仓库只探一次网络：逐条探测会把 N 条记录打成 N 次往返，连不通时串行叠加能挂好几分钟。
    """
    wanted = (payload.skill_ids if payload else None) or []
    query = select(Skill).where(Skill.source == "github", Skill.source_url.is_not(None))
    if wanted:
        query = query.where(Skill.id.in_(wanted))
    rows = (await db.execute(query.order_by(Skill.id))).scalars().all()

    # source_url -> 该仓库下的所有记录
    groups: dict[str, list[Skill]] = {}
    for s in rows:
        groups.setdefault(s.source_url or "", []).append(s)

    sem = asyncio.Semaphore(_CHECK_CONCURRENCY)

    async def one(url: str, members: list[Skill]) -> tuple[str, dict]:
        async with sem:
            # git 是阻塞子进程，必须挪出事件循环，否则整个后端在探测期间不响应
            probe = await asyncio.to_thread(
                _probe_repo, url, [m.install_path for m in members]
            )
        return url, probe

    probes = dict(await asyncio.gather(*(one(u, m) for u, m in groups.items())))

    now = datetime.now(timezone.utc)
    items: list[dict] = []
    outdated = 0
    failed = 0
    for url, members in groups.items():
        probe = probes[url]
        local, remote, error = probe["local"], probe["remote"], probe["error"]
        available = bool(local and remote and local != remote)
        if error:
            failed += 1
        for s in members:
            # 探到什么写什么：探测失败时保留上一次的结果，不要把已知信息擦成 NULL。
            if local:
                s.commit_sha = local
            if remote:
                s.remote_sha = remote
                s.last_checked_at = now
            if available:
                outdated += 1
            items.append(
                {
                    "id": s.id,
                    "name": s.name,
                    "source_url": url,
                    "local_sha": local,
                    "remote_sha": remote,
                    "update_available": available,
                    "checked_at": s.last_checked_at.isoformat() if s.last_checked_at else None,
                    "error": error,
                }
            )

    return {
        "code": 200,
        "message": "success",
        "data": {
            "checked": len(items),
            "repos": len(groups),
            "outdated": outdated,
            "failed": failed,
            "items": items,
        },
    }


@router.post("/{skill_id}/update")
async def update_skill(
    skill_id: int,
    _: User = Depends(require_permission("skill:manage")),
    db: AsyncSession = Depends(get_db),
):
    """更新到远端最新版本：重新 clone 整个仓库并原子换入。

    走 import_from_github 而非 git pull：前者的 staging→backup→replace 已跑通，git pull 在浅克隆上要先 --unshallow 且易冲突。
    副作用：整目录替换会连带重装同仓库的其它技能，需如实报出。
    """
    skill = await db.get(Skill, skill_id)
    if not skill:
        raise NotFoundError("技能不存在")
    if skill.source != "github" or not skill.source_url:
        raise BadRequestError("本地导入的技能没有远端来源，无法更新；请重新用「本地导入」上传新版本")

    before = skill.commit_sha
    siblings = (
        await db.execute(
            select(Skill.name).where(
                Skill.source_url == skill.source_url, Skill.id != skill.id
            )
        )
    ).scalars().all()

    result = await import_from_github(GithubImport(url=skill.source_url), _, db)
    # 先 flush 再 refresh：refresh 从事务重读，未 flush 的改动会被覆盖回旧值
    await db.flush()
    await db.refresh(skill)

    return {
        "code": 200,
        "message": result.get("message") or "已更新",
        "data": {
            "id": skill.id,
            "name": skill.name,
            "from": before,
            "to": skill.commit_sha,
            "updated": bool(before and skill.commit_sha and before != skill.commit_sha),
            # 同仓库被连带重装的其它技能，前端要把这句话摊给用户看
            "also_reinstalled": list(siblings),
            "status": skill.status,
            "status_reason": skill.status_reason,
        },
    }



def _remove_skill_files(skill: Skill) -> None:
    """删掉技能在磁盘上的实体（目录或单文件）。单个删除与批量删除共用。

    install_path 可能指向单个文件而非目录，两种都要处理。
    """
    if skill.install_path and os.path.exists(skill.install_path):
        if os.path.isdir(skill.install_path):
            # _force_rmtree 而非 ignore_errors：GitHub 目录带只读 .git pack，忽略错误会让记录删了文件还在
            _force_rmtree(skill.install_path)
        else:
            try:
                os.remove(skill.install_path)
            except OSError:
                pass


async def _assistant_reply(
    db: AsyncSession,
    user_id: int,
    session_id: int,
    message_id: int | None = None,
) -> str:
    """取（本人会话的）一条助手回复正文；没有就 404。

    给了 message_id：必须属于该会话、role=assistant、会话归当前用户。
    没给：仍取最新一条助手回复（老调用方不变）。
    export-reply 与 export-preview 共用。
    """
    from app.models.ai import ChatMessage
    from app.api.v1.ai.sessions import _get_owned_session

    session = await _get_owned_session(db, session_id, user_id)
    if message_id is not None:
        row = await db.scalar(
            select(ChatMessage).where(
                ChatMessage.id == message_id,
                ChatMessage.session_id == session.id,
                ChatMessage.role == "assistant",
            )
        )
        if row is None or not (row.content or "").strip():
            raise NotFoundError("该会话还没有可导出的回复")
        return row.content
    reply = await db.scalar(
        select(ChatMessage.content)
        .where(ChatMessage.session_id == session.id, ChatMessage.role == "assistant")
        .order_by(ChatMessage.id.desc())
        .limit(1)
    )
    if not reply or not reply.strip():
        raise NotFoundError("该会话还没有可导出的回复")
    return reply


@router.delete("/{skill_id}")
async def delete_skill(
    skill_id: int,
    _: User = Depends(require_permission("skill:manage")),
    db: AsyncSession = Depends(get_db),
):
    skill = await db.get(Skill, skill_id)
    if not skill:
        raise NotFoundError("Skill 不存在")
    _remove_skill_files(skill)
    await db.delete(skill)
    return {"code": 200, "message": "已删除", "data": {"id": skill_id}}


class BatchDelete(BaseModel):
    ids: list[int]


@router.post("/batch-delete")
async def batch_delete(
    payload: BatchDelete,
    _: User = Depends(require_permission("skill:manage")),
    db: AsyncSession = Depends(get_db),
):
    """批量删除 Skills。"""
    deleted = []
    for sid in payload.ids:
        skill = await db.get(Skill, sid)
        if skill:
            _remove_skill_files(skill)
            await db.delete(skill)
            deleted.append(sid)
    return {"code": 200, "message": f"已删除 {len(deleted)} 项", "data": {"ids": deleted}}


@router.patch("/{skill_id}")
async def rename_skill(
    skill_id: int,
    payload: SkillRename,
    _: User = Depends(require_permission("skill:manage")),
    db: AsyncSession = Depends(get_db),
):
    """重命名技能 / 修改描述 / 配置导出格式覆盖。只动库里元数据，磁盘目录与文件一律不碰。

    name 是聊天里 @引用 的键：改了名，旧会话里的引用就解析不到旧名字了——这是
    重命名的天然代价，在这里明说比让用户事后发现"技能突然不生效"要好。

    export_override 的三态语义（SkillRename 上的注释也写了一份）：
    - clear_export_override=True → 清除覆盖（export_override=None），跟随全局默认；
    - export_override=[]（空数组）→ 明确禁用该技能的回复导出；
    - export_override=[...] → 覆盖为指定格式（非法格式名直接拒绝，别静默丢弃）。
    """
    skill = await db.get(Skill, skill_id)
    if not skill:
        raise NotFoundError("技能不存在")
    renamed = False
    if payload.name is not None:
        new_name = payload.name.strip()
        if not new_name:
            raise BadRequestError("技能名不能为空")
        if new_name != skill.name:
            clash = await db.scalar(
                select(Skill).where(Skill.name == new_name, Skill.id != skill.id)
            )
            if clash:
                raise BadRequestError(f"技能名「{new_name}」已被占用（id={clash.id}）")
            skill.name = new_name
            renamed = True
    if payload.description is not None:
        skill.description = payload.description.strip() or None
    if payload.clear_export_override:
        skill.export_override = None
    elif payload.export_override is not None:
        formats = normalize_export_formats(payload.export_override)
        skill.export_override = json.dumps(formats, ensure_ascii=False) if formats else "[]"
    await db.flush()
    await db.refresh(skill)
    note = "（聊天里的旧引用需改用新名称）" if renamed else ""
    return {
        "code": 200,
        "message": f"已保存{note}",
        "data": {
            "id": skill.id,
            "name": skill.name,
            "description": skill.description,
            "export_override": _parse_override(skill.export_override),
        },
    }



# ==================== 来源备注（按 GitHub 仓库一条） ====================
# 备注挂"来源"而非单个技能：用户关心的是"这个仓库是干嘛的"。
# 存 app_settings：key = skill_source_note:{source_key}，value = 备注文本。
# source_key 与前端 skillSourceKey 同口径（host/path，去 .git），"local"=本地导入组。

_NOTE_KEY_PREFIX = "skill_source_note:"


def _note_key(source_key: str) -> str:
    return _NOTE_KEY_PREFIX + (source_key or "local").strip()


@router.get("/source-note")
async def get_source_note(
    source_key: str,
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    """读一条来源备注；没写过返回空串（与"写过但清空了"统一，前端不区分）。

    读权限放宽到 ai:chat：AI 会话里悬停来源名要看备注，那边的用户只有对话权限
    （skill:manage 的人都能写，读不该更严）。写仍需 skill:manage。
    """
    _ = current
    row = await db.scalar(
        select(AppSetting).where(AppSetting.key == _note_key(source_key))
    )
    return {"code": 200, "message": "success", "data": {"note": (row.value or "") if row else ""}}


class SourceNoteUpdate(BaseModel):
    source_key: str
    note: str = ""


@router.put("/source-note")
async def put_source_note(
    payload: SourceNoteUpdate,
    _: User = Depends(require_permission("skill:manage")),
    db: AsyncSession = Depends(get_db),
):
    """写一条来源备注。空串 = 清空（行保留，下次覆写）。"""
    key = _note_key(payload.source_key)
    value = (payload.note or "").strip() or None
    row = await db.scalar(select(AppSetting).where(AppSetting.key == key))
    if row is None:
        if value is not None:
            db.add(AppSetting(key=key, value=value))
    else:
        row.value = value
    await db.flush()
    return {"code": 200, "message": "已保存", "data": {"note": payload.note or ""}}
@router.get("/runs")
async def list_skill_runs(
    limit: int = 50,
    current: User = Depends(require_permission("skill:manage")),
    db: AsyncSession = Depends(get_db),
):
    """最近运行记录；普通管理员只见自己触发的记录，系统级账号可看全部。"""
    limit = max(1, min(limit, 100))
    stmt = select(SkillRun).order_by(SkillRun.id.desc()).limit(limit)
    if getattr(current, "is_superuser", False) is not True:
        stmt = stmt.where(SkillRun.user_id == current.id)
    rows = (await db.execute(stmt)).scalars().all()
    return {"code": 200, "message": "success", "data": [
        {"id": r.id, "skill_id": r.skill_id, "session_id": r.session_id,
         "status": r.status, "inputs": r.input_json, "output": r.output,
         "error": r.error, "exit_code": r.exit_code, "duration_ms": r.duration_ms,
         "created_at": r.created_at.isoformat() if r.created_at else None,
         "finished_at": r.finished_at.isoformat() if r.finished_at else None}
        for r in rows
    ]}


# ==================== 导出默认格式（全局设置） ====================
@router.get("/export-default")
async def get_export_default(
    _: User = Depends(require_permission("skill:manage")),
    db: AsyncSession = Depends(get_db),
):
    """读全局默认导出格式（app_settings；没配置过返回出厂默认）。"""
    formats = await get_export_default_formats(db)
    return {"code": 200, "message": "success", "data": {"formats": list(formats)}}


class ExportDefaultUpdate(BaseModel):
    # 空数组 = 全局也禁用导出（所有未覆盖技能的确认框不再弹出）。
    formats: list[str]


@router.put("/export-default")
async def put_export_default(
    payload: ExportDefaultUpdate,
    _: User = Depends(require_permission("skill:manage")),
    db: AsyncSession = Depends(get_db),
):
    """写全局默认导出格式。聊天页「导出」下拉里勾选即存，下一次发送即生效。"""
    formats = normalize_export_formats(payload.formats)
    value = json.dumps(formats, ensure_ascii=False)
    row = await db.scalar(select(AppSetting).where(AppSetting.key == EXPORT_DEFAULT_KEY))
    if row is None:
        db.add(AppSetting(key=EXPORT_DEFAULT_KEY, value=value))
    else:
        row.value = value
    await db.flush()
    return {"code": 200, "message": "已保存默认导出格式", "data": {"formats": formats}}


class ExportReplyRequest(BaseModel):
    """回复导出/预览共用：会话 id + 格式清单；可选 message_id 钉死助手回复。"""

    session_id: int
    formats: list[str]
    message_id: int | None = None
    template: str = "standard"


@router.post("/{skill_id}/export-reply")
async def export_reply_endpoint(
    skill_id: int,
    payload: ExportReplyRequest,
    current: User = Depends(require_permission("skill:manage")),
    db: AsyncSession = Depends(get_db),
):
    """把指定会话的一条助手回复按勾选的格式导出成产物落库。

    给了 message_id 就钉死那条，否则取最新；归属校验走会话。
    """
    if payload.template not in {"standard", "compact"}:
        raise BadRequestError("不支持的文档模板")
    formats = normalize_export_formats(payload.formats)
    if not formats:
        # 三键齐全：前端无条件读 data.errors / data.artifacts，缺键会直接报错。
        return {
            "code": 200,
            "message": "未选择任何导出格式",
            "data": {"files": [], "artifacts": [], "errors": []},
        }
    reply = await _assistant_reply(
        db, current.id, payload.session_id, payload.message_id
    )

    from app.models.ai import ChatMessage

    message_id = payload.message_id
    if message_id is None:
        latest = await db.scalar(
            select(ChatMessage.id)
            .where(ChatMessage.session_id == payload.session_id, ChatMessage.role == "assistant")
            .order_by(ChatMessage.id.desc())
            .limit(1)
        )
        message_id = latest
    saved, errors = await export_session_reply(
        db, skill_id, reply, payload.session_id, duration_ms=0, formats=formats,
        message_id=message_id, template=payload.template,
    )
    names = [a["filename"] for a in saved]
    if saved:
        await db.commit()
        msg = f"已生成产物并存入 Skills 产物库：{'、'.join(names)}"
    else:
        msg = "；".join(errors) or "未生成任何产物"
    return {
        "code": 200,
        "message": msg,
        # files 是纯文件名数组（老调用方不变），artifacts 是带 id 形态供产物卡片拉预览
        "data": {"files": names, "artifacts": saved, "errors": errors},
    }


@router.post("/{skill_id}/export-preview")
async def export_preview_endpoint(
    skill_id: int,
    payload: ExportReplyRequest,
    current: User = Depends(require_permission("skill:manage")),
    db: AsyncSession = Depends(get_db),
):
    """对会话一条助手回复做**试转换**，返回预览数据但不落任何产物。

    给了 message_id 就钉死那条，否则取最新。走与确认导出同一套转换器；docx 给 HTML 片段，其余给 base64。请求模型与 export-reply 共用。
    """
    import base64

    from app.services.skill_export import export_reply
    from app.api.v1.skills.artifacts import _docx_to_html

    if payload.template not in {"standard", "compact"}:
        raise BadRequestError("不支持的文档模板")
    formats = normalize_export_formats(payload.formats)
    if not formats:
        return {"code": 200, "message": "未选择任何格式", "data": {"previews": {}}}

    reply = await _assistant_reply(
        db, current.id, payload.session_id, payload.message_id
    )
    produced, errors = export_reply(reply, formats, title="导出预览", template=payload.template)
    previews: dict[str, dict] = {}
    for item in produced:
        ext = item["filename"].rsplit(".", 1)[-1].lower()
        if ext == "docx":
            # docx 前端没有渲染器：转成 HTML 片段给沙箱 iframe（与产物库同款管线）
            import io as _io
            import tempfile as _tempfile
            import os as _os

            fd, tmp = _tempfile.mkstemp(suffix=".docx")
            try:
                with _os.fdopen(fd, "wb") as f:
                    f.write(item["data"])
                previews["docx"] = {"kind": "html", "html": _docx_to_html(tmp), "filename": item["filename"]}
            finally:
                _os.unlink(tmp)
        else:
            previews[ext] = {
                "kind": "bytes",
                "data": base64.b64encode(item["data"]).decode("ascii"),
                "mime": item["content_type"],
                "filename": item["filename"],
            }
    return {"code": 200, "message": "ok", "data": {"previews": previews, "errors": errors}}

