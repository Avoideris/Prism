"""技能运行契约（prism.skill.json）的解析与执行。

以前这一层是**写死的基金契约**：正则 `^[0-9]{6}$`、入口写死 `run.py`、参数写死
`[code, --no-browser]`、产物写死 `assets/fund-<code>.html`。基线（§3.8「支持按业务输入
启动对应技能」）要的是任意技能都能按自己的业务输入启动，基金只是举例，所以这里的测试
用的是一个**跟基金无关**的技能：只有它能过，才说明契约真的是通用的。

同时钉两条"静默"防线：
* 契约非法/输入不符时必须回一句能读的原因，不能什么都不发生；
* 声明的脚本与产物路径都必须落在技能目录内（`..` 逃逸要被拒）。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config import settings
from app.models.ai import Skill, SkillArtifact
from app.services.skill_runtime import (
    can_execute,
    execute_skill,
    load_contract,
    resolve_skill_run,
)


class _FakeDB:
    """够用的 db 替身：execute_skill 只用 get/add/flush，resolve_skill_run 只用 execute。"""

    def __init__(self, *skills: Skill):
        self.skills = list(skills)
        self.added: list = []

    async def get(self, model, item_id):
        if model is not Skill:
            return None
        return next((s for s in self.skills if s.id == item_id), None)

    def add(self, item):
        self.added.append(item)

    async def flush(self):
        return None



    async def scalar(self, _stmt):
        return None
    async def execute(self, _stmt):
        skills = self.skills

        class _Rows:
            def scalars(self):
                return self

            def all(self):
                return skills

        return _Rows()


def _make_skill(tmp_path: Path, monkeypatch, manifest: dict | str | None, *, script_body: str) -> Skill:
    """造一个"接口用例导出"技能：入口不叫 run.py、输入是用例编号、产物是 .json。"""
    root = tmp_path / "uploads" / "skills" / "case-exporter"
    root.mkdir(parents=True)
    (root / "export.py").write_text(script_body, encoding="utf-8")
    if manifest is not None:
        body = manifest if isinstance(manifest, str) else json.dumps(manifest, ensure_ascii=False)
        (root / "prism.skill.json").write_text(body, encoding="utf-8")
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path / "uploads"))
    return Skill(
        id=3,
        name="case-exporter",
        source="github",
        install_path=str(root),
        status="installed",
    )


_EXPORT_SCRIPT = (
    "import json, sys\n"
    "from pathlib import Path\n"
    "case = sys.argv[1]\n"
    "assert sys.argv[2] == '--format=json', sys.argv\n"
    "out = Path('out') / f'case-{case}.json'\n"
    "out.parent.mkdir(exist_ok=True)\n"
    "out.write_text(json.dumps({'case': case}), encoding='utf-8')\n"
    "print(f'已导出 {case}')\n"
)

_MANIFEST = {
    "script": "export.py",
    "args": ["{input}", "--format=json"],
    "input": {"pattern": r"^TC-\d{4}$", "hint": "形如 TC-0001 的用例编号"},
    "artifacts": ["out/case-{input}.json"],
    "timeout_seconds": 120,
}


def test_manifest_declares_entrypoint_input_and_artifacts(tmp_path, monkeypatch):
    skill = _make_skill(tmp_path, monkeypatch, _MANIFEST, script_body=_EXPORT_SCRIPT)
    contract, reason = load_contract(skill)
    assert reason == ""
    assert contract is not None
    assert contract.source == "manifest"
    assert contract.script.name == "export.py"  # 不再写死 run.py
    assert contract.timeout_seconds == 120
    # 输入形态由技能自己声明：六位数字对这个技能来说是**不合法**的
    assert can_execute(skill, "TC-0042")
    assert not can_execute(skill, "163417")
    assert not can_execute(skill, "TC-0042; whoami")


@pytest.mark.asyncio
async def test_execute_runs_declared_script_and_persists_declared_artifact(tmp_path, monkeypatch):
    skill = _make_skill(tmp_path, monkeypatch, _MANIFEST, script_body=_EXPORT_SCRIPT)
    db = _FakeDB(skill)
    output = [line async for line in execute_skill(db, 3, "TC-0042", 5)]

    artifacts = [item for item in db.added if isinstance(item, SkillArtifact)]
    assert artifacts and artifacts[0].filename == "case-TC-0042.json"
    assert json.loads(Path(artifacts[0].file_path).read_text(encoding="utf-8")) == {
        "case": "TC-0042"
    }
    assert any("已导出 TC-0042" in line for line in output)
    assert any("报告已生成" in line for line in output)


@pytest.mark.asyncio
async def test_mismatched_input_says_why_instead_of_going_silent(tmp_path, monkeypatch):
    """引用了技能但输入不符：必须明说需要什么，否则用户只看到"技能没生效"。"""
    skill = _make_skill(tmp_path, monkeypatch, _MANIFEST, script_body=_EXPORT_SCRIPT)
    db = _FakeDB(skill)
    lines = [line async for line in execute_skill(db, 3, "帮我导出用例", 5)]
    assert len(lines) == 1
    assert "TC-0001" in lines[0] and "回退到模型对话" in lines[0]
    assert not [item for item in db.added if isinstance(item, SkillArtifact)]


@pytest.mark.asyncio
async def test_resolve_reports_hints_for_referenced_but_unmatched_skills(tmp_path, monkeypatch):
    skill = _make_skill(tmp_path, monkeypatch, _MANIFEST, script_body=_EXPORT_SCRIPT)
    db = _FakeDB(skill)

    hit = await resolve_skill_run(db, ["case-exporter"], "TC-0042")
    assert hit.skill is skill and hit.hints == ()

    miss = await resolve_skill_run(db, ["case-exporter"], "帮我导出用例")
    assert miss.skill is None
    assert miss.hints == (("case-exporter", "形如 TC-0001 的用例编号"),)

    assert (await resolve_skill_run(db, [], "TC-0042")).skill is None



@pytest.mark.asyncio
async def test_export_only_skill_matches_any_nonempty_input(tmp_path, monkeypatch):
    """纯导出契约（script=None）对非空输入即匹配；空名单仍不命中，所以弹框是技能门控。"""
    root = tmp_path / "uploads" / "skills" / "case-writer"
    root.mkdir(parents=True)
    (root / "SKILL.md").write_text("# 用例导出\n", encoding="utf-8")
    (root / "prism.skill.json").write_text(
        json.dumps({"export": ["xlsx", "docx"]}, ensure_ascii=False), encoding="utf-8"
    )
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path / "uploads"))
    skill = Skill(
        id=11,
        name="case-writer",
        source="github",
        install_path=str(root),
        status="installed",
    )
    db = _FakeDB(skill)

    empty_names = await resolve_skill_run(db, [], "输出100条测试用例")
    assert empty_names.skill is None

    blank = await resolve_skill_run(db, ["case-writer"], "   ")
    assert blank.skill is None

    hit = await resolve_skill_run(db, ["case-writer"], "输出100条测试用例")
    assert hit.skill is skill
    assert hit.export_formats  # 命中后才有可导出格式，前端才弹框

@pytest.mark.parametrize(
    "manifest, needle",
    [
        ("{ not json", "解析失败"),
        ({"script": "../../escape.py"}, "技能目录内"),
        ({"script": "export.sh"}, "技能目录内"),  # 不存在的文件先被存在性挡下
        ({"script": "export.py", "input": {"pattern": "([a-z"}}, "合法正则"),
        ({"script": "export.py", "artifacts": ["../out/{input}.json"]}, "技能目录之外"),
        ({"script": "export.py", "timeout_seconds": 0}, "timeout_seconds"),
        ({"script": "export.py", "args": "TC-0001"}, "字符串数组"),
    ],
)
def test_bad_manifest_is_rejected_with_a_readable_reason(tmp_path, monkeypatch, manifest, needle):
    skill = _make_skill(tmp_path, monkeypatch, manifest, script_body=_EXPORT_SCRIPT)
    contract, reason = load_contract(skill)
    assert contract is None
    assert needle in reason
    # 契约作废时绝不能"降级成默认基金契约"偷偷跑起来：那等于用错的方式执行别人的仓库
    assert not can_execute(skill, "163417")


def test_repo_without_manifest_falls_back_to_the_builtin_run_py_contract(tmp_path, monkeypatch):
    """已导入的旧技能（只有 run.py）不用改仓库就照旧能跑。"""
    root = tmp_path / "uploads" / "skills" / "fund-guy-skill"
    root.mkdir(parents=True)
    (root / "run.py").write_text("print('ok')\n", encoding="utf-8")
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path / "uploads"))
    skill = Skill(
        id=9, name="fund-manager-alpha", source="github", install_path=str(root), status="installed"
    )
    contract, reason = load_contract(skill)
    assert reason == ""
    assert contract is not None
    assert contract.source == "legacy-run.py"
    assert contract.args == ("{input}", "--no-browser")
    assert contract.cache_args == ("--skip-fetch",)
    assert contract.matches("163417")


def test_skill_outside_uploads_is_never_executable(tmp_path, monkeypatch):
    """install_path 指到 uploads/skills 之外时一律拒绝——防止拿它当任意目录执行器。"""
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "run.py").write_text("print('ok')\n", encoding="utf-8")
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path / "uploads"))
    skill = Skill(id=4, name="rogue", source="github", install_path=str(outside), status="installed")
    contract, reason = load_contract(skill)
    assert contract is None and "无法直接执行" in reason
