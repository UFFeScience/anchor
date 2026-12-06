"""Regression tests for the AQ-Health Anchor/no-Anchor MCP switch."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters, stdio_client

from examples.beeai.aq_health_etl.main import _server_parameters


REPO_ROOT = Path(__file__).resolve().parents[1]
INPUT_ROOT = REPO_ROOT / "examples" / "commons" / "aq_health_etl" / "data" / "input"


def test_server_parameters_propagate_anchor_switch(tmp_path: Path) -> None:
    off = _server_parameters(tmp_path, "switch-off", anchor_enabled=False)
    on = _server_parameters(tmp_path, "switch-on", anchor_enabled=True)

    assert off.env["AQ_ANCHOR_ENABLED"] == "false"
    assert on.env["AQ_ANCHOR_ENABLED"] == "true"


async def _call_reference_tool(*, anchor_enabled: bool, run_id: str, runs_root: Path) -> bool:
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        value for value in (str(REPO_ROOT / "src"), str(REPO_ROOT), env.get("PYTHONPATH")) if value
    )
    env["AQ_ANCHOR_ENABLED"] = "true" if anchor_enabled else "false"
    env["AQ_ETL_CASE_ROOT"] = str(REPO_ROOT / "examples" / "commons" / "aq_health_etl" / "data")
    env["AQ_ETL_RUNS_ROOT"] = str(runs_root)
    env["AQ_ETL_RUN_ID"] = run_id

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "examples.commons.aq_health_etl.mcp.server"],
        cwd=str(REPO_ROOT),
        env=env,
    )
    async with stdio_client(params) as streams:
        async with ClientSession(*streams) as session:
            await session.initialize()
            result = await session.call_tool(
                name="extract_reference__pandas_readers",
                arguments={
                    "run_id": run_id,
                    "source_dir": str(INPUT_ROOT),
                },
                meta={"anchor_task_exec_id": f"switch-{run_id}"},
            )
            assert not result.isError
            return any(
                getattr(block, "text", "").startswith("__anchor_task__:")
                for block in result.content
            )


def test_mcp_server_only_emits_anchor_envelope_when_enabled(tmp_path: Path) -> None:
    async def scenario() -> tuple[bool, bool]:
        without_anchor = await _call_reference_tool(
            anchor_enabled=False,
            run_id="switch-off",
            runs_root=tmp_path / "runs-off",
        )
        with_anchor = await _call_reference_tool(
            anchor_enabled=True,
            run_id="switch-on",
            runs_root=tmp_path / "runs-on",
        )
        return without_anchor, with_anchor

    without_anchor, with_anchor = asyncio.run(scenario())
    assert without_anchor is False
    assert with_anchor is True
