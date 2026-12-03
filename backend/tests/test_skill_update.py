"""Skills 检查更新：版本基线、远端探测、更新动作。

这是 `api/v1/skills.py` 的**第一份 HTTP 层测试**（此前 tests/ 下搜 "/skills" 零命中，
导入、去重、卸载全靠人工点）。

**网络全部打桩，绝不真跑 git。** 本机连不通 github.com，实测 ls-remote 要 21 秒才失败，
真跑会让这份测试变成一个每次 21×N 秒的定时炸弹。
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  注册全部模型，否则建表时 FK 找不到目标表
from app.api.v1 import skills as mod
from app.core.exceptions import BadRequestError, NotFoundError
from app.database import Base
from app.models.ai import Skill


@pytest_asyncio.fixture
async def db(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'skills.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session
    await engine.dispose()


@pytest.fixture
def skills_root(tmp_path, monkeypatch):
    """把 SKILLS_DIR 挪进 tmp。

    _git_root 拿它当边界，不挪的话测试造的目录会被判在 uploads/skills 之外而直接返回 None。
    """
    root = tmp_path / "uploads" / "skills"
    root.mkdir(parents=True)
    monkeypatch.setattr(mod._shared, "SKILLS_DIR", str(root))
    monkeypatch.setattr(mod.market, "SKILLS_DIR", str(root))
    return root


def _repo(skills_root: Path, name: str, *, nested: str | None = None) -> str:
    """造一个"带 .git 的仓库"，返回该登记进 install_path 的路径。

    nested 非空时模拟库里真实存在的第二种形态：install_path 指向仓库下的子目录，
    .git 在它的上一级。
    """
    repo = skills_root / name
    (repo / ".git").mkdir(parents=True)
    if nested:
        leaf = repo / nested
        leaf.mkdir()
        return str(leaf)
    return str(repo)


# ---------------------------------------------------------------- _git_root
def test_git_root_finds_the_repo_in_both_shapes(skills_root):
    """库里两种形态都真实存在，缺一个都会让检查更新对一半记录失效。"""
    flat = _repo(skills_root, "fund-guy-skill")
    nested = _repo(skills_root, "skills", nested="github-web-testcase-generator")

    assert mod._git_root(flat) == (skills_root / "fund-guy-skill").resolve()
    assert mod._git_root(nested) == (skills_root / "skills").resolve()


def test_git_root_refuses_paths_outside_the_skills_dir(tmp_path, skills_root):
    """install_path 是库里的字符串，不设边界等于让数据决定去哪个目录跑 git。"""
    outsider = tmp_path / "elsewhere"
    (outsider / ".git").mkdir(parents=True)
    assert mod._git_root(str(outsider)) is None


def test_git_root_handles_absent_and_gitless_paths(skills_root):
    plain = skills_root / "no-git"
    plain.mkdir()
    assert mod._git_root(None) is None
    assert mod._git_root("") is None
    assert mod._git_root(str(plain)) is None
    assert mod._git_root(str(skills_root / "does-not-exist")) is None


# ---------------------------------------------------------------- _remote_sha
def test_remote_sha_parses_the_ls_remote_output(monkeypatch):
    class _Done:
        stdout = b"a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0\trefs/heads/main\n"

    monkeypatch.setattr(mod._shared.subprocess, "run", lambda *a, **k: _Done())
    sha, err = mod._remote_sha("https://github.com/o/r")
    assert sha == "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0"
    assert err is None


def test_remote_sha_failure_reason_is_chinese(monkeypatch):
    """同一个网络故障在导入和检查更新两个入口必须给同一套说法。

    所以 _remote_sha 走 _classify_clone_failure，而不是自己拼 git 的英文 stderr。
    """
    def _boom(*a, **k):
        raise subprocess.CalledProcessError(
            128, "git", stderr=b"fatal: unable to access ... Failed to connect to github.com port 443"
        )

    monkeypatch.setattr(mod._shared.subprocess, "run", _boom)
    sha, err = mod._remote_sha("https://github.com/o/r")
    assert sha is None
    assert "GitHub" in err and "镜像" in err, err


def test_empty_ls_remote_output_is_not_reported_as_a_network_problem(monkeypatch):
    """命令成功但没有匹配的 ref = 分支不对，照着"配代理"的建议去折腾是白费。"""
    class _Done:
        stdout = b""

    monkeypatch.setattr(mod._shared.subprocess, "run", lambda *a, **k: _Done())
    sha, err = mod._remote_sha("https://github.com/o/r", ref="nope")
    assert sha is None
    assert "nope" in err and "引用" in err, err


# ---------------------------------------------------------------- check-updates
def _stub_network(monkeypatch, remote_by_url: dict[str, str], calls: list[str]):
    """把远端探测打桩，并记录每个 URL 被探了几次。"""
    def fake(url: str, ref: str = "HEAD"):
        calls.append(url)
        sha = remote_by_url.get(url)
        return (sha, None) if sha else (None, "打桩的失败原因")

    monkeypatch.setattr(mod.market, "_remote_sha", fake)


def _stub_local(monkeypatch, sha: str | None):
    monkeypatch.setattr(mod.market, "_local_sha", lambda root: sha)


@pytest.mark.asyncio
async def test_one_repo_is_probed_once_no_matter_how_many_skills(db, skills_root, monkeypatch):
    """一个仓库可以产出多条 Skill 记录（顶层一目录一技能）。

    逐条探测会把 N 条记录打成 N 次网络往返；本机连不通 GitHub 时每次 21 秒，
    串行叠加能让这个接口挂上好几分钟。
    """
    url = "https://github.com/o/multi"
    base = _repo(skills_root, "multi")
    db.add_all(
        [
            Skill(name=f"skill-{i}", source="github", source_url=url, install_path=base,
                  commit_sha="old" + "0" * 37)
            for i in range(3)
        ]
    )
    await db.commit()

    calls: list[str] = []
    _stub_network(monkeypatch, {url: "new" + "0" * 37}, calls)
    _stub_local(monkeypatch, "old" + "0" * 37)

    res = await mod.check_updates(None, None, db)
    await db.commit()

    assert calls == [url], f"同一仓库被探了 {len(calls)} 次"
    data = res["data"]
    assert data["repos"] == 1
    assert data["checked"] == 3
    assert data["outdated"] == 3
    assert all(i["update_available"] for i in data["items"])


@pytest.mark.asyncio
async def test_local_skills_are_never_probed(db, skills_root, monkeypatch):
    """本地导入的 source_url 是 NULL，没有远端可比 —— 不该为它打一次网络。"""
    db.add(Skill(name="local-one", source="local", source_url=None, install_path=None))
    await db.commit()

    calls: list[str] = []
    _stub_network(monkeypatch, {}, calls)

    res = await mod.check_updates(None, None, db)
    assert calls == []
    assert res["data"] == {
        "checked": 0, "repos": 0, "outdated": 0, "failed": 0, "items": []
    }


@pytest.mark.asyncio
async def test_same_sha_means_up_to_date(db, skills_root, monkeypatch):
    url = "https://github.com/o/same"
    sha = "c" * 40
    db.add(Skill(name="s", source="github", source_url=url,
                 install_path=_repo(skills_root, "same"), commit_sha=sha))
    await db.commit()

    _stub_network(monkeypatch, {url: sha}, [])
    _stub_local(monkeypatch, sha)

    res = await mod.check_updates(None, None, db)
    await db.commit()

    item = res["data"]["items"][0]
    assert item["update_available"] is False
    assert res["data"]["outdated"] == 0
    assert item["checked_at"], "检查时间没落库，UI 会一直显示「从未检查」"


@pytest.mark.asyncio
async def test_one_failing_repo_does_not_sink_the_batch(db, skills_root, monkeypatch):
    """本机网络时好时坏，一个仓库探不通不该让另一个的结果也拿不到。"""
    ok_url = "https://github.com/o/ok"
    bad_url = "https://github.com/o/bad"
    db.add_all(
        [
            Skill(name="ok", source="github", source_url=ok_url,
                  install_path=_repo(skills_root, "ok"), commit_sha="a" * 40),
            Skill(name="bad", source="github", source_url=bad_url,
                  install_path=_repo(skills_root, "bad"), commit_sha="b" * 40),
        ]
    )
    await db.commit()

    _stub_network(monkeypatch, {ok_url: "z" * 40}, [])
    _stub_local(monkeypatch, "a" * 40)

    res = await mod.check_updates(None, None, db)
    await db.commit()

    by_name = {i["name"]: i for i in res["data"]["items"]}
    assert by_name["ok"]["error"] is None
    assert by_name["ok"]["update_available"] is True
    assert by_name["bad"]["error"] == "打桩的失败原因"
    assert by_name["bad"]["update_available"] is False, "探不到远端不能算「有新版本」"
    assert res["data"]["failed"] == 1


@pytest.mark.asyncio
async def test_failed_probe_keeps_the_previous_result(db, skills_root, monkeypatch):
    """探测失败要保留上一次的结果，不能把已知信息擦成 NULL。"""
    url = "https://github.com/o/keep"
    db.add(Skill(name="keep", source="github", source_url=url,
                 install_path=_repo(skills_root, "keep"),
                 commit_sha="a" * 40, remote_sha="z" * 40))
    await db.commit()

    _stub_network(monkeypatch, {}, [])  # 全部失败
    _stub_local(monkeypatch, "a" * 40)

    await mod.check_updates(None, None, db)
    await db.commit()

    row = (await db.execute(select(Skill))).scalars().one()
    assert row.remote_sha == "z" * 40, "上一次探到的远端 sha 被擦掉了"


@pytest.mark.asyncio
async def test_missing_git_dir_says_reinstall_not_network(db, skills_root, monkeypatch):
    """没有 .git 时本地版本读不出来。这不是网络问题，别给"配代理"的建议。"""
    url = "https://github.com/o/nogit"
    plain = skills_root / "nogit"
    plain.mkdir()
    db.add(Skill(name="nogit", source="github", source_url=url, install_path=str(plain)))
    await db.commit()

    _stub_network(monkeypatch, {url: "n" * 40}, [])

    res = await mod.check_updates(None, None, db)
    await db.commit()

    item = res["data"]["items"][0]
    assert item["local_sha"] is None
    assert item["remote_sha"] == "n" * 40, "远端探到了就该记下来"
    assert "重装" in item["error"], item["error"]
    assert item["update_available"] is False, "本地版本未知时不能声称有新版本"


@pytest.mark.asyncio
async def test_local_sha_is_reread_from_disk_not_trusted_from_the_db(db, skills_root, monkeypatch):
    """本功能上线前导入的记录 commit_sha 是 NULL。

    只信库里的值等于要求用户先把所有技能重装一遍才能用上检查更新。
    """
    url = "https://github.com/o/legacy"
    db.add(Skill(name="legacy", source="github", source_url=url,
                 install_path=_repo(skills_root, "legacy"), commit_sha=None))
    await db.commit()

    _stub_network(monkeypatch, {url: "r" * 40}, [])
    _stub_local(monkeypatch, "l" * 40)

    res = await mod.check_updates(None, None, db)
    await db.commit()

    row = (await db.execute(select(Skill))).scalars().one()
    assert row.commit_sha == "l" * 40, "磁盘上的 sha 没被补进库"
    assert res["data"]["items"][0]["update_available"] is True


@pytest.mark.asyncio
async def test_skill_ids_narrows_the_check(db, skills_root, monkeypatch):
    a_url, b_url = "https://github.com/o/a", "https://github.com/o/b"
    a = Skill(name="a", source="github", source_url=a_url,
              install_path=_repo(skills_root, "a"), commit_sha="a" * 40)
    b = Skill(name="b", source="github", source_url=b_url,
              install_path=_repo(skills_root, "b"), commit_sha="b" * 40)
    db.add_all([a, b])
    await db.commit()

    calls: list[str] = []
    _stub_network(monkeypatch, {a_url: "a" * 40, b_url: "b" * 40}, calls)
    _stub_local(monkeypatch, "a" * 40)

    await mod.check_updates(mod.CheckUpdatesRequest(skill_ids=[a.id]), None, db)
    assert calls == [a_url]


# ---------------------------------------------------------------- update
@pytest.mark.asyncio
async def test_update_reports_from_to_and_collateral_reinstalls(db, skills_root, monkeypatch):
    """更新一个仓库会连带重装同仓库的其它技能（整目录替换），必须如实报出来。"""
    url = "https://github.com/o/multi"
    base = _repo(skills_root, "multi")
    target = Skill(name="one", source="github", source_url=url, install_path=base,
                   commit_sha="old" + "0" * 37)
    other = Skill(name="two", source="github", source_url=url, install_path=base,
                  commit_sha="old" + "0" * 37)
    db.add_all([target, other])
    await db.commit()

    async def fake_import(payload, user, session):
        # 模拟导入把整组的 sha 推进到新版本
        for s in (await session.execute(select(Skill))).scalars().all():
            s.commit_sha = "new" + "0" * 37
        return {"message": "已导入"}

    monkeypatch.setattr(mod.market, "import_from_github", fake_import)

    res = await mod.update_skill(target.id, None, db)
    data = res["data"]
    assert data["from"] == "old" + "0" * 37
    assert data["to"] == "new" + "0" * 37
    assert data["updated"] is True
    assert data["also_reinstalled"] == ["two"]


@pytest.mark.asyncio
async def test_update_refuses_local_skills(db):
    db.add(Skill(name="local", source="local", source_url=None))
    await db.commit()
    row = (await db.execute(select(Skill))).scalars().one()

    with pytest.raises(BadRequestError):
        await mod.update_skill(row.id, None, db)


@pytest.mark.asyncio
async def test_update_missing_skill_404s(db):
    with pytest.raises(NotFoundError):
        await mod.update_skill(4242, None, db)
