"""Common in-memory task model for future Agent orchestration."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from agent_foundation import get_agent


class TaskStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"


@dataclass(slots=True)
class AgentTask:
    """A validated task record; lifecycle execution is handled elsewhere."""

    task_id: str
    agent_id: str
    opportunity_id: str | None
    party_id: str | None
    action: str
    input: dict[str, Any]
    result: Any
    status: TaskStatus
    authorization: str
    created_at: str
    completed_at: str | None

    def __post_init__(self) -> None:
        self.task_id = _required_text(self.task_id, "task_id")
        if get_agent(self.agent_id) is None:
            raise ValueError(f"Unknown Agent ID: {self.agent_id!r}.")
        self.opportunity_id = _optional_text(
            self.opportunity_id,
            "opportunity_id",
        )
        self.party_id = _optional_text(self.party_id, "party_id")
        self.action = _required_text(self.action, "action")
        if not isinstance(self.input, Mapping):
            raise ValueError("input must be a mapping.")
        self.input = deepcopy(dict(self.input))
        if isinstance(self.status, str):
            try:
                self.status = TaskStatus(self.status)
            except ValueError as exc:
                raise ValueError(f"Unsupported task status: {self.status!r}.") from exc
        if not isinstance(self.status, TaskStatus):
            raise ValueError("status must be a TaskStatus.")
        self.authorization = _required_text(
            self.authorization,
            "authorization",
        )
        self.created_at = _required_text(self.created_at, "created_at")
        self.completed_at = _optional_text(self.completed_at, "completed_at")


def create_agent_task(
    *,
    agent_id: str,
    action: str,
    input: Mapping[str, Any],
    opportunity_id: str | None = None,
    party_id: str | None = None,
    result: Any = None,
    status: TaskStatus = TaskStatus.PENDING,
    authorization: str = "PENDING",
) -> AgentTask:
    """Create a task model without executing or persisting any work."""
    if not isinstance(input, Mapping):
        raise ValueError("input must be a mapping.")
    now = _utc_timestamp()
    return AgentTask(
        task_id=f"TASK-{uuid4().hex.upper()}",
        agent_id=agent_id,
        opportunity_id=opportunity_id,
        party_id=party_id,
        action=action,
        input=dict(input),
        result=deepcopy(result),
        status=status,
        authorization=authorization,
        created_at=now,
        completed_at=now if status == TaskStatus.COMPLETED else None,
    )


def _required_text(value: str, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string.")
    return value.strip()


def _optional_text(value: str | None, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string or None.")
    return value.strip()


def _utc_timestamp() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )
