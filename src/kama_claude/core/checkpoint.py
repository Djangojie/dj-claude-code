from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

from kama_claude.core.context import ExecutionContext
from kama_claude.core.llm.types import ToolCallBlock


class RunBusy(RuntimeError):
    pass


class ToolOutcomeUnknown(RuntimeError):
    def __init__(self, call: ToolCallBlock) -> None:
        super().__init__(
            f"{call.name} ({call.id}) may have changed the workspace. "
            "Check its effects before taking further action."
        )


@dataclass
class ToolStep:
    remaining: list[ToolCallBlock]
    context_pct: float
    executing: bool = False


class RunCheckpoint:
    """One committed snapshot per run. Event logs are independent of recovery."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._db = connection
        self.tool_step: ToolStep | None = None

    @classmethod
    @contextmanager
    def open(cls, run_dir: Path, *, create: bool = False) -> Iterator[RunCheckpoint]:
        if create:
            run_dir.mkdir(parents=True, exist_ok=False)
        checkpoint_path = run_dir / "checkpoint.sqlite3"
        if not create and not checkpoint_path.is_file():
            raise FileNotFoundError(f"No checkpoint at {checkpoint_path}")

        # Keep a separate transaction open as a process lock. The OS releases
        # it on exit, while checkpoints can still commit on the other database.
        with closing(sqlite3.connect(run_dir / "run-lock.sqlite3", timeout=0)) as lock:
            try:
                lock.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                    raise RunBusy("This run is already open in another process.") from exc
                raise
            with closing(sqlite3.connect(checkpoint_path)) as db:
                db.execute("PRAGMA synchronous = FULL")
                db.execute(
                    "CREATE TABLE IF NOT EXISTS checkpoint "
                    "(id INTEGER PRIMARY KEY, payload TEXT NOT NULL)"
                )
                yield cls(db)

    def save(self, context: ExecutionContext) -> None:
        context_payload = asdict(context)
        # Saved messages supersede the history that initially seeded them.
        del context_payload["prefill_messages"]
        snapshot = {
            "version": 1,
            "workspace": str(Path.cwd().resolve()),
            "context": context_payload,
            "tool_step": asdict(self.tool_step) if self.tool_step is not None else None,
        }
        with self._db:
            self._db.execute(
                "INSERT INTO checkpoint VALUES (1, ?) "
                "ON CONFLICT(id) DO UPDATE SET payload = excluded.payload",
                (json.dumps(snapshot, ensure_ascii=False),),
            )

    def load(self) -> ExecutionContext:
        row = self._db.execute("SELECT payload FROM checkpoint WHERE id = 1").fetchone()
        if row is None:
            raise ValueError("This run has no committed checkpoint.")
        snapshot = json.loads(row[0])
        if snapshot["version"] != 1:
            raise ValueError("Unsupported checkpoint version.")
        if Path(snapshot["workspace"]) != Path.cwd().resolve():
            raise ValueError(f"Resume from the original directory: {snapshot['workspace']}")
        step = snapshot["tool_step"]
        if step is not None:
            self.tool_step = ToolStep(
                remaining=[ToolCallBlock(**call) for call in step["remaining"]],
                context_pct=step["context_pct"],
                executing=step["executing"],
            )
        return ExecutionContext(**snapshot["context"])
