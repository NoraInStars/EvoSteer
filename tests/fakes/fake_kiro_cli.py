"""Fake kiro-cli for offline tests of the live path.

Subcommands: `--version`, `whoami -f json`, `chat <flags> <prompt>`.
Behaviour comes from environment variables (the wrapper made by wrapper.py sets them inside
the fake's own process, because EvoSteer only forwards an allow-list of variables):

FAKE_KIRO_MODE    solve | stub | timeout | fail | throttle_then_solve | auth   (chat only)
FAKE_KIRO_LOG     JSON-lines file; one record per invocation
FAKE_KIRO_STATE   directory for counters (throttle_then_solve)
FAKE_KIRO_LOGGED_OUT=1   whoami prints {"account": null} and exits 1
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

CORE = '''"""Core FizzBuzz logic."""


def fizzbuzz(n: int) -> str:
    if n % 15 == 0:
        return "FizzBuzz"
    if n % 3 == 0:
        return "Fizz"
    if n % 5 == 0:
        return "Buzz"
    return str(n)


def fizzbuzz_range(start: int, stop: int) -> list[str]:
    return [fizzbuzz(i) for i in range(start, stop + 1)]
'''

CLI = '''"""Command-line interface."""
import sys

from fizzbuzz.core import fizzbuzz_range


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        nums = [int(a) for a in args]
    except ValueError:
        nums = []
    if len(nums) not in (1, 2):
        print("usage: fizzbuzz [START] STOP (integers)", file=sys.stderr)
        return 2
    start, stop = (1, nums[0]) if len(nums) == 1 else (nums[0], nums[1])
    for line in fizzbuzz_range(start, stop):
        print(line)
    return 0
'''

AUTH_REL = Path("AppData/Local/kiro-cli")


def _record(argv: list[str], extra: dict) -> None:
    path = os.environ.get("FAKE_KIRO_LOG")
    if not path:
        return
    home = os.environ.get("USERPROFILE")
    files: list[str] = []
    if home:
        root = Path(home) / AUTH_REL
        if root.is_dir():
            files = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
    rec = {
        "argv": argv,
        "cwd": os.getcwd(),
        "pid": os.getpid(),
        "t": time.time(),
        "USERPROFILE": os.environ.get("USERPROFILE"),
        "HOME": os.environ.get("HOME"),
        "has_kiro_api_key": "KIRO_API_KEY" in os.environ,
        "kiro_cli_files": files,
        "env_keys": sorted(os.environ),
        **extra,
    }
    data = (json.dumps(rec) + "\n").encode("utf-8")
    # One os.write on an O_APPEND descriptor keeps concurrent fakes from interleaving lines.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0))
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


def _first_call() -> bool:
    """True exactly once per FAKE_KIRO_STATE dir (atomic across concurrent processes)."""
    state = Path(os.environ["FAKE_KIRO_STATE"])
    state.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(state / "throttled.marker", os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    os.close(fd)
    return True


def _write_solution() -> None:
    pkg = Path.cwd() / "fizzbuzz"
    pkg.mkdir(exist_ok=True)
    (pkg / "core.py").write_text(CORE, encoding="utf-8")
    (pkg / "cli.py").write_text(CLI, encoding="utf-8")


def _chat(argv: list[str]) -> int:
    args = argv[1:]  # after "chat"
    problems = []
    if "--no-interactive" not in args:
        problems.append("missing --no-interactive")
    if "--agent" not in args or args.index("--agent") + 1 >= len(args):
        problems.append("missing --agent <name>")
    if len(args) < 2 or args[-1].startswith("-") or not args[-1].strip():
        problems.append("missing prompt as last argument")
    mode = os.environ.get("FAKE_KIRO_MODE", "solve")
    _record(argv, {"subcommand": "chat", "mode": mode, "problems": problems,
                   "has_agent_file": (Path.cwd() / ".kiro" / "agents" / "evaluated.json").is_file()})
    if problems:
        print("fake kiro-cli: bad chat invocation: " + "; ".join(problems), file=sys.stderr)
        return 2
    if mode == "solve":
        _write_solution()
        print("done")
        return 0
    if mode == "stub":
        print("done")
        return 0
    if mode == "fail":
        print("something broke", file=sys.stderr)
        return 1
    if mode == "auth":
        print("AuthenticationException: not logged in", file=sys.stderr)
        return 1
    if mode == "throttle_then_solve":
        if _first_call():
            print("ThrottlingException: rate exceeded", file=sys.stderr)
            return 1
        _write_solution()
        print("done")
        return 0
    if mode == "timeout":
        _record(argv, {"subcommand": "trace-before-popen"})
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
        _record(argv, {"subcommand": "chat-grandchild", "grandchild_pid": child.pid})
        time.sleep(600)
        return 0
    print(f"fake kiro-cli: unknown FAKE_KIRO_MODE {mode!r}", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv == ["--version"]:
        _record(argv, {"subcommand": "version"})
        print("kiro-cli 0.0.0-fake")
        return 0
    if argv[:1] == ["whoami"]:
        out = os.environ.get("FAKE_KIRO_LOGGED_OUT") == "1"
        _record(argv, {"subcommand": "whoami", "logged_out": out})
        if argv != ["whoami", "-f", "json"]:
            print("fake kiro-cli: whoami expects -f json", file=sys.stderr)
            return 2
        if out:
            print(json.dumps({"account": None}))
            return 1
        print(json.dumps({"accountType": "Free", "provider": "Fake"}))
        return 0
    if argv[:1] == ["chat"]:
        return _chat(argv)
    _record(argv, {"subcommand": "unknown"})
    print(f"fake kiro-cli: unknown command {argv!r}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
