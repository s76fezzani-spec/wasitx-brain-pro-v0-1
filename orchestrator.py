"""Explicit, synchronous coordination through the existing Agent Runtime."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from agent_foundation import Permission
from agent_runtime import AgentRunStatus, AgentRuntime, RuntimeAction
from agent_task import AgentTask, TaskStatus, create_agent_task


class OrchestrationStatus(str, Enum):
    COMPLETED = "COMPLETED"
    BLOCKED = "BLOCKED"
    UNAUTHORIZED = "UNAUTHORIZED"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
    FAILED = "FAILED"
    INVALID_REQUEST = "INVALID_REQUEST"


@dataclass(frozen=True, slots=True)
class OrchestrationRequest:
    """One explicit Agent operation; this model performs no execution."""

    agent_id: str | None
    operation: str | RuntimeAction | Permission | None
    input_data: Mapping[str, Any] | None = None
    reason: str = ""


@dataclass(frozen=True, slots=True)
class OrchestrationResult:
    """Structured result for one orchestration attempt."""

    orchestration_id: str
    task_id: str | None
    agent_id: str | None
    operation: str | None
    status: OrchestrationStatus
    authorization: str
    result: Any
    reason: str
    timestamp: str
    task: AgentTask | None


class Orchestrator:
    """Coordinate only explicit operations supported by AgentRuntime."""

    def __init__(self, runtime: AgentRuntime) -> None:
        if not isinstance(runtime, AgentRuntime):
            raise ValueError("runtime must be an AgentRuntime instance.")
        self._runtime = runtime

    def create_task(self, request: OrchestrationRequest) -> AgentTask:
        """Create a validated task in its initial PENDING/PENDING state."""
        agent_id, operation, input_data, _ = self._validate_request(request)
        return create_agent_task(
            agent_id=agent_id,
            action=operation,
            input=input_data,
        )

    def orchestrate(self, request: OrchestrationRequest) -> OrchestrationResult:
        """Validate and invoke one request through AgentRuntime exactly once."""
        orchestration_id = f"ORCH-{uuid4().hex.upper()}"
        timestamp = _utc_timestamp()
        try:
            agent_id, operation, input_data, reason = self._validate_request(request)
        except (TypeError, ValueError) as exc:
            return self._result(
                orchestration_id=orchestration_id,
                timestamp=timestamp,
                status=OrchestrationStatus.INVALID_REQUEST,
                reason=str(exc),
                request=request,
            )

        try:
            task = create_agent_task(
                agent_id=agent_id,
                action=operation,
                input=input_data,
            )
        except ValueError as exc:
            return self._result(
                orchestration_id=orchestration_id,
                timestamp=timestamp,
                status=OrchestrationStatus.INVALID_REQUEST,
                reason=str(exc),
                agent_id=agent_id,
                operation=operation,
            )

        if not _is_runtime_operation(operation):
            task = _complete_task(
                task,
                status=TaskStatus.BLOCKED,
                authorization="PENDING",
                result=OrchestrationStatus.NOT_IMPLEMENTED.value,
            )
            return self._result(
                orchestration_id=orchestration_id,
                timestamp=timestamp,
                status=OrchestrationStatus.NOT_IMPLEMENTED,
                authorization="PENDING",
                result=None,
                reason=f"Operation {operation!r} is not supported by AgentRuntime.",
                agent_id=agent_id,
                operation=operation,
                task=task,
            )

        try:
            runtime_result = self._runtime.run(
                agent_id,
                operation,
                input_data,
                reason=reason,
            )
        except ValueError as exc:
            task = _complete_task(
                task,
                status=TaskStatus.BLOCKED,
                authorization="PENDING",
                result=OrchestrationStatus.INVALID_REQUEST.value,
            )
            return self._result(
                orchestration_id=orchestration_id,
                timestamp=timestamp,
                status=OrchestrationStatus.INVALID_REQUEST,
                reason=str(exc),
                agent_id=agent_id,
                operation=operation,
                task=task,
            )
        except Exception as exc:
            task = _complete_task(
                task,
                status=TaskStatus.FAILED,
                authorization="PENDING",
                result=OrchestrationStatus.FAILED.value,
            )
            return self._result(
                orchestration_id=orchestration_id,
                timestamp=timestamp,
                status=OrchestrationStatus.FAILED,
                reason=f"AgentRuntime failed: {exc}",
                agent_id=agent_id,
                operation=operation,
                task=task,
            )

        status, task_status = _map_runtime_status(runtime_result.status)
        authorization = (
            runtime_result.activity.authorization
            if runtime_result.activity is not None
            else "PENDING"
        )
        task = _complete_task(
            task,
            status=task_status,
            authorization=authorization,
            result=(
                runtime_result.result
                if status is OrchestrationStatus.COMPLETED
                else status.value
            ),
        )
        return self._result(
            orchestration_id=orchestration_id,
            timestamp=timestamp,
            status=status,
            authorization=authorization,
            result=runtime_result.result,
            reason=runtime_result.reason,
            agent_id=agent_id,
            operation=operation,
            task=task,
        )

    @staticmethod
    def _validate_request(
        request: OrchestrationRequest,
    ) -> tuple[str, str, dict[str, Any], str]:
        if not isinstance(request, OrchestrationRequest):
            raise TypeError("request must be an OrchestrationRequest instance.")
        if not isinstance(request.agent_id, str) or not request.agent_id.strip():
            raise ValueError("agent_id must be a non-empty string.")
        if isinstance(request.operation, Enum):
            operation = request.operation.value
        else:
            operation = request.operation
        if not isinstance(operation, str) or not operation.strip():
            raise ValueError("operation must be a non-empty string.")
        if request.input_data is None:
            input_data: dict[str, Any] = {}
        elif isinstance(request.input_data, Mapping):
            input_data = deepcopy(dict(request.input_data))
        else:
            raise ValueError("input_data must be a mapping or None.")
        if not isinstance(request.reason, str):
            raise ValueError("reason must be a string.")
        return request.agent_id.strip(), operation.strip(), input_data, request.reason

    @staticmethod
    def _result(
        *,
        orchestration_id: str,
        timestamp: str,
        status: OrchestrationStatus,
        reason: str,
        request: object = None,
        agent_id: str | None = None,
        operation: str | None = None,
        authorization: str = "PENDING",
        result: Any = None,
        task: AgentTask | None = None,
    ) -> OrchestrationResult:
        if isinstance(request, OrchestrationRequest):
            if agent_id is None and isinstance(request.agent_id, str):
                agent_id = request.agent_id
            raw_operation = request.operation
            if operation is None and raw_operation is not None:
                operation = (
                    raw_operation.value
                    if isinstance(raw_operation, Enum)
                    else raw_operation
                    if isinstance(raw_operation, str)
                    else None
                )
        safe_task = deepcopy(task)
        return OrchestrationResult(
            orchestration_id=orchestration_id,
            task_id=safe_task.task_id if safe_task is not None else None,
            agent_id=agent_id,
            operation=operation,
            status=status,
            authorization=authorization,
            result=deepcopy(result),
            reason=reason,
            timestamp=timestamp,
            task=safe_task,
        )


def _is_runtime_operation(operation: str) -> bool:
    return operation in RuntimeAction._value2member_map_ or operation in {
        permission.value for permission in Permission
    }


def _map_runtime_status(
    runtime_status: AgentRunStatus,
) -> tuple[OrchestrationStatus, TaskStatus]:
    if runtime_status is AgentRunStatus.COMPLETED:
        return OrchestrationStatus.COMPLETED, TaskStatus.COMPLETED
    if runtime_status is AgentRunStatus.BLOCKED:
        return OrchestrationStatus.UNAUTHORIZED, TaskStatus.BLOCKED
    if runtime_status is AgentRunStatus.NOT_IMPLEMENTED:
        return OrchestrationStatus.NOT_IMPLEMENTED, TaskStatus.BLOCKED
    return OrchestrationStatus.INVALID_REQUEST, TaskStatus.BLOCKED


def _complete_task(
    task: AgentTask,
    *,
    status: TaskStatus,
    authorization: str,
    result: Any,
) -> AgentTask:
    return replace(
        task,
        status=status,
        authorization=authorization,
        result=deepcopy(result),
        completed_at=_utc_timestamp(),
    )


def _utc_timestamp() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )
