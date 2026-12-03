"""Skills 路由内部共享件（无路由）：目录/清理助手、prism.skill.json 清单扫描、GitHub 地址解析与镜像、本地/远端 sha 探测、clone 失败归因、zip 安全解压。"""
import io
import os
import re
import shutil
import stat
import struct
import subprocess
import zipfile
from pathlib import Path
from sqlalchemy import func
from app.config import settings
from app.core.exceptions import BadRequestError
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


# 技能清单可能出现的位置，顺序即优先级：仓库根 → skills/ 容器 → 顶层一目录一技能 → 各家 agent 约定的隐藏目录。
# */SKILL.md（顶层一目录一技能）必需：有仓库正是这种布局，只认 skills/*/SKILL.md 会一个都扫不到。
# 大小写两种都列：Windows 不区分、Linux 区分，只写一种会在 Linux 上漏；重复命中交给 seen 去重。
_MANIFEST_PATTERNS = (
    "SKILL.md", "skill.md",
    "skills/*/SKILL.md", "skills/*/skill.md",
    "*/SKILL.md", "*/skill.md",
    "*/*/SKILL.md", "*/*/skill.md",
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


_GITHUB_SOURCE_ERROR = "仅支持 GitHub 官方 HTTPS、SSH 仓库地址或 owner/repo"
_REPO_PATH = r"([A-Za-z0-9-]+)/([A-Za-z0-9_.-]+)"


def _parse_github(url_or_repo: str) -> tuple[str, str]:
    """Validate the source and construct a GitHub repository URL from its path."""
    source = url_or_repo.strip()
    match = re.fullmatch(_REPO_PATH, source)
    prefix = "https://github.com/"
    suffix = ".git"
    if match is None:
        suffix = ""
        match = re.fullmatch(
            r"(?i:https://github\.com)(?::443)?/" + _REPO_PATH
            + r"(?:/(?:tree|blob|raw|commits|issues|pulls|releases)(?:/[^\r\n]*)?)?/?",
            source,
        )
    if match is None:
        prefix = "git@github.com:"
        match = re.fullmatch(
            r"(?:git@(?i:github\.com):|ssh://git@(?i:github\.com)(?::22)?/)" + _REPO_PATH,
            source,
        )
    if match is None:
        raise BadRequestError(_GITHUB_SOURCE_ERROR)
    owner, repo = match.groups()
    name = repo.removesuffix(".git")
    if name in {"", ".", ".."}:
        raise BadRequestError(_GITHUB_SOURCE_ERROR)
    return name, f"{prefix}{owner}/{repo if repo.endswith('.git') else repo + suffix}"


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


# clone 超时：光连接 github.com 就要约 21 秒，给到 120 秒让「网络慢」和「不通」能区分开
_CLONE_TIMEOUT_SECONDS = 120


# ls-remote 只取 ref→sha，不传仓库内容，不沿用 clone 的 120 秒。连不通约 21 秒失败，30 秒能区分「慢」与「不通」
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
    try:
        _, clone_url = _parse_github(clone_url)
    except BadRequestError:
        return None, _GITHUB_SOURCE_ERROR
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
        # 命令成功但没有匹配的 ref：仓库存在、分支不对。必须与网络故障区分，否则用户照"配代理"建议白折腾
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
    # 传输层失败关键词。必须逐字对上 git/curl 的真实措辞（如 "Recv failure: Connection was reset"），否则分类静默失效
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
    # "fatal: unable to access '<url>'" 是 git 传输失败的统一前缀，403/404 也带它，故兜底放最后、等更精确的分支先判
    if "unable to access" in low:
        return f"网络不可达：{detail}。{net_hint}"
    return f"clone 失败（{type(exc).__name__}）：{detail}"


_MAX_SKILL_ZIP_FILES = 2000
_MAX_SKILL_ZIP_ENTRIES = 4096
_MAX_SKILL_ZIP_CENTRAL_DIR_BYTES = 4 * 1024 * 1024
_MAX_SKILL_ZIP_EXPANDED_BYTES = 100 * 1024 * 1024


def _preflight_skill_zip(raw: bytes) -> None:
    """Bound ZIP directory metadata before ZipFile materializes every entry."""
    search_start = max(0, len(raw) - (22 + 65535))
    search_end = len(raw)
    signature = b"PK" + bytes((5, 6))
    end_record = None
    while True:
        pos = raw.rfind(signature, search_start, search_end)
        if pos < 0:
            break
        if pos + 22 <= len(raw):
            record = struct.unpack_from("<4s4H2LH", raw, pos)
            if pos + 22 + record[-1] == len(raw):
                end_record = (pos, record)
                break
        search_end = pos
    if end_record is None:
        raise BadRequestError("无效的 zip 压缩包")

    pos, record = end_record
    (
        _,
        disk,
        directory_disk,
        disk_entries,
        total_entries,
        directory_size,
        directory_offset,
        _,
    ) = record
    if disk or directory_disk or disk_entries != total_entries:
        raise BadRequestError("不支持分卷 zip 压缩包")
    has_zip64_sentinel = 0xFFFF in (disk_entries, total_entries) or 0xFFFFFFFF in (
        directory_size,
        directory_offset,
    )
    if has_zip64_sentinel:
        raise BadRequestError("不支持 ZIP64 压缩包")
    if total_entries > _MAX_SKILL_ZIP_ENTRIES:
        raise BadRequestError(f"压缩包条目数超过限制（最多 {_MAX_SKILL_ZIP_ENTRIES} 个）")
    if directory_size > _MAX_SKILL_ZIP_CENTRAL_DIR_BYTES:
        raise BadRequestError("压缩包中央目录超过 4MB 限制")
    if directory_offset + directory_size > pos:
        raise BadRequestError("无效的 zip 中央目录范围")


def _safe_extract_zip(raw: bytes, dest_dir: str) -> int:
    """Safely extract a bounded ZIP archive and return its file count."""
    _preflight_skill_zip(raw)
    count = 0
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        members = zf.infolist()
        files = [member for member in members if not member.is_dir()]
        if len(files) > _MAX_SKILL_ZIP_FILES:
            raise BadRequestError(
                f"压缩包文件数超过限制（最多 {_MAX_SKILL_ZIP_FILES} 个）"
            )
        if sum(member.file_size for member in files) > _MAX_SKILL_ZIP_EXPANDED_BYTES:
            raise BadRequestError("压缩包解压后超过 100MB 限制")

        dest_abs = os.path.abspath(dest_dir)
        copied = 0
        for member in members:
            target = os.path.abspath(os.path.join(dest_dir, member.filename))
            if target != dest_abs and not target.startswith(dest_abs + os.sep):
                raise BadRequestError(f"压缩包含非法路径：{member.filename}")
            if member.is_dir():
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(member) as src, open(target, "wb") as out:
                while chunk := src.read(1024 * 1024):
                    copied += len(chunk)
                    if copied > _MAX_SKILL_ZIP_EXPANDED_BYTES:
                        raise BadRequestError("压缩包解压后超过 100MB 限制")
                    out.write(chunk)
            count += 1
    return count

