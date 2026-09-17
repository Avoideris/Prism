"""回复导出的通用化：优先级解析、全局默认、技能级覆盖、新技能零配置自动导出。

导出不再要求仓库自带 prism.skill.json 的 export 声明——它是平台通用能力。
这里的用例钉住三件事：
1. resolve_export_formats 的优先级（覆盖 > manifest 声明 > 全局默认）与三态语义；
2. 全局默认读写（app_settings 一行，坏 JSON/缺行都落出厂默认）；
3. 只有 SKILL.md 的新装技能也能出契约（隐式导出），可执行契约不受影响。
"""
import json

import pytest

from app.models.ai import Skill
from app.services.skill_runtime import (
    load_contract,
    resolve_export_formats,
)


@pytest.fixture
def skills_root(tmp_path, monkeypatch):
    """把 uploads/skills 指到 tmp：_contract_dir 的安全检查要求技能装在
    UPLOAD_DIR/skills 下面，直接拿 tmp_path 当 install_path 会被拒绝。"""
    skills = tmp_path / "skills"
    skills.mkdir()
    monkeypatch.setattr(
        "app.services.skill_runtime.settings.UPLOAD_DIR", str(tmp_path)
    )
    return skills


def _skill(skills_root: "object", dir_name: str) -> Skill:
    return Skill(name="a", install_path=str(skills_root / dir_name), source="github")


def test_default_formats_apply_when_nothing_declared(skills_root):
    d = skills_root / "a"
    d.mkdir()
    (d / "SKILL.md").write_text("x", encoding="utf-8")
    contract, reason = load_contract(_skill(skills_root, "a"))
    assert contract is not None, reason
    assert contract.script is None
    # manifest 没写 export → contract.export 空，解析时落到全局默认
    assert contract.export == ()
    assert resolve_export_formats(contract, None, ("xlsx",)) == ("xlsx",)


def test_override_wins_over_everything(skills_root):
    d = skills_root / "a"
    d.mkdir()
    (d / "SKILL.md").write_text("x", encoding="utf-8")
    contract, _ = load_contract(_skill(skills_root, "a"))
    got = resolve_export_formats(
        contract, json.dumps(["xmind"]), ("xlsx", "docx", "pdf", "xmind")
    )
    assert got == ("xmind",)


def test_override_empty_array_disables_export(skills_root):
    d = skills_root / "a"
    d.mkdir()
    (d / "SKILL.md").write_text("x", encoding="utf-8")
    contract, _ = load_contract(_skill(skills_root, "a"))
    # 空数组是"明确禁用"，语义上与"没配置"（None → 落默认）不同
    assert resolve_export_formats(contract, "[]", ("xlsx",)) == ()


def test_bad_override_falls_through_to_default(skills_root):
    d = skills_root / "a"
    d.mkdir()
    (d / "SKILL.md").write_text("x", encoding="utf-8")
    contract, _ = load_contract(_skill(skills_root, "a"))
    assert resolve_export_formats(contract, "{not json", ("docx",)) == ("docx",)
    # 非法格式名被过滤而不是报错——坏值来自 DB，宁可降级也不炸对话
    assert resolve_export_formats(contract, '["exe","xlsx"]', ("docx",)) == ("xlsx",)


def test_manifest_export_wins_over_default(skills_root):
    d = skills_root / "a"
    d.mkdir()
    (d / "SKILL.md").write_text("x", encoding="utf-8")
    (d / "prism.skill.json").write_text(json.dumps({"export": ["pdf"]}), encoding="utf-8")
    contract, _ = load_contract(_skill(skills_root, "a"))
    assert contract.export == ("pdf",)
    # 没写 override → manifest 声明生效，全局默认被跳过
    assert resolve_export_formats(contract, None, ("xlsx",)) == ("pdf",)


def test_executable_contract_never_exports_reply(skills_root):
    d = skills_root / "a"
    d.mkdir()
    (d / "run.py").write_text("print(1)", encoding="utf-8")
    (d / "SKILL.md").write_text("x", encoding="utf-8")
    contract, _ = load_contract(_skill(skills_root, "a"))
    assert contract.script is not None
    # 可执行技能的产物由脚本产出，回复导出一律为空——即使 DB 里有覆盖也无效
    assert resolve_export_formats(contract, json.dumps(["xlsx"]), ("xlsx",)) == ()
