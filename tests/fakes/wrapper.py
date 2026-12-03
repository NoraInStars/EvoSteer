"""Build a per-test `kiro-cli` launcher that runs fake_kiro_cli.py with baked-in configuration.

EvoSteer forwards only allow-listed env vars to the child, so FAKE_KIRO_* cannot come from
the test process. The launcher sets them inside its own process instead.

Windows: a real `kiro-cli.exe` is assembled from pip's vendored distlib console launcher
(t64.exe) + a `#!python` line + a zip holding __main__.py. A .exe is launched by
CreateProcess with shell=False and receives argv unchanged. A .cmd would go through cmd.exe,
which truncates multi-line prompts at the first newline and mangles quotes and `&`.
POSIX: an executable shell-free Python script with a shebang.
"""
from __future__ import annotations

import io
import os
import platform
import stat
import sys
import zipfile
from pathlib import Path

FAKE = Path(__file__).with_name("fake_kiro_cli.py")


def _main_source(env: dict[str, str]) -> str:
    return (
        "import os, runpy, sys\n"
        f"os.environ.update({env!r})\n"
        f"sys.path.insert(0, {str(FAKE.parent)!r})\n"
        "import fake_kiro_cli\n"
        "sys.exit(fake_kiro_cli.main(sys.argv[1:]))\n"
    )


def _launcher_exe() -> bytes:
    import pip._vendor.distlib as d

    name = "t64-arm.exe" if platform.machine().lower() in ("arm64", "aarch64") else "t64.exe"
    return (Path(d.__file__).parent / name).read_bytes()


def make_fake_kiro(
    directory: Path,
    *,
    mode: str = "solve",
    log: Path | None = None,
    state: Path | None = None,
    logged_out: bool = False,
) -> Path:
    """Create `<directory>/kiro-cli[.exe]` and return its absolute path."""
    directory.mkdir(parents=True, exist_ok=True)
    env = {"FAKE_KIRO_MODE": mode}
    if log is not None:
        env["FAKE_KIRO_LOG"] = str(log)
    if state is not None:
        env["FAKE_KIRO_STATE"] = str(state)
    if logged_out:
        env["FAKE_KIRO_LOGGED_OUT"] = "1"
    source = _main_source(env)
    if sys.platform == "win32":
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("__main__.py", source)
        target = directory / "kiro-cli.exe"
        target.write_bytes(
            _launcher_exe() + f"#!{sys.executable}\n".encode("utf-8") + buf.getvalue()
        )
        return target
    target = directory / "kiro-cli"
    target.write_text(f"#!{sys.executable}\n{source}", encoding="utf-8")
    target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return target
