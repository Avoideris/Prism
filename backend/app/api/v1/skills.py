"""Skills 市场与产物库 API。

- Skills 市场：GitHub 导入（clone/download）、本地导入、启用/禁用/删除
- 产物库：产物列表、下载、删除

GitHub 导入采用轻量方式：记录来源信息，尝试 git clone 到 install_path。
真实 clone 需要环境有 git 且网络可达，失败时降级为仅登记（status=pending）。
"""
from datetime import datetime, timezone

import asyncio
import io
import os
import re
import secrets
import shutil
import stat
import subprocess
import zipfile
from pathlib import Path

from fastapi import APIRouter, Depends, File, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import get_current_user_dep
from app.config import settings
from app.core.exceptions import BadRequestError, NotFoundError
from app.core.paths import safe_filename, safe_join
from app.core.uploads import UploadTooLargeError, read_upload_limited
from app.database import get_db
from app.models.ai import Skill, SkillArtifact
from app.models.system import User

router = APIRouter(prefix="/skills", tags=["Skills"])

SKILLS_DIR = os.path.join(settings.UPLOAD_DIR, "skills")


def _force_rmtree(path: str) -> bool:
    """删除目录树，能清就清干净；返回是否已确实不存在。

    Windows 上 git 会把 `.git/objects/pack/*.idx|.pack` 置只读，`shutil.rmtree` 撞上
    只读文件直接抛 PermissionError(WinError 5)。此前这里用的是 `ignore_errors=True`，
    异常被吞掉、目录留在原地，下一次 `git clone` 立刻死在
    "destination path already exists and is not an empty directory" ——
    重试按钮从此永远点不通，哪怕网络已经恢复。

    所以不能忽略错误，要真去掉只读位再删。仍删不掉（文件被占用等）就如实返回 False，
    由调用方换一个 staging 路径，而不是假装删掉了。
    """
    if not os.path.exists(path):
        return True

    def _on_error(func, target, exc_info):
        # 只读导致的失败：加上写权限再重试一次；其它错误交给外层处理
        try:
            os.chmod(target, stat.S_IWRITE)
            func(target)
        except Exception:  # noqa: BLE001
            pass

    try:
        # onexc 是 3.12 起的新签名，onerror 在 3.12 起弃用；两边都兼容
        try:
            shutil.rmtree(path, onexc=lambda f, p, e: _on_error(f, p, e))
        except TypeError:
            shutil.rmtree(path, onerror=_on_error)
    except Exception:  # noqa: BLE001
        pass
    return not os.path.exists(path)


def _fresh_staging_path(install_path: str) -> str:
    """给本次 clone 找一个确定为空的 staging 目录。

    首选 `<install_path>.staging`；清不掉就退让到带序号的兄弟路径，
    保证 clone 永远不会因为上一次的残留而失败。
    """
    base = f"{install_path}.staging"
    if _force_rmtree(base):
        return base
    suffix = 1
    while True:
        candidate = f"{base}{suffix}"
        if _force_rmtree(candidate):
            return candidate
        suffix += 1


# 技能清单可能出现的位置，顺序即优先级：仓库根 → skills/ 容器 → 顶层一目录一技能
# → 各家 agent 约定的隐藏目录。
#
# `*/SKILL.md`（顶层一个目录一个技能）是实测补上的必需项：
# github.com/liyeshunag/skills 正是这种布局（PRD-generate-testcase/skill.md、
# github-generate-testcase/skill.md、github-web-testcase-generator/SKILL.md 三个），
# 而旧列表只认 `skills/*/SKILL.md`——少了 skills/ 这层包装就一个都扫不到，导入落
# pending 并报"仓库中未找到 SKILL.md"，可仓库里明明有三个技能。这就是那条
# 「已安装 skill 卡在待完成」的真因。
#
# 大小写两种都列：Windows 文件系统不区分大小写，Linux 区分，只写一种会在 Linux 上漏。
# 重复命中交给下面的 seen 去重。
_MANIFEST_PATTERNS = (
    "SKILL.md", "skill.md",
    "skills/*/SKILL.md", "skills/*/skill.md",
    "*/SKILL.md", "*/skill.md",
    ".claude/skills/*/SKILL.md", ".claude/skills/*/skill.md",
    ".agents/skills/*/SKILL.md", ".agents/skills/*/skill.md",
    ".cursor/skills/*/SKILL.md", ".cursor/skills/*/skill.md",
)


def _skill_manifests(root: str) -> list[Path]:
    """Find skill manifests in common repository layouts, preferring ``skills/``."""
    base = Path(root)
    candidates: list[Path] = []
    for relative in _MANIFEST_PATTERNS:
        if "*" in relative:
            candidates.extend(base.glob(relative))
        else:
            path = base / relative
            if path.is_file():
                candidates.append(path)
    seen: set[str] = set()
    ordered: list[Path] = []
    for path in candidates:
        # pathlib 的 `*` 连隐藏目录一起匹配，而 clone 下来的仓库里就躺着 .git，
        # 不排掉的话 git 内部文件也可能被当成技能清单。
        if ".git" in path.parts:
            continue
        key = str(path.resolve()).lower()
        if key not in seen:
            seen.add(key)
            ordered.append(path)
    return ordered


def _manifest_metadata(path: Path) -> tuple[str | None, str | None]:
    """Read the small YAML frontmatter used by agent skill manifests."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None, None
    if not text.startswith("---"):
        return None, None
    header = text.split("---", 2)[1]
    name = re.search(r"(?m)^name:\s*['\"]?([^'\"\r\n]+)", header)
    description = re.search(r"(?m)^description:\s*['\"]?([^'\"\r\n]+)", header)
    return (
        name.group(1).strip() if name else None,
        description.group(1).strip() if description else None,
    )


def _parse_github(url_or_repo: str) -> tuple[str, str]:
    """解析 GitHub 输入：完整 URL 或 owner/repo，返回 (name, clone_url)。"""
    s = url_or_repo.strip()
    if s.startswith("http://") or s.startswith("https://") or s.startswith("git@"):
        name = s.rstrip("/").split("/")[-1].replace(".git", "")
        clone_url = s
    else:
        # owner/repo 形式
        name = s.rstrip("/").split("/")[-1]
        clone_url = f"https://github.com/{s.strip('/')}.git"
    return name, clone_url


def _apply_github_mirror(clone_url: str) -> str:
    """可选镜像改写：设了 GITHUB_MIRROR 就把 github.com 前缀换掉，默认不改行为。

    存在的理由：本机直连 github.com 常年不通（clone 光连接就耗二十多秒），
    但改镜像属于环境决策，不该硬编码进代码，所以走环境变量、默认关闭。
    """
    mirror = os.environ.get("GITHUB_MIRROR", "").strip().rstrip("/")
    if not mirror:
        return clone_url
    for prefix in ("https://github.com", "http://github.com"):
        if clone_url.startswith(prefix):
            return mirror + clone_url[len(prefix):]
    return clone_url


# clone 超时：本机实测光连接 github.com 就要 21 秒，30 秒必然在传输阶段被砍。
# 给到 120 秒让「网络慢」和「网络不通」能被区分开。
_CLONE_TIMEOUT_SECONDS = 120


# ls-remote 只取 ref→sha 的映射表，不传仓库内容，所以不该沿用 clone 的 120 秒。
# 本机实测连不通 github.com 要 21 秒才失败，30 秒能让「慢」跑完、「不通」如实报错。
_LS_REMOTE_TIMEOUT_SECONDS = 30

# 检查更新的网络并发上限。一仓库一次探测，串行会把 N 个仓库的失败时间叠成 N×21 秒。
_CHECK_CONCURRENCY = 4


def _git_root(install_path: str | None) -> Path | None:
    """从 install_path 往上找带 .git 的目录，边界不得走出 uploads/skills。

    为什么要往上找：install_path 指向**清单所在目录**（skills.py 里那段注释讲了原因），
    而 .git 在仓库根。库里两种形态都真实存在——``fund-guy-skill`` 的 install_path 就是
    仓库根，``skills/github-web-testcase-generator`` 的 .git 在上一级。

    边界判断照 skill_runtime._contract_dir 的形状：install_path 是库里的字符串，
    不设边界等于让数据决定去哪个目录跑 git。
    """
    if not install_path:
        return None
    allowed = Path(SKILLS_DIR).resolve()
    try:
        root = Path(install_path).resolve()
        root.relative_to(allowed)
    except (ValueError, OSError):
        # 跨盘符比较在 Windows 上抛 ValueError，那种路径本身就不是我们的技能目录
        return None
    for candidate in (root, *root.parents):
        try:
            candidate.relative_to(allowed)
        except ValueError:
            break
        if (candidate / ".git").exists():
            return candidate
    return None


def _local_sha(repo_root: Path) -> str | None:
    """本地已安装的 commit。取不到返回 None——判不出版本不是错误，是一种状态。"""
    try:
        done = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo_root),
            check=True,
            capture_output=True,
            timeout=15,
        )
    except Exception:  # noqa: BLE001
        return None
    sha = done.stdout.decode("utf-8", errors="replace").strip()
    return sha or None


def _remote_sha(clone_url: str, ref: str = "HEAD") -> tuple[str | None, str | None]:
    """探远端 commit，返回 (sha, 中文失败原因)。二者必有一个为 None。

    必须走 _apply_github_mirror 与 _classify_clone_failure：导入那条路已经把
    「镜像改写」和「把 git 的英文 stderr 翻成能照做的中文」做好了，检查更新
    再写一套的结果就是同一个网络故障在两个入口给出两种说法。
    """
    fetch_url = _apply_github_mirror(clone_url)
    try:
        done = subprocess.run(
            ["git", "ls-remote", fetch_url, ref],
            check=True,
            capture_output=True,
            timeout=_LS_REMOTE_TIMEOUT_SECONDS,
        )
    except Exception as e:  # noqa: BLE001
        return None, _classify_clone_failure(e, clone_url)
    out = done.stdout.decode("utf-8", errors="replace").strip()
    if not out:
        # 命令成功但没有匹配的 ref：仓库存在、分支不对。这句必须与网络故障区分开，
        # 否则用户会照着"配代理"的建议白折腾。
        return None, f"远端没有 {ref} 这个引用，仓库可能改了默认分支"
    # 输出形如 "<sha>\t<ref>"，多行时取第一行
    return out.splitlines()[0].split()[0], None



def _classify_clone_failure(exc: Exception, clone_url: str) -> str:
    """把 clone 失败归类成人能照着做下一步的说明。

    旧写法只存 ``f"{type(e).__name__}: {e}"``，对 CalledProcessError 而言等于
    "returned non-zero exit status 128"——git 真正的 stderr 全丢了，用户只看到
    技能卡在 pending，无从判断是网络、仓库不存在，还是仓库里没有 SKILL.md。
    """
    detail = ""
    if isinstance(exc, subprocess.CalledProcessError):
        raw = exc.stderr or b""
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
        detail = " ".join(str(raw).split())[:400]
    else:
        detail = str(exc)[:400]
    low = detail.lower()

    mirror = os.environ.get("GITHUB_MIRROR", "").strip()
    net_hint = (
        "本机到 GitHub 的网络不通。可选下一步：① 给 git 配代理"
        "（git config --global http.proxy http://127.0.0.1:端口）；"
        "② 设环境变量 GITHUB_MIRROR 走镜像后重试导入；③ 手动下载 zip 用「本地导入」。"
    )
    if mirror:
        net_hint += f"（当前 GITHUB_MIRROR={mirror}，镜像本身也可能不可达）"

    if isinstance(exc, subprocess.TimeoutExpired):
        return f"网络不可达：clone 超过 {_CLONE_TIMEOUT_SECONDS} 秒未完成。{net_hint}"
    if isinstance(exc, FileNotFoundError):
        return "环境缺少 git：请安装 Git 并确保 git 在 PATH 中，或改用「本地导入」上传技能包。"
    if isinstance(exc, ValueError):
        return (
            f"仓库已下载但不是技能仓库：{detail}。"
            "需要根目录有 SKILL.md，或 skills/*/SKILL.md、.agents/skills/*/SKILL.md 布局。"
        )
    # 传输层失败的关键词。必须逐字对上 git/curl 真实吐出的措辞，否则分类静默失效、
    # 用户拿到的还是那句 "clone 失败（CalledProcessError）：<原始英文>"。
    # 实测踩过的坑：本机 clone 报的是 "Recv failure: Connection was reset"，
    # 而这里原先只列了 "connection reset" —— 中间多一个 was 就匹配不上。
    transport_markers = (
        "could not resolve host", "failed to connect", "connection refused",
        "connection reset", "connection was reset", "recv failure", "send failure",
        "empty reply from server", "network is unreachable", "no route to host",
        "timed out", "operation too slow", "curl 28", "curl 35", "ssl", "proxy",
    )
    if any(k in low for k in transport_markers):
        return f"网络不可达：{detail}。{net_hint}"
    if any(k in low for k in ("repository not found", "not found", "does not exist")):
        return f"仓库不存在或无权访问：{clone_url}。请核对地址；私有仓库需改用带凭据的地址或「本地导入」。"
    if any(k in low for k in ("authentication failed", "permission denied", "403")):
        return f"没有访问权限：{clone_url}。私有仓库请用带 token 的地址，或改用「本地导入」。"
    # "fatal: unable to access '<url>'" 是 git 所有传输失败的统一前缀，兜底放在最后：
    # 403/404 也带这句，所以必须等上面两条更精确的分支先判完，否则会把权限问题误报成断网。
    if "unable to access" in low:
        return f"网络不可达：{detail}。{net_hint}"
    return f"clone 失败（{type(exc).__name__}）：{detail}"


def _safe_extract_zip(raw: bytes, dest_dir: str) -> int:
    """将 zip 字节安全解压到 dest_dir，防目录穿越（zip-slip）。返回解压文件数。"""
    count = 0
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        if zf.testzip() is not None:
            raise BadRequestError("压缩包损坏")
        dest_abs = os.path.abspath(dest_dir)
        for member in zf.infolist():
            # 拒绝绝对路径与穿越到 dest 之外的成员
            target = os.path.abspath(os.path.join(dest_dir, member.filename))
            if target != dest_abs and not target.startswith(dest_abs + os.sep):
                raise BadRequestError(f"压缩包含非法路径：{member.filename}")
            if member.is_dir():
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(member) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
            count += 1
    return count


# ==================== Skills 市场 ====================
@router.get("")
async def list_skills(
    _: User = Depends(get_current_user_dep), db: AsyncSession = Depends(get_db)
):
    result = await db.execute(select(Skill).order_by(Skill.id.desc()))
    skills = result.scalars().all()
    out = []
    for s in skills:
        artifact_count = await db.scalar(
            select(func.count(SkillArtifact.id)).where(SkillArtifact.skill_id == s.id)
        )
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
                # 现算而不是存字段：两个 sha 都在同一行里，派生它只需要一次比较，
                # 存下来就得保证每次写 sha 都记得同步，迟早漏一处。
                # 两个 sha 有任一为空就是"还判不出来"，绝不能当成"有新版本"去闪红点。
                "update_available": bool(
                    s.commit_sha and s.remote_sha and s.commit_sha != s.remote_sha
                ),
                "created_at": s.created_at.isoformat() if s.created_at else None,
            }
        )
    return {"code": 200, "message": "success", "data": out}


class GithubImport(BaseModel):
    url: str  # 完整 URL 或 owner/repo
    description: str | None = None


@router.post("/import/github")
async def import_from_github(
    payload: GithubImport,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """从 GitHub 导入 Skill。尝试 git clone，失败降级为登记。

    同一 URL 重复调用即「重试导入」：已登记的记录会被就地更新，不会产生重复条目。
    """
    repo_name, clone_url = _parse_github(payload.url)
    fetch_url = _apply_github_mirror(clone_url)
    os.makedirs(SKILLS_DIR, exist_ok=True)
    # repo_name 取的是 URL 最后一段，`.../owner/..` 会得到 ".."：同样要消毒后再拼路径，
    # 否则 install_path 指到 uploads/ 本身，后续的清理会把整个上传目录端掉。
    repo_name = safe_filename(repo_name, fallback="skill")
    install_path = safe_join(SKILLS_DIR, repo_name)
    # 上一次失败留下的 staging 必须真清掉（Windows 只读 git 对象），否则重试必死在
    # "destination path already exists"。清不掉就换个空路径，绝不让残留挡住重试。
    staging_path = _fresh_staging_path(install_path)

    status = "installed"
    msg = "导入成功"
    reason = None
    try:
        subprocess.run(
            ["git", "clone", "--depth", "1", fetch_url, staging_path],
            check=True,
            capture_output=True,
            timeout=_CLONE_TIMEOUT_SECONDS,
        )
        manifests = _skill_manifests(staging_path)
        if not manifests:
            raise ValueError("仓库中未找到 SKILL.md")
        if os.path.exists(install_path):
            # 只保留一份回滚副本。原写法给每次导入都开一个新的 .backupN，而重试导入
            # 现在是常规操作（网络恢复后再点一次），意味着每点一次就在磁盘上多留一整份
            # 带 .git 的仓库拷贝，永不回收。先清掉上一份，清不掉才退到带序号的路径——
            # 宁可多留一份，也不能因为删不动旧备份就让本次导入失败。
            backup_path = f"{install_path}.backup"
            if not _force_rmtree(backup_path):
                suffix = 1
                while os.path.exists(backup_path):
                    backup_path = f"{install_path}.backup{suffix}"
                    suffix += 1
            os.replace(install_path, backup_path)
        os.replace(staging_path, install_path)
    except Exception as e:  # noqa: BLE001
        # 用 _force_rmtree 而非 ignore_errors：clone 半途失败时 staging 里已经躺着
        # 只读的 git pack 文件，忽略错误等于把残留留给下一次重试去撞。
        _force_rmtree(staging_path)
        status = "pending"
        reason = _classify_clone_failure(e, clone_url)
        msg = f"已登记，但未安装成功：{reason[:180]}"

    # 一个仓库可能装着多个技能（顶层一目录一个就是最常见的形态）。旧代码只取
    # `manifests[0]` 建一条记录，同仓库的其它技能在库里根本不存在——用户看到"导入成功"，
    # 实际只收编了三分之一。去重键是 (source_url, name)，本就允许同一仓库多条记录，
    # 这里如实全登记。
    manifests = _skill_manifests(install_path) if status == "installed" else []
    install_root = Path(install_path).resolve()
    # 版本基线：此刻 install_path 就是 clone 下来的仓库根，.git 还在里面。
    # 刚 clone 完等于刚跟远端对过账，所以 remote_sha 与 last_checked_at 一起写——
    # 不写的话新导入的技能会显示成"从未检查"，用户会去点一次纯属多余的检查更新。
    installed_sha = _local_sha(Path(install_path)) if status == "installed" else None
    checked_at = datetime.now(timezone.utc) if installed_sha else None

    entries: list[dict] = []
    for manifest in manifests:
        manifest_name, manifest_description = _manifest_metadata(manifest)
        # 没有 YAML frontmatter 的清单（实测三个里有两个如此）退到所在目录名——按约定
        # 那就是技能名。直接退到 repo_name 会让同仓库的多个技能全撞成同一个名字，
        # 于是 (source_url, name) 去重把它们折叠成一条，又变回只收编一个。
        nested = manifest.parent.resolve() != install_root
        fallback = manifest.parent.name if nested else repo_name
        entries.append(
            {
                "name": manifest_name or fallback or repo_name,
                "description": manifest_description,
                # install_path 指向清单所在目录：_read_skill_body 和
                # skill_runtime._repo_root 都从这里出发（后者还会向上找 run.py），
                # 指到具体技能目录才不会让同仓库的技能互相串正文。
                "install_path": str(manifest.parent),
            }
        )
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
        # 清掉被本次成功导入取代的失败占位记录：早先扫不到清单时会按仓库名落一条
        # pending，现在真名字都出来了，那条占位再留着就是 UI 上一个永远"待完成"的
        # 幽灵。只删同源且仍为 pending 的，绝不碰已安装记录。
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
        # data 保持单条形状不变（前端 hooks.ts:1663 按这个形状取值）；多技能仓库的
        # 完整清单放在 skills/count 里，既不破坏既有调用方，也不隐瞒真实数量。
        "data": {**saved[0], "count": len(saved), "skills": saved},
    }


@router.post("/import/local")
async def import_local(
    file: UploadFile = File(...),
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """本地导入 Skill 包。

    zip 包会解压到独立目录（与 GitHub 导入产出目录一致，技能文件方可被引用）；
    非 zip 的单文件则原样落盘。二者 install_path 均指向可用的技能根。
    """
    if not file.filename:
        raise BadRequestError("未接收到文件")
    os.makedirs(SKILLS_DIR, exist_ok=True)
    # 文件名是客户端给的，可能带 ../ 或盘符：先压成纯文件名，再用 safe_join 兜底。
    # 这里尤其危险——install_path 会被 _force_rmtree 清空，越界就等于删仓库外的目录。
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
        # 解压到以包名命名的目录；已存在则先清空，避免残留旧文件。
        # 用 _force_rmtree 而非 ignore_errors：清不掉就直接报错，不能把新包解到脏目录上，
        # 那会得到两个版本混在一起的技能。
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

    本地 sha 每次都重新读磁盘而不是信库里的 commit_sha：这个功能上线前导入的记录
    commit_sha 是 NULL（用户库里两条正是如此），只信库里的值等于要求用户先把所有
    技能重装一遍才能用上检查更新。顺带也能纠正"目录被外部换过"的情况。

    install_paths 传整组：同仓库的多条记录里，只要有一条的路径还能定位到 .git 就够了
    （其余可能已被手工删掉）。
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
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """检查远端是否有新版本。用 git ls-remote 比对 commit，不下载仓库内容。

    只处理 github 来源：本地导入的记录 source_url 是 NULL，没有远端可比。

    **按 source_url 分组，一个仓库只探一次网络。** 一个仓库可以产出多条 Skill 记录
    （顶层一目录一技能是最常见的形态），逐条探测会把 N 条记录打成 N 次往返；本机
    连不通 GitHub 时每次要 21 秒才失败，串行叠加能让这个接口挂上好几分钟。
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
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """更新到远端最新版本：重新 clone 整个仓库并原子换入。

    走 import_from_github 而不是 git pull：那条路已经把 staging → .backup →
    os.replace 跑通了，而 git pull 在 --depth 1 的浅克隆上要先 --unshallow，
    本地若被手工改过还会冲突——把一个已解决的问题换成两个新问题。

    **副作用要如实报出来**：整目录替换意味着同仓库的其它技能记录也一起被重装，
    做不到只换其中一个子目录。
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
    # 先 flush 再 refresh：refresh 是从事务里重读，未 flush 的改动会被它**覆盖回旧值**。
    # 导入内部虽然自己 flush 过，但把这个前提留给被调方等于埋一颗雷。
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



@router.delete("/{skill_id}")
async def delete_skill(
    skill_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    skill = await db.get(Skill, skill_id)
    if not skill:
        raise NotFoundError("Skill 不存在")
    if skill.install_path and os.path.exists(skill.install_path):
        if os.path.isdir(skill.install_path):
            # _force_rmtree：GitHub 导入的目录里带着只读的 .git pack 文件，
            # ignore_errors 会让"已删除"变成谎话——记录没了、文件还在。
            _force_rmtree(skill.install_path)
        else:
            try:
                os.remove(skill.install_path)
            except OSError:
                pass
    await db.delete(skill)
    return {"code": 200, "message": "已删除", "data": {"id": skill_id}}


class BatchDelete(BaseModel):
    ids: list[int]


@router.post("/batch-delete")
async def batch_delete(
    payload: BatchDelete,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """批量删除 Skills。"""
    deleted = []
    for sid in payload.ids:
        skill = await db.get(Skill, sid)
        if skill:
            if skill.install_path and os.path.isdir(skill.install_path):
                _force_rmtree(skill.install_path)
            await db.delete(skill)
            deleted.append(sid)
    return {"code": 200, "message": f"已删除 {len(deleted)} 项", "data": {"ids": deleted}}


# ==================== 产物库 ====================
@router.get("/artifacts")
async def list_artifacts(
    skill_id: int | None = None,
    session_id: int | None = None,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """产物列表，可按技能/会话过滤。含技能名、来源（auto 为 Skill 运行自动生成）。

    `file_exists` 逐行 `os.path.exists`：删除确认框要据此决定还该不该问"源文件一起删吗"
    ——文件本来就不在时问这句是句空话。产物库是人工浏览的小表（一屏几十行），
    这点 stat 开销换的是确认框不说假话。
    """
    stmt = select(SkillArtifact).order_by(SkillArtifact.id.desc())
    if skill_id is not None:
        stmt = stmt.where(SkillArtifact.skill_id == skill_id)
    if session_id is not None:
        stmt = stmt.where(SkillArtifact.session_id == session_id)
    result = await db.execute(stmt)
    arts = result.scalars().all()

    # 批量取技能名
    skill_ids = {a.skill_id for a in arts if a.skill_id}
    skill_map: dict[int, str] = {}
    if skill_ids:
        rows = await db.execute(select(Skill).where(Skill.id.in_(skill_ids)))
        skill_map = {s.id: s.name for s in rows.scalars().all()}

    return {
        "code": 200,
        "message": "success",
        "data": [
            {
                "id": a.id,
                "skill_id": a.skill_id,
                "skill_name": skill_map.get(a.skill_id) if a.skill_id else None,
                "session_id": a.session_id,
                "filename": a.filename,
                "size_bytes": a.size_bytes,
                "content_type": a.content_type,
                "generation_duration_ms": a.generation_duration_ms,
                "file_exists": bool(a.file_path) and os.path.exists(a.file_path),
                "source": (
                    "auto"
                    if a.session_id is not None or a.generation_duration_ms is not None
                    else "upload"
                ),
                "created_at": a.created_at.isoformat() if a.created_at else None,
            }
            for a in arts
        ],
    }


@router.get("/artifacts/{artifact_id}")
async def get_artifact(
    artifact_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """产物详情（含可预览信息）：返回元数据 + 文本类内容的内联文本（供前端预览）。

    - 文本类（text/*、application/json、application/(yml|yaml)、.md/.txt/.py/.js/.csv 等）：
      返回 `content` 字段（UTF-8 文本，截断到 ~256KiB）。
    - 图片类（image/*）：返回 `preview_url`（前端用 <img> 直接渲染，走静态挂载或 download）。
    - 其它二进制：仅返回元数据，前端提示用「下载」查看。
    """
    art = await db.get(SkillArtifact, artifact_id)
    if not art:
        raise NotFoundError("产物不存在")
    if not art.file_path or not os.path.exists(art.file_path):
        raise NotFoundError("产物文件已丢失")

    ct = (art.content_type or "").lower()
    fname = (art.filename or "").lower()
    is_text = (
        ct.startswith("text/")
        or ct in ("application/json", "application/yaml", "application/x-yaml", "application/xml")
        or any(fname.endswith(ext) for ext in (".md", ".txt", ".json", ".yaml", ".yml", ".csv", ".py", ".js", ".ts", ".sh", ".sql", ".xml", ".ini", ".toml", ".env"))
    )
    is_image = ct.startswith("image/")

    resp = {
        "id": art.id,
        "skill_id": art.skill_id,
        "session_id": art.session_id,
        "filename": art.filename,
        "size_bytes": art.size_bytes,
        "content_type": art.content_type,
        "generation_duration_ms": art.generation_duration_ms,
        "readable": is_text or is_image,
    }
    if is_text:
        try:
            with open(art.file_path, "rb") as f:
                raw = f.read(256 * 1024)
            resp["content"] = raw.decode("utf-8", errors="replace")
            resp["truncated"] = art.size_bytes > len(raw)
        except OSError:
            resp["readable"] = False
    if is_image:
        resp["preview_url"] = f"/api/v1/skills/artifacts/{art.id}/download"
    return {"code": 200, "message": "success", "data": resp}


@router.post("/artifacts/upload")
async def upload_artifact(
    file: UploadFile = File(...),
    skill_id: int | None = None,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """上传产物到产物库。"""
    art_dir = os.path.join(settings.UPLOAD_DIR, "artifacts")
    os.makedirs(art_dir, exist_ok=True)
    # 文件名压成纯文件名（防 ../ 穿越）+ 随机前缀（同名上传不再互相覆盖——
    # 覆盖会让两条产物记录指向同一个文件，先上传的那条下载下来是别人的内容）
    display_name = safe_filename(file.filename, fallback="artifact")
    file_path = safe_join(art_dir, f"art_{secrets.token_hex(4)}_{display_name}")
    try:
        raw = await read_upload_limited(
            file, settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
        )
    except UploadTooLargeError as exc:
        raise BadRequestError(
            f"文件超过限制（最大 {settings.MAX_UPLOAD_SIZE_MB}MB）"
        ) from exc
    with open(file_path, "wb") as f:
        f.write(raw)

    art = SkillArtifact(
        skill_id=skill_id,
        filename=display_name,
        file_path=file_path,
        size_bytes=len(raw),
        content_type=file.content_type,
    )
    db.add(art)
    await db.flush()
    await db.refresh(art)
    return {"code": 200, "message": "上传成功", "data": {"id": art.id}}


@router.get("/artifacts/{artifact_id}/download")
async def download_artifact(
    artifact_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """下载产物。"""
    art = await db.get(SkillArtifact, artifact_id)
    if not art:
        raise NotFoundError("产物不存在")
    if not art.file_path or not os.path.exists(art.file_path):
        raise NotFoundError("产物文件已丢失")
    return FileResponse(
        art.file_path,
        filename=art.filename,
        media_type=art.content_type or "application/octet-stream",
    )


@router.delete("/artifacts/{artifact_id}")
async def delete_artifact(
    artifact_id: int,
    delete_file: bool = Query(
        True, description="是否连磁盘上的源文件一起删除；False 只删库里的记录"
    ),
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """删除一条产物记录，`delete_file` 决定磁盘上的源文件是删还是留。

    默认 `True` 是**刻意保持历史行为**（此前无条件删文件）：默认值只兜直接打接口的
    老调用方，前端两个按钮各自显式传值，不靠默认值表达用户的选择。

    返回三个事实位而不是只回一句"已删除"：`file_deleted` / `file_kept` / `file_missing`。
    只回"已删除"时人分不清源文件是被留下了、还是本来就已经不在了——而这两种情况
    下一步动作完全不同（去磁盘上找它 vs 别找了）。
    删文件失败（占用中/权限）也如实回 `file_deleted=False`：记录已经删了，
    谎报成删掉会让磁盘上留一份谁也不知道的孤儿文件。
    """
    art = await db.get(SkillArtifact, artifact_id)
    if not art:
        raise NotFoundError("产物不存在")

    has_file = bool(art.file_path) and os.path.exists(art.file_path)
    file_deleted = False
    if delete_file and has_file:
        try:
            os.remove(art.file_path)
            file_deleted = True
        except OSError:
            # 记录照删（人要的是它从库里消失），但不谎报文件也删了
            pass
    await db.delete(art)

    if file_deleted:
        message = "已删除产物记录与源文件"
    elif not has_file:
        message = "已删除产物记录（源文件此前已不在磁盘上）"
    elif delete_file:
        message = "已删除产物记录，但源文件删除失败（可能被占用或无权限）"
    else:
        message = "已删除产物记录，源文件保留在磁盘上"
    return {
        "code": 200,
        "message": message,
        "data": {
            "id": artifact_id,
            "file_deleted": file_deleted,
            "file_kept": has_file and not file_deleted,
            "file_missing": not has_file,
        },
    }
