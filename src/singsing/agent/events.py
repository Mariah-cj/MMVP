"""Agent 追加式 JSONL 事件账本、断点续跑追踪、C-7 消耗记录与工程快照管理。"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

EventStatus = Literal["started", "succeeded", "degraded", "retried", "failed", "skipped"]


class AgentEvent(BaseModel):
    """单条 Agent 调度事件（追加写入 agent_events.jsonl）。"""

    timestamp: float = Field(default_factory=time.time)
    run_id: str = ""
    step_id: str
    checkpoint: str = ""
    status: EventStatus
    backend: str = ""
    model: str = ""
    estimated_tokens: int = Field(default=0, ge=0)
    estimated_cost_usd: float = Field(default=0.0, ge=0.0)
    metrics: dict[str, Any] = Field(default_factory=dict)
    message: str = ""


class EventLedger:
    """工程级持久化 JSONL 事件账本（严禁记录 API Key 或宿主私人绝对路径）。"""

    def __init__(self, project_dir: Path | str) -> None:
        self.proj_dir = Path(project_dir).resolve()
        self.path = self.proj_dir / "agent_events.jsonl"

    def record(self, event: AgentEvent) -> AgentEvent:
        self.proj_dir.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(event.model_dump_json() + "\n")
        return event

    def read_all(self) -> list[AgentEvent]:
        if not self.path.exists():
            return []
        events: list[AgentEvent] = []
        for ln in self.path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = ln.strip()
            if not line:
                continue
            try:
                events.append(AgentEvent.model_validate_json(line))
            except Exception:
                continue
        return events

    def completed_steps(self) -> set[str]:
        """返回最近一次状态为已完成的步骤集合，用于断点续跑跳过。"""
        latest: dict[str, EventStatus] = {}
        for ev in self.read_all():
            latest[ev.step_id] = ev.status
        done_states = {"succeeded", "degraded", "skipped"}
        return {step for step, st in latest.items() if st in done_states}

    def cost_summary(self) -> dict[str, Any]:
        """汇总按模型统计的调用次数、估算 Token 与估算费用（满足 C-7 账本要求）。"""
        by_model: dict[str, dict[str, Any]] = {}
        total_calls = 0
        total_tokens = 0
        total_cost = 0.0
        for ev in self.read_all():
            if not ev.model:
                continue
            total_calls += 1
            total_tokens += ev.estimated_tokens
            total_cost += ev.estimated_cost_usd
            slot = by_model.setdefault(
                ev.model,
                {"calls": 0, "estimated_tokens": 0, "estimated_cost_usd": 0.0},
            )
            slot["calls"] += 1
            slot["estimated_tokens"] += ev.estimated_tokens
            slot["estimated_cost_usd"] = round(slot["estimated_cost_usd"] + ev.estimated_cost_usd, 6)
        return {
            "total_calls": total_calls,
            "total_tokens": total_tokens,
            "total_cost_usd": round(total_cost, 6),
            "by_model": by_model,
        }

    def recent_events(self, limit: int = 30) -> list[dict[str, Any]]:
        events = self.read_all()
        return [e.model_dump(mode="json") for e in events[-limit:]]


class SnapshotStore:
    """project.json 轻量快照仓库，用于修改前保护与后续回退。"""

    def __init__(self, project_dir: Path | str, *, max_keep: int = 12) -> None:
        self.proj_dir = Path(project_dir).resolve()
        self.snap_dir = self.proj_dir / ".agent_snapshots"
        self.max_keep = max_keep

    def save_snapshot(self, label: str = "auto") -> str | None:
        pj = self.proj_dir / "project.json"
        if not pj.exists():
            return None
        self.snap_dir.mkdir(parents=True, exist_ok=True)
        safe_label = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in label)[:24] or "auto"
        ts = int(time.time() * 1000)
        dst = self.snap_dir / f"{ts}_{safe_label}.json"
        shutil.copy2(pj, dst)

        all_snaps = sorted(self.snap_dir.glob("*.json"))
        for old in all_snaps[: max(0, len(all_snaps) - self.max_keep)]:
            old.unlink(missing_ok=True)
        return dst.relative_to(self.proj_dir).as_posix()

    def list_snapshots(self) -> list[str]:
        if not self.snap_dir.exists():
            return []
        return [p.name for p in sorted(self.snap_dir.glob("*.json"), reverse=True)]

    def restore_latest(self) -> bool:
        if not self.snap_dir.exists():
            return False
        snaps = sorted(self.snap_dir.glob("*.json"))
        if not snaps:
            return False
        latest = snaps[-1]
        shutil.copy2(latest, self.proj_dir / "project.json")
        latest.unlink(missing_ok=True)
        return True

    def restore_named(self, name: str) -> bool:
        """把指定名称的拍板前快照恢复为 project.json，并消费该快照。"""
        if not name or "/" in name or "\\" in name:
            return False
        src = self.snap_dir / name
        if not src.is_file() or src.parent != self.snap_dir:
            return False
        shutil.copy2(src, self.proj_dir / "project.json")
        src.unlink(missing_ok=True)
        return True
