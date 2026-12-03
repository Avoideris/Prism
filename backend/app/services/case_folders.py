"""Project-scoped case folder matching and validation."""

import json

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError, NotFoundError
from app.models.project import Project
from app.models.testdesign import CaseFolder


DEFAULT_KEYWORDS = {
    "首页": ["首页", "系统根路径"],
    "登录认证": ["登录", "退出登录"],
    "订单": ["订单", "下单", "退款"],
}


def ambiguous_name(name: str) -> bool:
    title = name.casefold()
    login = any(word in title for word in DEFAULT_KEYWORDS["登录认证"])
    order = any(word in title for word in DEFAULT_KEYWORDS["订单"])
    return login and order


def default_path(name: str) -> tuple[str, ...] | None:
    title = name.casefold()
    if ambiguous_name(name):
        return None
    if any(word in title for word in DEFAULT_KEYWORDS["登录认证"]):
        return ("首页", "登录认证")
    if any(word in title for word in DEFAULT_KEYWORDS["订单"]):
        return ("订单",)
    if any(word in title for word in DEFAULT_KEYWORDS["首页"]):
        return ("首页",)
    return None


async def validate_folder(db: AsyncSession, folder_id: int, project_id: int) -> CaseFolder:
    folder = await db.get(CaseFolder, folder_id)
    if folder is None:
        raise NotFoundError("用例目录不存在")
    if folder.project_id != project_id:
        raise BadRequestError("用例目录不属于当前项目")
    return folder


def descendants(folders: list[CaseFolder], folder_id: int) -> set[int]:
    result = {folder_id}
    while True:
        newer = result | {folder.id for folder in folders if folder.parent_id in result}
        if newer == result:
            return result
        result = newer


def _keywords(folder: CaseFolder) -> list[str]:
    try:
        aliases = json.loads(folder.keywords or "[]")
    except (TypeError, ValueError):
        aliases = []
    return [folder.name, *(x for x in aliases if isinstance(x, str))] if isinstance(aliases, list) else [folder.name]


def _matching_folders(folders: list[CaseFolder], name: str) -> list[CaseFolder]:
    title = name.casefold()
    return [f for f in folders if any(word.casefold() in title for word in _keywords(f) if word.strip())]


def _best_match(folders: list[CaseFolder], name: str) -> CaseFolder | None:
    matched = _matching_folders(folders, name)
    if not matched:
        return None
    by_id = {f.id: f for f in folders}

    def ancestors(folder: CaseFolder) -> set[int]:
        ids = {folder.id}
        while folder.parent_id in by_id and folder.parent_id not in ids:
            folder = by_id[folder.parent_id]
            ids.add(folder.id)
        return ids

    candidates = [f for f in matched if all(other.id in ancestors(f) for other in matched)]
    return candidates[0] if len(candidates) == 1 else None


async def assign_folder(db: AsyncSession, project_id: int, name: str, folder_id: int | None = None, *, hint: str | None = None) -> int | None:
    """Explicit selection wins; 0 requests unclassified; otherwise match or create defaults."""
    if folder_id == 0:
        return None
    if folder_id is not None:
        return (await validate_folder(db, folder_id, project_id)).id

    if ambiguous_name(name):
        return None
    path = default_path(name)
    folders = list((await db.execute(select(CaseFolder).where(CaseFolder.project_id == project_id))).scalars())
    matched = _best_match(folders, name)
    if matched:
        return matched.id
    if _matching_folders(folders, name):
        return None
    if path is None and hint:
        path = default_path(hint)
    if not path:
        return None
    # A project row lock serializes default-folder creation in MySQL.
    project = await db.get(Project, project_id, with_for_update=True)
    if project is None:
        raise NotFoundError("项目不存在")
    folders = list((await db.execute(select(CaseFolder).where(CaseFolder.project_id == project_id))).scalars())
    matched = _best_match(folders, name)
    if matched:
        return matched.id
    if _matching_folders(folders, name):
        return None
    parent_id = None
    for segment in path:
        found = next((f for f in folders if f.parent_id == parent_id and f.name == segment), None)
        if found is None:
            found = CaseFolder(
                project_id=project_id, parent_id=parent_id, name=segment,
                keywords=json.dumps(DEFAULT_KEYWORDS[segment], ensure_ascii=False),
            )
            db.add(found)
            await db.flush()
            folders.append(found)
        parent_id = found.id
    return parent_id
