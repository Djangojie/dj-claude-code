from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from pydantic import BaseModel

from kama_claude.core.bus.events import PermissionRequestedEvent
from kama_claude.core.checkpoint import RunBusy, RunCheckpoint, ToolOutcomeUnknown
from kama_claude.core.config import KamaConfig
from kama_claude.core.llm.base import LLMProvider
from kama_claude.core.llm.types import LlmResponse, ToolCallBlock
from kama_claude.core.permissions.manager import PermissionManager
from kama_claude.core.permissions.policy import PermissionDecision, ToolPolicy
from kama_claude.core.runner import AgentRunner
from kama_claude.core.tools.base import BaseTool, ToolResult
from kama_claude.core.tools.registry import ToolRegistry

RUN_ID = "20261213-120000-abcdef"


class ScriptedProvider(LLMProvider):
    async def chat(self, messages, tool_schemas, bus, run_id, **kwargs):
        if len(messages) == 1:
            return LlmResponse(
                "tool_use",
                [ToolCallBlock("call-a", "append_a", {}), ToolCallBlock("call-b", "append_b", {})],
            )
        assert [
            block["tool_use_id"] for block in messages[-1]["content"]
        ] == ["call-a", "call-b"]
        return LlmResponse("end_turn", text="finished")


class AppendTool(BaseTool):
    description = "Append a record to a test file"
    input_schema = {"type": "object"}

    def __init__(self, name: str, pause: bool = False) -> None:
        self.name = name
        self.pause = pause

    async def invoke(self, params: dict[str, object]) -> ToolResult:
        with Path("effects.txt").open("a", encoding="utf-8") as stream:
            stream.write(f"{self.name}\n")
        if self.pause:
            Path("ready").touch()
            await asyncio.Event().wait()
        return ToolResult(self.name)


class TestRunner(AgentRunner):
    __test__ = False

    def __init__(self, scenario: str, permissions: PermissionManager, handler) -> None:
        super().__init__(
            KamaConfig(),
            provider=ScriptedProvider(),
            runs_dir=Path("runs"),
            permission_manager=permissions,
            extra_handlers=[handler],
        )
        self.scenario = scenario

    def _build_registry(self, *args, **kwargs) -> ToolRegistry:
        registry = ToolRegistry()
        registry.register(AppendTool("append_a", pause=self.scenario == "side-effect"))
        registry.register(AppendTool("append_b"))
        return registry


async def child(scenario: str) -> int:
    permissions = PermissionManager(
        {
            "append_a": ToolPolicy(default=PermissionDecision.ALLOW),
            "append_b": ToolPolicy(default=PermissionDecision.ASK),
        },
        timeout_s=0,
    )

    async def handle(event: BaseModel) -> None:
        if isinstance(event, PermissionRequestedEvent):
            assert event.tool_use_id == "call-b"
            if scenario == "approval":
                Path("ready").touch()
                await asyncio.Event().wait()
            with Path("approvals.txt").open("a", encoding="utf-8") as stream:
                stream.write(f"{event.tool_use_id}\n")
            permissions.respond(event.tool_use_id, "allow_once")
            permissions.respond(event.tool_use_id, "allow_once")

    create = scenario != "resume"
    try:
        with RunCheckpoint.open(Path("runs") / RUN_ID, create=create) as checkpoint:
            context = None if create else checkpoint.load()
            if context is not None and context.is_done():
                print(context.result)
                return 0
            outcome = await TestRunner(scenario, permissions, handle).run_and_capture(
                "append two records",
                run_id=RUN_ID,
                checkpoint=checkpoint,
                resume_context=context,
            )
            assert outcome.status == "success"
            print(outcome.result)
    except ToolOutcomeUnknown as exc:
        print(exc)
        return 2
    return 0


def command(scenario: str) -> list[str]:
    return [sys.executable, str(Path(__file__).resolve()), scenario]


def worker_env() -> dict[str, str]:
    import kama_claude

    source = Path(kama_claude.__file__).resolve().parent.parent
    return {**os.environ, "PYTHONPATH": str(source)}


def interrupt(workspace: Path, scenario: str) -> None:
    with subprocess.Popen(
        command(scenario), cwd=workspace, env=worker_env(), stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True,
    ) as process:
        try:
            deadline = time.monotonic() + 45
            while not (workspace / "ready").is_file():
                if process.poll() is not None:
                    pytest.fail(process.communicate())
                if time.monotonic() >= deadline:
                    pytest.fail(f"Worker never reached {scenario}.")
                time.sleep(0.02)
            with pytest.raises(RunBusy):
                with RunCheckpoint.open(workspace / "runs" / RUN_ID):
                    pytest.fail("A second process gained access to the active run.")
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)


def resume(workspace: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command("resume"), cwd=workspace, env=worker_env(), text=True,
        capture_output=True, timeout=45,
    )


def test_restart_during_approval_executes_only_remaining_call(tmp_path: Path) -> None:
    interrupt(tmp_path, "approval")
    effects = tmp_path / "effects.txt"
    assert effects.read_text().splitlines() == ["append_a"]
    assert not (tmp_path / "approvals.txt").exists()

    result = resume(tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "finished"
    assert effects.read_text().splitlines() == ["append_a", "append_b"]
    assert (tmp_path / "approvals.txt").read_text().splitlines() == ["call-b"]

    assert resume(tmp_path).returncode == 0
    assert effects.read_text().splitlines() == ["append_a", "append_b"]


def test_restart_after_side_effect_blocks_automatic_reexecution(tmp_path: Path) -> None:
    interrupt(tmp_path, "side-effect")
    result = resume(tmp_path)
    assert result.returncode == 2, result.stderr
    assert "append_a (call-a) may have changed the workspace" in result.stdout
    assert (tmp_path / "effects.txt").read_text().splitlines() == ["append_a"]
    assert not (tmp_path / "approvals.txt").exists()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(child(sys.argv[1])))
