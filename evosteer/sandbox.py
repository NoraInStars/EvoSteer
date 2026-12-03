"""Disposable, isolated workspaces for evaluation attempts."""

from __future__ import annotations

import copy
import json
import os
import shutil
import stat
import sys
import tempfile
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Mapping, Protocol

from .tasks import Task

MODE_ISOLATED = "home isolation enabled"
MODE_NOT_ISOLATED = "home isolation disabled"
MODE_DOCKER = "Docker isolation"


@dataclass(frozen=True)
class IsolationConfig:
    isolate_home: bool = True
    allow_global_steering: bool = False
    guard_hook: bool = False
    docker: bool = False
    docker_image: str = ""
    docker_network: str = "bridge"


@dataclass(frozen=True)
class Workspace:
    root: Path  # temp dir; agent cwd
    home: Path | None = None  # isolated fake HOME when isolate_home is on


class Sandbox(Protocol):
    def create(self, task: Task, steering_md: str, agent_json: dict) -> Workspace: ...
    def install_hidden_tests(self, ws: Workspace, task: Task) -> None: ...
    def command_prefix(self, ws: Workspace) -> list[str]: ...
    def env(self, ws: Workspace, base: Mapping[str, str]) -> dict[str, str]: ...
    def cleanup(self, ws: Workspace) -> None: ...


def _clear_readonly_and_retry(func: Callable, path: str, _exc: object) -> None:
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
    except OSError:
        pass
    func(path)


def _rmtree(path: Path) -> None:
    """Idempotent rmtree; retries failed entries after clearing read-only attributes."""
    if not path.exists():
        return
    last: Exception | None = None
    for attempt in range(2):
        try:
            if sys.version_info >= (3, 12):
                shutil.rmtree(path, onexc=_clear_readonly_and_retry)
            else:
                shutil.rmtree(path, onerror=_clear_readonly_and_retry)
            return
        except FileNotFoundError:
            return
        except OSError as e:  # e.g. transient Windows file lock
            last = e
            if not path.exists():
                return
            time.sleep(0.1)
    if last is not None and path.exists():
        raise last


def _agent_json_text(agent_json: dict) -> str:
    return json.dumps(agent_json, sort_keys=True, indent=2, ensure_ascii=False) + "\n"


GUARD_SCRIPT = '''\
import json
import os
import sys

KEYS = ("path", "paths", "file", "file_path", "filePath", "filename", "target",
        "source", "destination", "dir", "directory", "cwd", "working_dir")


def collect(obj, out):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, str) and str(k).lower() in [x.lower() for x in KEYS]:
                out.append(v)
            else:
                collect(v, out)
    elif isinstance(obj, list):
        for v in obj:
            if isinstance(v, str):
                continue
            collect(v, out)


def collect_lists(obj, out):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, list) and str(k).lower() in [x.lower() for x in KEYS]:
                out.extend(s for s in v if isinstance(s, str))
            else:
                collect_lists(v, out)
    elif isinstance(obj, list):
        for v in obj:
            collect_lists(v, out)


def main():
    try:
        data = json.loads(sys.stdin.read())
        root = os.path.realpath(os.getcwd())
        paths = []
        collect(data, paths)
        collect_lists(data, paths)
        tests = os.path.join(root, "tests")
        for p in paths:
            if not p.strip():
                continue
            full = os.path.realpath(os.path.join(root, os.path.expanduser(p)))
            inside = os.path.normcase(full)
            r = os.path.normcase(root)
            t = os.path.normcase(tests)
            if inside != r and not inside.startswith(r + os.sep):
                sys.stderr.write("guard: path outside workspace denied: " + p + "\\n")
                return 2
            if inside == t or inside.startswith(t + os.sep):
                sys.stderr.write("guard: path under tests/ denied: " + p + "\\n")
                return 2
    except Exception:
        return 0
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except BaseException:
        code = 0
    sys.exit(code)
'''

GUARD_HOOK = {"matcher": "*", "command": "python .kiro/guard.py"}


class LocalSandbox:
    """Workspaces under the system temp dir; no container."""

    def __init__(self, cfg: IsolationConfig | None = None, temp_root: Path | None = None) -> None:
        self.cfg = cfg or IsolationConfig()
        self.temp_root = temp_root

    def _mkdtemp(self, prefix: str) -> Path:
        if self.temp_root is not None:
            self.temp_root.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix=prefix, dir=self.temp_root))

    def create(self, task: Task, steering_md: str, agent_json: dict) -> Workspace:
        root = self._mkdtemp("evosteer-ws-")
        home: Path | None = None
        try:
            shutil.copytree(task.repo_template, root, dirs_exist_ok=True)
            steering = root / ".kiro" / "steering" / "evolved.md"
            steering.parent.mkdir(parents=True, exist_ok=True)
            steering.write_bytes(steering_md.encode("utf-8"))
            agent = root / ".kiro" / "agents" / "evaluated.json"
            agent.parent.mkdir(parents=True, exist_ok=True)
            if self.cfg.guard_hook:
                agent_json = copy.deepcopy(agent_json)
                hooks = dict(agent_json.get("hooks") or {})
                hooks["preToolUse"] = list(hooks.get("preToolUse") or []) + [dict(GUARD_HOOK)]
                agent_json["hooks"] = hooks
                (root / ".kiro" / "guard.py").write_bytes(GUARD_SCRIPT.encode("utf-8"))
            agent.write_bytes(_agent_json_text(agent_json).encode("utf-8"))
            if self.cfg.isolate_home:
                home = self._mkdtemp("evosteer-home-")
        except BaseException:
            _rmtree(root)
            if home is not None:
                _rmtree(home)
            raise
        return Workspace(root=root, home=home)

    def install_hidden_tests(self, ws: Workspace, task: Task) -> None:
        dest = ws.root / "tests"
        if dest.is_symlink() or dest.is_file():
            dest.unlink()
        else:
            _rmtree(dest)
        shutil.copytree(task.tests_dir, dest)
        # Manifest of the hidden files, so the scorer can tell them from agent-written ones.
        shipped = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file())
        manifest = ws.root / ".eval" / "hidden_tests.json"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(json.dumps(shipped), encoding="utf-8")

    def command_prefix(self, ws: Workspace) -> list[str]:
        return []

    def env(self, ws: Workspace, base: Mapping[str, str]) -> dict[str, str]:
        """`base` is the already allow-listed environment; HOME/USERPROFILE are overridden when isolated."""
        env = dict(base)
        if self.cfg.isolate_home and ws.home is not None:
            env["HOME"] = str(ws.home)
            env["USERPROFILE"] = str(ws.home)
        return env

    def cleanup(self, ws: Workspace) -> None:
        _rmtree(ws.root)
        if ws.home is not None:
            _rmtree(ws.home)


class DockerSandbox(LocalSandbox):
    """LocalSandbox workspaces mounted into a throwaway container.

    The container has its own HOME, so no fake home dir is created. The API key is
    forwarded by name only (`-e KIRO_API_KEY`); docker reads the value from the
    environment returned by `env()`, so it never appears in the command line.
    """

    def __init__(self, cfg: IsolationConfig, temp_root: Path | None = None) -> None:
        if not cfg.docker_image:
            raise ValueError("docker_image is required for Docker isolation")
        # No fake home dir: the container provides its own HOME.
        super().__init__(replace(cfg, isolate_home=False), temp_root)

    def command_prefix(self, ws: Workspace) -> list[str]:
        return [
            "docker", "run", "--rm",
            "--network", self.cfg.docker_network,
            "-v", f"{ws.root}:/work",
            "-w", "/work",
            "-e", "KIRO_API_KEY",
            self.cfg.docker_image,
        ]

    def env(self, ws: Workspace, base: Mapping[str, str]) -> dict[str, str]:
        return dict(base)  # host HOME is irrelevant; the container has its own


def copy_auth_data(fake_home: Path, real_home: Path) -> None:
    """Copy only the kiro-cli auth database from real_home into fake_home.

    No-op when the source file is missing. Never writes under `.kiro`.
    """
    from .runner import AUTH_DATA_RELATIVE_PATH  # lazy: avoids circular import

    rel = Path(AUTH_DATA_RELATIVE_PATH)
    if rel.is_absolute() or ".." in rel.parts or (rel.parts and rel.parts[0] == ".kiro"):
        raise ValueError(f"unsafe auth data path: {rel}")
    src = Path(real_home) / rel
    if not src.is_file():
        return
    dest = Path(fake_home) / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dest)


def preflight_leak_check(cfg: IsolationConfig, home: Path | None = None) -> list[str]:
    """Return messages prefixed `MODE:`, `ERROR:` or `WARNING:`. Any `ERROR:` means exit code 3."""
    if cfg.docker:
        mode = MODE_DOCKER
    elif cfg.isolate_home:
        mode = MODE_ISOLATED
    else:
        mode = MODE_NOT_ISOLATED
    msgs = [f"MODE: {mode}"]
    if cfg.isolate_home or cfg.docker:
        return msgs
    steering_dir = (home if home is not None else Path.home()) / ".kiro" / "steering"
    try:
        has_files = steering_dir.is_dir() and any(p.is_file() for p in steering_dir.rglob("*"))
    except OSError:
        has_files = False
    if has_files:
        if cfg.allow_global_steering:
            msgs.append(
                f"WARNING: {steering_dir} contains files; global steering applies to every candidate"
            )
        else:
            msgs.append(
                f"ERROR: {steering_dir} contains files; enable isolate_home or set allow_global_steering"
            )
    return msgs
