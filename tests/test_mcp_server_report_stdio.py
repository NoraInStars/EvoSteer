"""Regression: `report` must not hang when served over stdio.

On Windows, importing numpy (via matplotlib) inside a tool call blocked while the MCP
stdin reader had a pending read, so `report` hung until the client closed stdin.
`mcp_server.main` now preloads matplotlib before serving. This test drives the real
server over stdio and fails if the call doesn't return promptly.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from evosteer import mcp_server, service

mcp = pytest.importorskip("mcp")
from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402

CALL_TIMEOUT_S = 60


def test_main_preloads_matplotlib_before_serving(monkeypatch):
    order: list[str] = []
    monkeypatch.setattr(mcp_server, "preload_native_modules", lambda: order.append("preload"))
    monkeypatch.setattr(mcp_server, "recover_jobs", lambda *a, **k: order.append("recover"))
    monkeypatch.setattr(mcp_server.mcp, "run", lambda **k: order.append("serve"))
    mcp_server.main()
    assert order.index("preload") < order.index("serve")


@pytest.fixture
def reported_experiment(tmp_path):
    runs = tmp_path / "runs"
    cfg = mcp_server.PROJECT_ROOT / "experiment.yaml"
    assert service.init_experiment("stdiorep", cfg, runs).ok
    res = service.run_experiment("stdiorep", generations=1, dry_run=True, runs_dir=runs)
    assert res.ok, res.message
    return runs


def test_report_over_stdio_returns_promptly(reported_experiment, tmp_path):
    runs = reported_experiment

    async def call() -> dict:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "evosteer.mcp_server"],
            env={**os.environ, mcp_server.RUNS_DIR_ENV: str(runs)},
            cwd=str(tmp_path),
        )
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                res = await asyncio.wait_for(
                    s.call_tool("report", {"experiment": "stdiorep"}), CALL_TIMEOUT_S
                )
                return json.loads(res.content[0].text)

    result = asyncio.run(call())
    assert result["status"] == "ok", result
    report_dir = Path(result["data"]["report_dir"])
    for name in ("report.md", "fitness.png", "best_steering.md", "diff.patch"):
        assert (report_dir / name).is_file(), name
