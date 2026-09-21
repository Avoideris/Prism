"""Skills 产物库删除：库里的**记录**和磁盘上的**源文件**是两笔账。

用户报障（2026-08-20）：「Skills 产物库点击删除，需要一个提示，是否需要把源文件一起删除」。
此前端点无条件 `os.remove`——人在界面上只被问了「删不删」，源文件是不是跟着走
根本没得选，而这两个选择的后果完全不同（少一行记录 vs 磁盘上的文件永久没了）。

这里锁四件事：
1. `delete_file=False` 时源文件**必须还在**（这是新增能力的全部意义）；
2. `delete_file=True` 时源文件真被删掉；
3. 返回的 `file_deleted / file_kept / file_missing` 是**事实**而不是意图——
   删文件失败时不许谎报成删了，否则磁盘上会留一份谁都不知道的孤儿文件；
4. 默认值仍是 True（老调用方行为不变），前端两个按钮各自显式传值。

直接调端点函数、不起 FastAPI：本用例关心的分支只碰 `db.get` / `db.delete` 两个方法，
一个替身就够，起整个 app 反而把「文件删没删」这件事埋进一堆鉴权/建表噪声里。
"""
from __future__ import annotations

import inspect
import os

import pytest

from app.api.v1.skills import delete_artifact
from app.core.exceptions import NotFoundError
from app.models.ai import SkillArtifact


class _Art:
    """SkillArtifact 的最小替身（端点只读 id / file_path）。"""

    def __init__(self, art_id: int, file_path: str | None):
        self.id = art_id
        self.file_path = file_path


class _FakeDB:
    """只实现端点用到的两个方法；`deleted` 记下这条记录到底有没有被删。"""

    def __init__(self, art: _Art | None):
        self._art = art
        self.deleted: list[object] = []

    async def get(self, model, pk):
        assert model is SkillArtifact
        return self._art if self._art is not None and self._art.id == pk else None

    async def delete(self, obj):
        self.deleted.append(obj)


def _artifact_on_disk(tmp_path, name: str = "report.html") -> _Art:
    path = tmp_path / name
    path.write_text("<html>产物</html>", encoding="utf-8")
    return _Art(7, str(path))


async def test_keeps_source_file_when_not_asked_to_delete_it(tmp_path):
    """`delete_file=False`：记录删掉，源文件**留在磁盘上**。"""
    art = _artifact_on_disk(tmp_path)
    db = _FakeDB(art)

    res = await delete_artifact(7, delete_file=False, _=None, db=db)

    assert db.deleted == [art], "记录没被删"
    assert os.path.exists(art.file_path), "说了不删源文件，文件却没了"
    assert res["data"] == {
        "id": 7,
        "file_deleted": False,
        "file_kept": True,
        "file_missing": False,
    }
    assert "保留" in res["message"], res["message"]


async def test_removes_source_file_when_asked(tmp_path):
    """`delete_file=True`：两份一起消失。"""
    art = _artifact_on_disk(tmp_path)
    db = _FakeDB(art)

    res = await delete_artifact(7, delete_file=True, _=None, db=db)

    assert db.deleted == [art]
    assert not os.path.exists(art.file_path), "源文件还在"
    assert res["data"] == {
        "id": 7,
        "file_deleted": True,
        "file_kept": False,
        "file_missing": False,
    }


async def test_missing_file_is_reported_as_missing_not_as_deleted(tmp_path):
    """文件早就不在了：`file_missing=True`，别把「本来就没有」说成「我删掉了」。

    确认框据此改口——文件不在时不该再问「源文件一起删吗」，那是个假选择。
    """
    art = _Art(7, str(tmp_path / "早被清理过.zip"))
    db = _FakeDB(art)

    res = await delete_artifact(7, delete_file=True, _=None, db=db)

    assert db.deleted == [art]
    assert res["data"]["file_missing"] is True
    assert res["data"]["file_deleted"] is False
    assert res["data"]["file_kept"] is False


async def test_record_still_deleted_when_file_remove_fails(tmp_path, monkeypatch):
    """删文件失败（占用中/无权限）：记录照删，但如实回 `file_deleted=False`。

    反过来（谎报删了）才是真的坏：磁盘上留一份没有任何记录指向的孤儿文件。
    """
    art = _artifact_on_disk(tmp_path)
    db = _FakeDB(art)

    def _boom(_path):
        raise OSError("文件被占用")

    monkeypatch.setattr(os, "remove", _boom)
    res = await delete_artifact(7, delete_file=True, _=None, db=db)

    assert db.deleted == [art], "文件删不掉就连记录也不删，那这条产物永远删不掉"
    assert res["data"]["file_deleted"] is False
    assert res["data"]["file_kept"] is True
    assert "失败" in res["message"], res["message"]


async def test_unknown_artifact_is_404():
    with pytest.raises(NotFoundError):
        await delete_artifact(999, delete_file=False, _=None, db=_FakeDB(None))


def test_delete_file_defaults_to_true_for_old_callers():
    """默认值仍是「连文件一起删」= 历史行为，改默认会静默改变直连接口的老调用方。

    前端不吃这个默认值：两个按钮各自显式传 true/false，人的选择不经过默认值。
    Annotated 写法下签名默认值**就是真值**（不再是 Query 包装），直接断言它。
    """
    default = inspect.signature(delete_artifact).parameters["delete_file"].default
    assert default is True
