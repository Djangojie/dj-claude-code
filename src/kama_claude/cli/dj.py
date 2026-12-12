from __future__ import annotations

import argparse
import asyncio
import re
import sqlite3
import sys
from pathlib import Path

from pydantic import BaseModel

from kama_claude.cli.commands.run import StdoutPrinter
from kama_claude.core.bus.events import PermissionRequestedEvent
from kama_claude.core.checkpoint import RunBusy, RunCheckpoint, ToolOutcomeUnknown
from kama_claude.core.config import get_config
from kama_claude.core.permissions.manager import PermissionManager
from kama_claude.core.runner import AgentRunner
from kama_claude.core.runs import new_run_id

_RUN_ID = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}")


async def _execute(command: str, value: str) -> int:
    create = command == "run"
    run_id = new_run_id() if create else value
    if _RUN_ID.fullmatch(run_id) is None:
        raise ValueError("Invalid run ID.")
    runs_dir = Path.home() / ".dj-claude" / "runs"
    with RunCheckpoint.open(runs_dir / run_id, create=create) as checkpoint:
        print(f"Run ID: {run_id}", flush=True)
        context = None if create else checkpoint.load()
        if context is not None and context.is_done():
            print(context.result or context.reason or context.status)
            return 0 if context.status == "success" else 1

        config = get_config()
        permission_manager = PermissionManager(timeout_s=0)
        printer = StdoutPrinter()

        async def on_event(event: BaseModel) -> None:
            await printer.handle(event.model_dump())
            if isinstance(event, PermissionRequestedEvent):
                try:
                    answer = input(
                        f"Allow {event.tool_name} ({event.param_preview}) once? [y/N] "
                    )
                except EOFError:
                    answer = ""
                decision = "allow_once" if answer.strip().lower() in {"y", "yes"} else "deny_once"
                permission_manager.respond(event.tool_use_id, decision)

        runner = AgentRunner(
            config,
            runs_dir=runs_dir,
            permission_manager=permission_manager,
            extra_handlers=[on_event],
        )
        outcome = await runner.run_and_capture(
            value if context is None else context.goal,
            run_id=run_id,
            checkpoint=checkpoint,
            resume_context=context,
        )
        if outcome.result:
            print(outcome.result)
        if outcome.reason:
            print(outcome.reason, file=sys.stderr)
        return 0 if outcome.status == "success" else 1


def main() -> None:
    parser = argparse.ArgumentParser(prog="dj-claude", description="DJ Claude Code")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="Start a recoverable run").add_argument("value", metavar="GOAL")
    commands.add_parser("resume", help="Resume a prior run").add_argument("value", metavar="RUN_ID")
    args = parser.parse_args()
    try:
        code = asyncio.run(_execute(args.command, args.value))
    except ToolOutcomeUnknown as exc:
        print(f"Needs confirmation: {exc}", file=sys.stderr)
        code = 2
    except (RunBusy, ValueError, OSError, sqlite3.Error) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        code = 1
    except KeyboardInterrupt:
        code = 130
    raise SystemExit(code)


if __name__ == "__main__":
    main()
