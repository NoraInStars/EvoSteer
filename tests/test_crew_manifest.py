"""app.template.json is committed; app.json is rendered per machine."""
from __future__ import annotations
import json
import shutil
from pathlib import Path
from evosteer import cli, crew_install

ROOT = Path(__file__).resolve().parent.parent
FAKE_PY = "C:/fake/venv/Scripts/python.exe"


def _repo_copy(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "agents").mkdir(parents=True)
    shutil.copy(ROOT / "app.template.json", repo / "app.template.json")
    shutil.copy(ROOT / "agents" / "evosteer-agent.json", repo / "agents" / "evosteer-agent.json")
    return repo


def test_template_has_no_absolute_path_or_runs_dir():
    text = (ROOT / "app.template.json").read_text(encoding="utf-8")
    assert "coding-and-modeling-stuff" not in text
    assert "EVOSTEER_RUNS_DIR" not in text
    data = json.loads(text)
    assert data["mcpServers"]["evosteer-tools"]["command"] == "{PYTHON}"


def test_render_writes_given_python(tmp_path):
    repo = _repo_copy(tmp_path)
    out = crew_install.render_manifest(repo / "app.template.json", python=FAKE_PY)
    assert out == repo / "app.json"
    text = out.read_text(encoding="utf-8")
    assert "{PYTHON}" not in text
    assert "coding-and-modeling-stuff" not in text
    assert json.loads(text)["mcpServers"]["evosteer-tools"]["command"] == FAKE_PY


def test_render_converts_backslashes(tmp_path):
    repo = _repo_copy(tmp_path)
    out = crew_install.render_manifest(repo / "app.template.json", python="C:\\v\\python.exe")
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["mcpServers"]["evosteer-tools"]["command"] == "C:/v/python.exe"


def test_cli_crew_manifest(tmp_path):
    repo = _repo_copy(tmp_path)
    assert cli.main(["crew-manifest", "--template", str(repo / "app.template.json")]) == 0
    data = json.loads((repo / "app.json").read_text(encoding="utf-8"))
    assert "{PYTHON}" not in json.dumps(data)
    assert cli.main(["crew-manifest", "--template", str(repo / "missing.json")]) == 1


def test_crew_install_without_app_json(tmp_path):
    repo = _repo_copy(tmp_path)
    assert not (repo / "app.json").exists()
    agents, mcp = tmp_path / "agents", tmp_path / "mcp.json"
    crew_install.install(repo / "app.template.json", agents, mcp, python=FAKE_PY)
    cfg = json.loads(mcp.read_text(encoding="utf-8"))
    assert cfg["mcpServers"]["evosteer-tools"]["command"] == FAKE_PY
    assert (agents / "evosteer-agent.json").is_file()
    again = crew_install.install(repo / "app.template.json", agents, mcp, python=FAKE_PY)
    assert again[-1].startswith("mcp unchanged")


def test_default_manifest_falls_back_to_template(monkeypatch, tmp_path):
    fake = tmp_path / "evosteer" / "crew_install.py"
    fake.parent.mkdir()
    monkeypatch.setattr(crew_install, "__file__", str(fake))
    assert crew_install.default_manifest().name == "app.template.json"
    (tmp_path / "app.json").write_text("{}")
    assert crew_install.default_manifest().name == "app.json"
