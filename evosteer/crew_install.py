"""`evosteer crew-install`: register the EvoSteer Crew app (agent file + MCP entry).

Idempotent: the agent file is only rewritten when its bytes differ, and the single
`mcpServers["evosteer-tools"]` entry is upserted by key, so a second run changes nothing.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

from . import __version__

MCP_KEY = "evosteer-tools"
PYTHON_PLACEHOLDER = "{PYTHON}"


class InstallError(Exception):
    """Install failed; the CLI prints the message and exits non-zero."""


def default_manifest() -> Path:
    """app.json when it exists, else app.template.json (rendered on the fly by install)."""
    root = Path(__file__).resolve().parent.parent
    app = root / "app.json"
    return app if app.exists() else root / "app.template.json"


def default_template() -> Path:
    return Path(__file__).resolve().parent.parent / "app.template.json"


def render_manifest(template: Path | None = None, output: Path | None = None,
                    python: str | None = None) -> Path:
    """Render app.template.json into app.json for this machine; returns the output path."""
    template = Path(template) if template else default_template()
    output = Path(output) if output else template.parent / "app.json"
    python = (python or sys.executable).replace("\\", "/")
    try:
        data = json.loads(template.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise InstallError(f"cannot read template {template}: {e}") from e
    _write_json_if_changed(output, _substitute(data, python))
    return output


def default_agents_dir() -> Path:
    return Path.home() / ".kiro" / "agents"


def default_mcp_config() -> Path:
    return Path.home() / ".kiro" / "settings" / "mcp.json"


def _substitute(value, python: str):
    if isinstance(value, str):
        return value.replace(PYTHON_PLACEHOLDER, python)
    if isinstance(value, list):
        return [_substitute(v, python) for v in value]
    if isinstance(value, dict):
        return {k: _substitute(v, python) for k, v in value.items()}
    return value


def _write_json_if_changed(path: Path, data: dict) -> bool:
    text = json.dumps(data, indent=2) + "\n"
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return True


def install(manifest: Path | None = None, agents_dir: Path | None = None,
            mcp_config: Path | None = None, python: str | None = None,
            installed_version: str | None = None) -> list[str]:
    """Install the app; returns human-readable status lines. Raises InstallError."""
    manifest = Path(manifest) if manifest else default_manifest()
    agents_dir = Path(agents_dir) if agents_dir else default_agents_dir()
    mcp_config = Path(mcp_config) if mcp_config else default_mcp_config()
    python = python or sys.executable
    installed = installed_version if installed_version is not None else __version__

    try:
        app = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise InstallError(f"cannot read manifest {manifest}: {e}") from e

    declared = app.get("version")
    if declared != installed:
        raise InstallError(
            f"version mismatch: installed evosteer is {installed}, "
            f"app.json declares {declared}"
        )

    entry = (app.get("mcpServers") or {}).get(MCP_KEY)
    if not isinstance(entry, dict):
        raise InstallError(f"manifest has no mcpServers[{MCP_KEY!r}] entry")
    entry = _substitute(entry, python)

    agent_files = app.get("agents") or []
    sources = [manifest.parent / rel for rel in agent_files]
    for src in sources:
        if not src.is_file():
            raise InstallError(f"agent file not found: {src}")

    # Read the MCP config before touching anything so a corrupt file aborts cleanly.
    config: dict = {}
    if mcp_config.exists():
        try:
            config = json.loads(mcp_config.read_text(encoding="utf-8") or "{}")
        except ValueError as e:
            raise InstallError(f"cannot parse MCP config {mcp_config}: {e}") from e
        if not isinstance(config, dict):
            raise InstallError(f"MCP config {mcp_config} is not a JSON object")
    servers = config.get("mcpServers")
    if servers is None:
        servers = {}
    if not isinstance(servers, dict):
        raise InstallError(f"'mcpServers' in {mcp_config} is not an object")

    lines: list[str] = []
    agents_dir.mkdir(parents=True, exist_ok=True)
    for src in sources:
        dest = agents_dir / src.name
        if dest.exists() and dest.read_bytes() == src.read_bytes():
            lines.append(f"agent unchanged: {dest}")
        else:
            shutil.copyfile(src, dest)
            lines.append(f"agent installed: {dest}")

    servers[MCP_KEY] = entry
    config["mcpServers"] = servers
    changed = _write_json_if_changed(mcp_config, config)
    lines.append(f"mcp {'updated' if changed else 'unchanged'}: {mcp_config} [{MCP_KEY}]")
    return lines
