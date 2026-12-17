"""Read-only cc-switch import API and compatibility parsers."""
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.core.exceptions import BadRequestError
from app.database import get_db
from app.models.ai import LLMConfig
from app.models.system import User
from app.services.llm_credentials import store_api_key
from .llm_configs import (
    _CCS_APP_TYPES, _clean_user_agent, _creator_name, _mask_key,
    _parse_ccswitch_json, _parse_ccswitch_rows, _to_llm_out, _validated_remote_base,
)

router = APIRouter()

# ==================== cc-switch 导入 ====================
# cc-switch 是本机的 Claude Code 供应商切换器；这里只读它的库、绝不写（它正在运行，写会抢同一个 SQLite）。
_CCSWITCH_SUFFIXES = {".db", ".sqlite", ".sqlite3", ".json"}
_CCSWITCH_DEFAULTS = (
    Path.home() / ".cc-switch" / "cc-switch.db",
    Path.home() / ".cc-switch" / "config.json",
)
_CCSWITCH_MAX_JSON_BYTES = 4 * 1024 * 1024
# providers 全表列在不同版本间增删过，只取用得上的这几列并逐列判存在，避免随对方升级失效
_CCSWITCH_WANTED_COLS = (
    "id",
    "app_type",
    "name",
    "settings_config",
    "meta",
    "in_failover_queue",
    "sort_index",
)


def _ccswitch_path(raw: str) -> Path:
    """把用户给的路径收敛成"可以打开的那一个文件"，越界一律拒。

    这个入参是**服务端本地文件路径**，不校验的话端点就成了任意文件读取 oracle：
    `path=C:/Users/x/.ssh/id_rsa` 被当 SQLite 打开后，报错文本本身就能区分
    "文件不存在"和"文件存在但不是数据库"，等于一个存在性探针。三道闸：
      1. 后缀白名单——只有 SQLite 与 JSON 两种形态能被解析，别的连打开都不必；
      2. 必须是真实存在的**文件**（挡目录、挡 Windows 设备名）；
      3. 绝对化之后必须仍在当前用户主目录内——cc-switch 的数据只可能在那儿。
    第 3 条在 `resolve()` 之后判，所以"主目录里塞一个指向 C:\\Windows 的符号链接"也不行。
    """
    value = (raw or "").strip()
    if not value:
        for candidate in _CCSWITCH_DEFAULTS:
            if candidate.is_file():
                return candidate
        raise BadRequestError(
            f"没找到 cc-switch 的数据文件（默认位置：{_CCSWITCH_DEFAULTS[0]}），请手填路径"
        )
    try:
        path = Path(os.path.expandvars(os.path.expanduser(value))).resolve()
        home = Path.home().resolve()
    except (OSError, ValueError, RuntimeError) as exc:
        raise BadRequestError(f"路径无法解析：{exc}")
    if path.suffix.lower() not in _CCSWITCH_SUFFIXES:
        allowed = "/".join(sorted(_CCSWITCH_SUFFIXES))
        raise BadRequestError(f"只支持读取 {allowed} 文件，收到的是「{path.suffix or '无后缀'}」")
    if path == home or home not in path.parents:
        raise BadRequestError(f"只允许读取当前用户主目录（{home}）下的文件")
    if not path.is_file():
        raise BadRequestError(f"文件不存在或不是普通文件：{path}")
    return path


def _query_ccswitch(conn: sqlite3.Connection) -> tuple[list[dict], list[dict]]:
    """从已打开的连接里取出 (providers 行集, proxy_config 行集)。"""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(providers)").fetchall()]
    if not cols:
        raise BadRequestError("这个 SQLite 文件里没有 providers 表，不像是 cc-switch 的数据库")
    picked = [c for c in _CCSWITCH_WANTED_COLS if c in cols]
    if "app_type" not in picked or "settings_config" not in picked:
        raise BadRequestError("providers 表缺少 app_type / settings_config 列，cc-switch 版本不兼容")
    rows = [
        dict(zip(picked, r))
        for r in conn.execute(f"SELECT {', '.join(picked)} FROM providers").fetchall()
    ]

    # proxy_config 是"金额与故障转移底座"那一半的依据，缺表不算错（老版本没有）
    proxy_cols = [r[1] for r in conn.execute("PRAGMA table_info(proxy_config)").fetchall()]
    proxies: list[dict] = []
    if proxy_cols:
        proxies = [
            dict(zip(proxy_cols, r))
            for r in conn.execute(f"SELECT {', '.join(proxy_cols)} FROM proxy_config").fetchall()
        ]
    return rows, proxies


def _read_ccswitch_db(path: Path) -> tuple[list[dict], list[dict]]:
    """只读打开 cc-switch 的库并取出需要的两张表。全程不写它一个字节。

    先试 `?mode=ro`。WAL 模式的库在只读模式下仍需要能写 `-shm`，cc-switch 正在运行时
    这一步会抛 OperationalError；此时把 db 连同 `-wal`/`-shm` 复制到临时目录再读。
    复制是纯读操作，比 `immutable=1` 安全——后者会无视 WAL 直接读主库文件，
    刚在 cc-switch 里改的配置有可能还只在 WAL 里，读出来是**过期数据**且毫无提示。
    """
    first_error: Exception | None = None
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as conn:
            return _query_ccswitch(conn)
    except sqlite3.Error as exc:
        first_error = exc  # 必须转存：except 块结束时 as 绑定的名字会被解绑

    with tempfile.TemporaryDirectory(prefix="prism-ccswitch-") as tmp:
        snapshot = Path(tmp) / path.name
        try:
            shutil.copy2(path, snapshot)
            for side in ("-wal", "-shm"):
                origin = path.with_name(path.name + side)
                if origin.is_file():
                    shutil.copy2(origin, snapshot.with_name(snapshot.name + side))
            with closing(sqlite3.connect(f"{snapshot.as_uri()}?mode=ro", uri=True)) as conn:
                return _query_ccswitch(conn)
        except (OSError, sqlite3.Error) as exc:
            raise BadRequestError(
                f"无法读取 cc-switch 数据库（直接只读打开失败：{first_error}；"
                f"复制快照后重试也失败：{exc}）"
            )


def _ccswitch_proxy_view(proxies: list[dict]) -> dict:
    """把 proxy_config 收敛成一条"能不能拿它当底座"的判断。

    只看 app_type=claude 那行：Prism 走的是 Anthropic Messages 形态，codex/gemini
    那几行的监听端口虽然相同，但代理内部是按 app_type 分流上游的。

    `enabled` 与 `proxy_enabled` 是两个开关，必须都看：实测这台机器上
    `proxy_enabled=1` 而 `enabled=0`——只看前者会得出"代理是开的"这个错结论，
    然后用户加完配置一发就是 connect refused，排查方向完全被带偏。
    """
    row = next((p for p in proxies if (p.get("app_type") or "") == "claude"), None)
    if not row:
        return {"available": False, "reason": "cc-switch 库里没有 claude 的 proxy_config 行"}
    host = (row.get("listen_address") or "127.0.0.1").strip() or "127.0.0.1"
    port = row.get("listen_port") or 15721
    running = bool(row.get("enabled")) and bool(row.get("proxy_enabled"))
    return {
        "available": True,
        "base_url": f"http://{host}:{port}",
        "enabled": bool(row.get("enabled")),
        "app_enabled": bool(row.get("proxy_enabled")),
        "auto_failover": bool(row.get("auto_failover_enabled")),
        "running": running,
        "reason": (
            ""
            if running
            else "cc-switch 里的代理开关当前是关的（proxy_config.enabled=0），"
            "现在导进来这条配置一调用就是 connect refused —— 请先在 cc-switch 里打开代理"
        ),
    }


class CCSwitchImportIn(BaseModel):
    source: str = "db"  # "db" = 读 cc-switch.db；"json" = 老版 config.json（或直接贴内容）
    path: str = ""  # 留空按默认位置探测（~/.cc-switch/）
    content: str = ""  # source="json" 时可直接贴内容，不落盘、不读文件
    app_types: list[str] | None = None  # 默认只扫 claude + openclaw
    dry_run: bool = True  # 默认只预览：Key 会被复制进 Prism 库，这一步必须让用户先看清
    selected: list[str] = []  # 真正要导的 ref 清单（dry_run=False 时必填）
    include_proxy: bool = False  # 额外加一条「cc-switch 本地代理」配置
    on_conflict: str = "skip"  # "skip" 跳过已导入过的；"update" 用 cc-switch 的值覆盖


def _ccswitch_name(base: str, taken: set[str]) -> str:
    """重名时加后缀。cc-switch 的备注名（"官方"、"备用"）与 Prism 里已有的很容易撞。"""
    name = base if base not in taken else f"{base}（cc-switch）"
    n = 2
    while name in taken:
        name = f"{base}（cc-switch {n}）"
        n += 1
    taken.add(name)
    return name


@router.post("/llm-configs/import/cc-switch")
async def import_llm_configs_from_ccswitch(
    data: CCSwitchImportIn,
    _: User = Depends(require_permission("llm:manage")),
    db: AsyncSession = Depends(get_db),
):
    """从本机 cc-switch 导入 Anthropic 中转配置（§3.1）。

    两段式：`dry_run=True`（默认）只回预览清单，`dry_run=False` + `selected` 才落库。
    分两段不是为了好看——落库意味着把 cc-switch 里的 API Key 复制进 Prism 的
    `llm_configs.api_key`，这是一次不可逆的凭据扩散，必须让用户先看清导的是哪几条；
    落库时由凭证服务统一加密，响应只返回掩码。

    预览与落库结果里的 Key 一律只有掩码（`key_masked`），任何分支都不回显明文。
    """
    if data.source not in {"db", "json"}:
        raise BadRequestError("source 只能是 db 或 json")
    if data.on_conflict not in {"skip", "update"}:
        raise BadRequestError("on_conflict 只能是 skip 或 update")

    app_types = [t for t in (data.app_types or list(_CCS_APP_TYPES)) if t.strip()]
    if not app_types:
        raise BadRequestError("app_types 不能为空")

    # ---- 取源数据 ----
    proxies: list[dict] = []
    if data.content.strip():
        if len(data.content.encode("utf-8")) > _CCSWITCH_MAX_JSON_BYTES:
            raise BadRequestError("粘贴的内容过大（上限 4MB）")
        rows = _parse_ccswitch_json(data.content)
        source_label = "（粘贴的 JSON 内容）"
    else:
        path = _ccswitch_path(data.path)
        source_label = str(path)
        if path.suffix.lower() == ".json":
            try:
                rows = _parse_ccswitch_json(path.read_text(encoding="utf-8"))
            except OSError as exc:
                raise BadRequestError(f"读取失败：{exc}")
            except UnicodeDecodeError:
                raise BadRequestError("文件不是 UTF-8 文本，可能选错了文件")
        else:
            rows, proxies = _read_ccswitch_db(path)

    items = _parse_ccswitch_rows(rows, app_types)

    # 被 app_types 收窄掉的条目按类型报个数，避免用户以为平台没读全
    skipped_app_types: dict[str, int] = {}
    for row in rows:
        app_type = (row.get("app_type") or "").strip() or "未知"
        if app_type not in app_types:
            skipped_app_types[app_type] = skipped_app_types.get(app_type, 0) + 1

    # ---- 与库里已有配置比对 ----
    existing = list((await db.execute(select(LLMConfig))).scalars().all())
    by_ref = {c.source_ref: c for c in existing if c.source_ref}
    by_shape = {
        ((c.base_url or "").rstrip("/").lower(), (c.model or "").strip()): c
        for c in existing
    }
    taken_names = {c.name for c in existing}

    out: list[dict] = []
    to_create: list[dict] = []
    to_update: list[tuple[LLMConfig, dict]] = []
    want = set(data.selected)

    for item in items:
        status = "needs_review"
        note = item["reason"]
        hit: LLMConfig | None = None

        if item["importable"]:
            # 地址校验放这里而非解析层：解析层是纯函数不管传输策略，scheme 不对的地址必然调不通
            try:
                _validated_remote_base(item["base_url"])
            except BadRequestError as exc:
                item["importable"] = False
                note = f"{exc.message}（cc-switch 里填的是「{item['base_url']}」）"

        if item["importable"]:
            hit = by_ref.get(item["ref"]) or by_shape.get(
                (item["base_url"].rstrip("/").lower(), item["model"])
            )
            if hit is None:
                status = "new"
            else:
                status = "exists"
                note = (
                    f"Prism 里已有同来源/同地址+模型的配置「{hit.name}」（#{hit.id}）"
                    + ("，将按 cc-switch 的值覆盖" if data.on_conflict == "update" else "，跳过")
                )

        row_out = {
            "ref": item["ref"],
            "app_type": item["app_type"],
            "name": item["name"],
            "provider": item["provider"],
            "model": item["model"],
            "base_url": item["base_url"],
            "key_masked": _mask_key(item["api_key"]),
            "user_agent": item["user_agent"],
            "priority": item["priority"],
            "in_failover_queue": item["in_failover_queue"],
            "status": status,
            "existing_id": hit.id if hit else None,
            "reason": note,
        }
        out.append(row_out)

        if data.dry_run or item["ref"] not in want:
            continue
        if status == "new":
            to_create.append(item)
        elif status == "exists" and data.on_conflict == "update" and hit is not None:
            to_update.append((hit, item))

    proxy = _ccswitch_proxy_view(proxies)
    counts = {
        "total": len(out),
        "new": sum(1 for r in out if r["status"] == "new"),
        "exists": sum(1 for r in out if r["status"] == "exists"),
        "needs_review": sum(1 for r in out if r["status"] == "needs_review"),
        "imported": 0,
        "updated": 0,
    }

    if data.dry_run:
        return {
            "code": 200,
            "message": f"预览：可导入 {counts['new']} 条，已存在 {counts['exists']} 条，"
            f"需处理 {counts['needs_review']} 条",
            "data": {
                "dry_run": True,
                "source": source_label,
                "app_types": app_types,
                "items": out,
                "counts": counts,
                "proxy": proxy,
                "skipped_app_types": skipped_app_types,
            },
        }

    # ---- 落库 ----
    if not want and not data.include_proxy:
        raise BadRequestError("selected 为空：请勾选要导入的条目")

    created_ids: list[int] = []
    for item in to_create:
        cfg = LLMConfig(
            name=_ccswitch_name(item["name"], taken_names),
            provider=item["provider"],
            model=item["model"],
            api_key=store_api_key(item["api_key"]),
            base_url=item["base_url"],
            user_agent=_clean_user_agent(item["user_agent"]),
            enabled=True,
            is_default=False,  # 导入不抢默认项：默认用哪个模型是用户的选择，不是导入的副作用
            priority=item["priority"],
            source="cc-switch",
            source_ref=item["ref"],
        )
        db.add(cfg)
        await db.flush()
        created_ids.append(cfg.id)
    counts["imported"] = len(created_ids)

    for cfg, item in to_update:
        cfg.model = item["model"]
        cfg.base_url = item["base_url"]
        cfg.api_key = store_api_key(item["api_key"])
        cfg.user_agent = _clean_user_agent(item["user_agent"])
        cfg.priority = item["priority"]
        cfg.source = "cc-switch"
        cfg.source_ref = item["ref"]
    counts["updated"] = len(to_update)

    proxy_out: dict | None = None
    if data.include_proxy:
        if not proxy.get("available"):
            raise BadRequestError(f"读不到 cc-switch 的代理配置：{proxy.get('reason')}")
        proxy_ref = "proxy@claude"
        cfg = by_ref.get(proxy_ref)
        if cfg is None:
            cfg = LLMConfig(
                name=_ccswitch_name("cc-switch 本地代理", taken_names),
                provider="ccswitch_proxy",
                model="claude-opus-5",  # 上游模型名由代理转发，用户可在配置页改
                api_key="",  # 代理自己注入上游凭据；requires_key=False 所以不算"没配好"
                base_url=proxy["base_url"],
                user_agent=None,
                enabled=True,
                is_default=False,
                priority=150,  # 排在手工配置（100）之后、导入项（200+）之前
                source="cc-switch",
                source_ref=proxy_ref,
            )
            db.add(cfg)
            await db.flush()
        else:
            cfg.base_url = proxy["base_url"]
        proxy_out = {**_to_llm_out(cfg, creator_name=await _creator_name(db, cfg.created_by)), "proxy_running": proxy["running"], "hint": proxy["reason"]}

    await db.commit()

    msg = f"已导入 {counts['imported']} 条"
    if counts["updated"]:
        msg += f"，覆盖更新 {counts['updated']} 条"
    if proxy_out:
        msg += "，并添加了 cc-switch 本地代理配置"
        if not proxy["running"]:
            msg += "（注意：cc-switch 里的代理开关当前是关的，需先打开才能调用）"
    return {
        "code": 200,
        "message": msg,
        "data": {
            "dry_run": False,
            "source": source_label,
            "items": out,
            "counts": counts,
            "created_ids": created_ids,
            "proxy": proxy,
            "proxy_config": proxy_out,
            "skipped_app_types": skipped_app_types,
        },
    }
