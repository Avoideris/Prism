from pathlib import Path

import pytest

from app.api.v1.ai import _read_skill_body
from app.api.v1.skills import _manifest_metadata, _skill_manifests
from app.config import settings
from app.models.ai import Skill
from app.services import skill_runtime
from app.services.skill_runtime import can_execute, execute_skill


class _FakeDB:
    def __init__(self, skill: Skill):
        self.skill = skill
        self.added = []

    async def get(self, model, item_id):
        return self.skill if model is Skill and item_id == self.skill.id else None

    def add(self, item):
        self.added.append(item)

    async def flush(self):
        return None


def _make_repo(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "uploads" / "skills" / "fund-guy-skill"
    manifest = repo / "skills" / "fund-manager-alpha" / "SKILL.md"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        "---\nname: fund-manager-alpha\ndescription: 基金经理审计\n---\n\n# Runtime body\n",
        encoding="utf-8",
    )
    (repo / "run.py").write_text(
        "from pathlib import Path\n"
        "import sys\n"
        "code = sys.argv[1]\n"
        "out = Path('assets') / f'fund-{code}.html'\n"
        "out.parent.mkdir(exist_ok=True)\n"
        "out.write_text('<html>ok</html>', encoding='utf-8')\n"
        "print('done')\n",
        encoding="utf-8",
    )
    return repo, manifest


def test_nested_manifest_is_discovered_and_read(tmp_path, monkeypatch):
    repo, manifest = _make_repo(tmp_path)
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path / "uploads"))
    assert _skill_manifests(str(repo))[0] == manifest
    assert _manifest_metadata(manifest) == ("fund-manager-alpha", "基金经理审计")
    skill = Skill(
        id=1,
        name="fund-manager-alpha",
        source="github",
        install_path=str(repo),
        status="installed",
    )
    assert "# Runtime body" in _read_skill_body(skill)
    assert can_execute(skill, "163417")
    assert not can_execute(skill, "163417; whoami")


@pytest.mark.asyncio
async def test_execute_skill_does_not_install_or_launch_script(tmp_path, monkeypatch):
    repo, _ = _make_repo(tmp_path)
    (repo / "requirements.txt").write_text("example-package==1.0\n", encoding="utf-8")
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path / "uploads"))

    def unexpected_launch(*args, **kwargs):
        pytest.fail("Skill must not start a subprocess")

    monkeypatch.setattr(skill_runtime.subprocess, "Popen", unexpected_launch)
    skill = Skill(id=7, name="fund-manager-alpha", source="github", install_path=str(repo), status="installed")
    db = _FakeDB(skill)
    output = [line async for line in execute_skill(db, 7, "163417", 11)]

    assert any("技能脚本执行已暂停" in line for line in output)
    assert not db.added
    assert not (repo / ".prism-packages").exists()
    assert not (repo / "assets").exists()
