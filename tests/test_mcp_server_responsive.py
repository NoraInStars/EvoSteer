"""IMP-08: slow tools must not block the server's event loop.

FastMCP calls a plain `def` tool directly on the event loop, so a slow preflight in `run`
froze `job_status` until it returned. The blocking tools are now registered as async
wrappers that run the sync implementation in a worker thread.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time

import pytest

from evosteer import mcp_server, service

mcp_pkg = pytest.importorskip("mcp")
from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402
from mcp.server.fastmcp import FastMCP  # noqa: E402

SLOW_S = 2.0
FAST_LIMIT_S = 0.5

BLOCKING_TOOLS = ["init", "report", "experiment_status", "run", "resume", "eval_heldout"]
EXPECTED_PARAMS = {
    "init": ["experiment", "config_path", "config_json", "runs_dir"],
    "report": ["experiment", "runs_dir"],
    "experiment_status": ["experiment", "runs_dir"],
    "run": ["experiment", "generations", "dry_run", "max_runs", "runs_dir"],
    "resume": ["experiment", "generations", "dry_run", "max_runs", "runs_dir"],
    "eval_heldout": ["experiment", "repeats", "dry_run", "runs_dir"],
    "job_status": ["job_id"],
    "cancel_job": ["job_id"],
    "demo": ["mode", "wait_s"],
    "demo_status": ["mode", "wait_s"],
}


def _parsed(result) -> dict:
    content = result[0] if isinstance(result, tuple) else result
    return json.loads(content[0].text)


async def _job_status_latency(server: FastMCP) -> float:
    """Issue a slow `run` call and, 0.3 s later, a job_status call. Returns how long past its
    scheduled time the job_status result took (a blocked loop delays even its scheduling)."""
    delay = 0.3

    async def status_call() -> dict:
        await asyncio.sleep(delay)
        return _parsed(await server.call_tool("job_status", {"job_id": "nope"}))

    t0 = time.monotonic()
    slow = asyncio.create_task(
        server.call_tool("run", {"experiment": "whatever", "dry_run": True})
    )
    status = await status_call()
    latency = time.monotonic() - t0 - delay
    assert status["status"] == "error" and "unknown job id" in status["error"]
    await slow
    return latency


@pytest.fixture
def slow_preflight(tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    monkeypatch.setenv(mcp_server.RUNS_DIR_ENV, str(runs))
    assert service.init_experiment("whatever", mcp_server.PROJECT_ROOT / "experiment.yaml", runs).ok

    def slow_checks(*args, **kwargs):
        time.sleep(SLOW_S)
        return ["slow preflight finished"]

    monkeypatch.setattr(service, "run_preflight_checks", slow_checks)


def test_control_sync_tool_on_event_loop_blocks_job_status(slow_preflight):
    """Control: the old behaviour (sync tool registered directly) blocks for the full delay."""
    legacy = FastMCP("legacy")
    legacy.tool(name="run")(mcp_server.run)
    legacy.tool(name="job_status")(mcp_server.job_status)
    latency = asyncio.run(_job_status_latency(legacy))
    print(f"\nBEFORE (sync tool on loop): job_status latency {latency:.2f}s")
    assert latency > SLOW_S - 0.5


def test_job_status_answers_while_run_start_is_slow(slow_preflight):
    latency = asyncio.run(_job_status_latency(mcp_server.mcp))
    print(f"\nAFTER (worker thread): job_status latency {latency:.3f}s")
    assert latency < FAST_LIMIT_S


def test_slow_run_still_returns_its_result(slow_preflight):
    res = _parsed(asyncio.run(
        mcp_server.mcp.call_tool("run", {"experiment": "whatever", "dry_run": True})
    ))
    assert res["status"] == "error"
    assert "slow preflight finished" in res["error"]


def test_tool_names_and_parameters_unchanged():
    tools = {t.name: t for t in asyncio.run(mcp_server.mcp.list_tools())}
    assert set(tools) == set(EXPECTED_PARAMS)
    for name, params in EXPECTED_PARAMS.items():
        assert list(tools[name].inputSchema["properties"]) == params, name


@pytest.mark.parametrize("name", BLOCKING_TOOLS)
def test_blocking_tools_are_async_tools_with_sync_implementations(name):
    tool = mcp_server.mcp._tool_manager.get_tool(name)
    assert tool is not None and tool.is_async
    sync_fn = getattr(mcp_server, name)
    assert not asyncio.iscoroutinefunction(sync_fn)
    assert tool.description == (sync_fn.__doc__ or "").strip()


def test_job_status_over_stdio_while_run_is_slow(tmp_path):
    """End to end: a real server process; `report` of a dry experiment runs while job_status
    is called. Asserts job_status returns promptly, not that report is slow."""
    runs = tmp_path / "runs"
    assert service.init_experiment("stdiorep", mcp_server.PROJECT_ROOT / "experiment.yaml", runs).ok
    res = service.run_experiment("stdiorep", generations=1, dry_run=True, runs_dir=runs)
    assert res.ok, res.message

    async def call() -> tuple[float, dict]:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "evosteer.mcp_server"],
            env={**os.environ, mcp_server.RUNS_DIR_ENV: str(runs)},
            cwd=str(tmp_path),
        )
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                rep = asyncio.create_task(s.call_tool("report", {"experiment": "stdiorep"}))
                t0 = time.monotonic()
                st = await asyncio.wait_for(s.call_tool("job_status", {"job_id": "nope"}), 2)
                latency = time.monotonic() - t0
                assert "unknown job id" in json.loads(st.content[0].text)["error"]
                report = json.loads((await asyncio.wait_for(rep, 60)).content[0].text)
                return latency, report

    latency, report = asyncio.run(call())
    print(f"\nstdio: job_status latency during report {latency:.3f}s")
    assert report["status"] == "ok", report
    assert latency < 2
