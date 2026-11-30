"""Explicitly invoked, local automation over the approved workflow API."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from hashlib import sha256
from typing import Any, cast

from data_store import DataStore
from workflow_coordinator import (
    SixAgentWorkflowCoordinator,
    WorkflowRequest,
    WorkflowResult,
    WorkflowState,
)


class TriggerType(str, Enum):
    MANUAL_START = "MANUAL_START"
    QUALIFIED_OPPORTUNITY_READY = "QUALIFIED_OPPORTUNITY_READY"
    WORKFLOW_RESUME = "WORKFLOW_RESUME"
    HUMAN_APPROVAL_AVAILABLE = "HUMAN_APPROVAL_AVAILABLE"


class AutomationState(str, Enum):
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    HOLD = "HOLD"
    BLOCKED = "BLOCKED"
    ESCALATE = "ESCALATE"
    HUMAN_APPROVAL = "HUMAN_APPROVAL"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
    DUPLICATE = "DUPLICATE"


@dataclass(frozen=True, slots=True)
class AutomationTrigger:
    """A local event explicitly supplied by a caller; never a scheduled job."""

    trigger_id: str
    trigger_type: TriggerType | str
    source: str
    reason: str
    opportunity_id: str | None = None
    workflow_id: str | None = None
    created_at: str = field(default_factory=lambda: _utc_timestamp())
    context: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AutomationRun:
    """Detached metadata for one explicit automation invocation."""

    run_id: str
    trigger_id: str
    workflow_id: str | None
    start_time: str
    end_time: str | None
    state: AutomationState
    result: Mapping[str, Any]
    reason: str
    attempt: int


class AutomationEngine:
    """Run supported triggers once through SixAgentWorkflowCoordinator."""

    _SUPPORTED_TRIGGERS = frozenset(
        {TriggerType.MANUAL_START, TriggerType.QUALIFIED_OPPORTUNITY_READY}
    )

    def __init__(
        self,
        data_store: DataStore,
        coordinator: SixAgentWorkflowCoordinator | None = None,
        *,
        max_attempts: int = 1,
    ) -> None:
        if not isinstance(data_store, DataStore):
            raise ValueError("data_store must be a DataStore instance.")
        if coordinator is not None and not callable(getattr(coordinator, "run", None)):
            raise ValueError("coordinator must expose run().")
        if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or max_attempts < 1:
            raise ValueError("max_attempts must be a positive integer.")
        self._data_store = data_store
        self._coordinator = coordinator or SixAgentWorkflowCoordinator(data_store)
        self._max_attempts = max_attempts

    def execute(
        self,
        trigger: AutomationTrigger,
        request: WorkflowRequest | None = None,
        *,
        attempt: int = 1,
    ) -> AutomationRun:
        """Handle one trigger safely; a repeated trigger never re-executes."""
        now = _utc_timestamp()
        validation_error = _validate_trigger(trigger)
        trigger_id = (
            trigger.trigger_id
            if isinstance(trigger, AutomationTrigger)
            and isinstance(trigger.trigger_id, str)
            else "INVALID"
        )
        run_id = _run_id(trigger_id)
        if validation_error:
            return _result(
                run_id, trigger_id, None, now, AutomationState.BLOCKED,
                {"code": "INVALID_TRIGGER"}, validation_error, attempt,
            )
        if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
            return _result(
                run_id, trigger_id, None, now, AutomationState.BLOCKED,
                {"code": "INVALID_ATTEMPT"}, "attempt must be a positive integer.", attempt if isinstance(attempt, int) else 0,
            )
        if attempt > 1:
            limit_reached = attempt > self._max_attempts
            return _result(
                run_id, trigger_id, trigger.workflow_id, now, AutomationState.BLOCKED,
                {
                    "code": "MAX_ATTEMPTS_EXCEEDED" if limit_reached else "RETRY_NOT_SUPPORTED",
                    "limit": min(self._max_attempts, 1),
                },
                "Automation v0.1 does not retry; no workflow was executed.", attempt,
            )

        record_data = _trigger_metadata(trigger, now, attempt)
        try:
            self._data_store.create_record(
                run_id,
                "automation_runs",
                {**record_data, "result": {"code": "IN_PROGRESS"}},
                AutomationState.RUNNING.value,
                "WASITx Automation Engine",
            )
        except ValueError:
            return self._duplicate_result(run_id, trigger_id, attempt)
        except Exception as exc:
            return _result(
                run_id, trigger_id, trigger.workflow_id, now, AutomationState.BLOCKED,
                {"code": "PERSISTENCE_FAILED"},
                f"Automation run could not be persisted: {type(exc).__name__}.", attempt,
            )

        state = AutomationState.HOLD
        workflow_id = trigger.workflow_id
        result_data: dict[str, Any] = {"code": "NOT_EXECUTED"}
        reason = "Trigger did not satisfy execution conditions."
        try:
            trigger_type = _trigger_type(trigger.trigger_type)
            if trigger_type is TriggerType.HUMAN_APPROVAL_AVAILABLE:
                exists = bool(workflow_id and self._data_store.record_exists(workflow_id))
                if not exists:
                    state = AutomationState.HOLD
                    result_data = {"code": "UNKNOWN_WORKFLOW"}
                    reason = "The referenced workflow does not exist."
                else:
                    inspect_method = getattr(self._coordinator, "inspect_resume", None)
                    if not callable(inspect_method):
                        state = AutomationState.NOT_IMPLEMENTED
                        result_data = {"code": "RESUME_INSPECTION_UNAVAILABLE"}
                        reason = "The configured Coordinator does not expose inspect_resume()."
                    else:
                        inspection_result = inspect_method(workflow_id)
                        if not isinstance(inspection_result, Mapping):
                            state = AutomationState.BLOCKED
                            result_data = {"code": "INVALID_RESUME_INSPECTION"}
                            reason = "Coordinator returned an invalid resume inspection."
                        else:
                            inspection = cast(Mapping[str, Any], inspection_result)
                            eligibility = inspection.get("eligibility", "NOT_RESUMABLE")
                            state = AutomationState.HUMAN_APPROVAL if eligibility == "WAITING_HUMAN" else (AutomationState.HOLD if eligibility == "RESUMABLE" else AutomationState.BLOCKED)
                            result_data = {"code": eligibility, **inspection, "executed": False}
                            reason = str(inspection.get("reason", "Human approval availability inspected; no resume was invoked."))
            elif trigger_type is TriggerType.WORKFLOW_RESUME:
                exists = bool(workflow_id and self._data_store.record_exists(workflow_id))
                if not exists:
                    state = AutomationState.HOLD
                    result_data = {"code": "UNKNOWN_WORKFLOW"}
                    reason = "The referenced workflow does not exist."
                else:
                    resume_method = getattr(self._coordinator, "resume", None)
                    if not callable(resume_method):
                        state = AutomationState.NOT_IMPLEMENTED
                        result_data = {"code": "RESUME_API_UNAVAILABLE"}
                        reason = "The configured Coordinator does not expose durable resume()."
                        resume_result = None
                    else:
                        resume_result = resume_method(
                            workflow_id, resume_request_id=trigger.trigger_id, automation_run_id=run_id
                        )
                    if isinstance(resume_result, Mapping):
                        eligibility = resume_result.get("eligibility", "NOT_RESUMABLE")
                        workflow_state = resume_result.get("workflow_state", eligibility)
                        state = {
                            "COMPLETED": AutomationState.COMPLETED,
                            "BLOCKED": AutomationState.BLOCKED,
                            "HOLD": AutomationState.HOLD,
                            "WAITING_HUMAN": AutomationState.HUMAN_APPROVAL,
                            "PAUSED": AutomationState.HOLD,
                        }.get(workflow_state, AutomationState.HOLD)
                        result_data = {"code": eligibility, **dict(resume_result)}
                        reason = str(resume_result.get("reason", "Durable Resume completed."))
            elif trigger_type not in self._SUPPORTED_TRIGGERS:
                state = AutomationState.NOT_IMPLEMENTED
                result_data = {"code": "UNSUPPORTED_TRIGGER"}
                reason = "This trigger type is not supported by Automation v0.1."
            elif request is None or not isinstance(request, WorkflowRequest):
                state = AutomationState.HOLD
                result_data = {"code": "WORKFLOW_REQUEST_REQUIRED"}
                reason = "A WorkflowRequest is required; automation will not invent request facts."
            elif not trigger.opportunity_id or request.opportunity_id != trigger.opportunity_id:
                state = AutomationState.HOLD
                result_data = {"code": "OPPORTUNITY_CONTEXT_MISMATCH"}
                reason = "Trigger and workflow request must identify the same opportunity."
            elif trigger_type is TriggerType.QUALIFIED_OPPORTUNITY_READY and not self._is_qualified(
                trigger.opportunity_id
            ):
                state = AutomationState.HOLD
                result_data = {"code": "OPPORTUNITY_NOT_QUALIFIED"}
                reason = "The existing opportunity is not in a qualified/review state."
            else:
                workflow_result = self._coordinator.run(request)
                if not isinstance(workflow_result, WorkflowResult):
                    state = AutomationState.BLOCKED
                    result_data = {"code": "INVALID_COORDINATOR_RESULT"}
                    reason = "Coordinator returned an unsupported result shape."
                else:
                    workflow_id = workflow_result.workflow_id
                    state = _map_state(workflow_result.state)
                    result_data = {
                        "workflow_state": workflow_result.state.value,
                        "current_stage": workflow_result.current_stage,
                    }
                    reason = workflow_result.reason
        except Exception as exc:
            state = AutomationState.BLOCKED
            result_data = {"code": "SAFE_FAILURE", "error_type": type(exc).__name__}
            reason = f"Automation stopped safely: {type(exc).__name__}."

        finished = _utc_timestamp()
        data = {
            **record_data,
            "workflow_id": workflow_id,
            "end_time": finished,
            "result": result_data,
            "reason": reason,
        }
        try:
            self._data_store.update_record(
                run_id,
                data=data,
                status=state.value,
                source="WASITx Automation Engine",
            )
        except Exception as exc:
            return _result(
                run_id, trigger_id, workflow_id, now, AutomationState.BLOCKED,
                {"code": "PERSISTENCE_FAILED"},
                f"Automation outcome could not be persisted: {type(exc).__name__}.", attempt,
            )
        return _result(run_id, trigger_id, workflow_id, now, state, result_data, reason, attempt, finished)

    def get_run(self, run_id: str) -> AutomationRun:
        """Read persisted automation metadata without resuming any action."""
        record = self._data_store.get_record(run_id)
        if record.get("entity_type") != "automation_runs":
            raise KeyError(f"Automation run {run_id!r} does not exist.")
        data = record["data"]
        return AutomationRun(
            run_id=record["record_id"],
            trigger_id=data["trigger_id"],
            workflow_id=data.get("workflow_id"),
            start_time=data["start_time"],
            end_time=data.get("end_time"),
            state=AutomationState(record["status"]),
            result=deepcopy(data.get("result", {})),
            reason=data.get("reason", ""),
            attempt=data["attempt"],
        )

    def _is_qualified(self, opportunity_id: str) -> bool:
        try:
            record = self._data_store.get_record(opportunity_id)
        except KeyError:
            return False
        return (
            record.get("entity_type") == "opportunities"
            and record.get("status") in {"QUALIFIED", "OPPORTUNITY REVIEW"}
        )

    def _duplicate_result(self, run_id: str, trigger_id: str, attempt: int) -> AutomationRun:
        try:
            previous = self.get_run(run_id)
            reason = "Duplicate trigger; the persisted run was not executed again."
            state = AutomationState.DUPLICATE
            prior_result = {"previous_state": previous.state.value, **dict(previous.result)}
            workflow_id = previous.workflow_id
            started = previous.start_time
            ended = previous.end_time
        except Exception:
            state = AutomationState.BLOCKED
            reason = "A run with this trigger already exists; it was not re-executed."
            prior_result = {"code": "EXISTING_RUN_UNAVAILABLE"}
            workflow_id = None
            started = _utc_timestamp()
            ended = None
        return _result(run_id, trigger_id, workflow_id, started, state, prior_result, reason, attempt, ended)


def _validate_trigger(trigger: object) -> str | None:
    if not isinstance(trigger, AutomationTrigger):
        return "trigger must be an AutomationTrigger instance."
    for name in ("trigger_id", "source", "reason", "created_at"):
        value = getattr(trigger, name)
        if not isinstance(value, str) or not value.strip():
            return f"{name} must be a non-empty string."
    if trigger.opportunity_id is not None and (
        not isinstance(trigger.opportunity_id, str) or not trigger.opportunity_id.strip()
    ):
        return "opportunity_id must be a non-empty string or None."
    if trigger.workflow_id is not None and (
        not isinstance(trigger.workflow_id, str) or not trigger.workflow_id.strip()
    ):
        return "workflow_id must be a non-empty string or None."
    if not isinstance(trigger.context, Mapping):
        return "context must be a mapping."
    try:
        _trigger_type(trigger.trigger_type)
    except (TypeError, ValueError):
        return "trigger_type is unknown."
    return None


def _trigger_type(value: TriggerType | str) -> TriggerType:
    if isinstance(value, TriggerType):
        return value
    if not isinstance(value, str):
        raise TypeError("trigger_type must be a string or TriggerType.")
    return TriggerType(value)


def _run_id(trigger_id: str) -> str:
    digest = sha256(trigger_id.encode("utf-8", errors="replace")).hexdigest()[:32].upper()
    return f"AUTO-{digest}"


def _trigger_metadata(trigger: AutomationTrigger, started: str, attempt: int) -> dict[str, Any]:
    return {
        "trigger_id": trigger.trigger_id,
        "trigger_type": _trigger_type(trigger.trigger_type).value,
        "opportunity_id": trigger.opportunity_id,
        "workflow_id": trigger.workflow_id,
        "created_at": trigger.created_at,
        "source": trigger.source,
        "reason": trigger.reason,
        "start_time": started,
        "end_time": None,
        "attempt": attempt,
    }


def _map_state(state: WorkflowState) -> AutomationState:
    mapping = {
        WorkflowState.COMPLETED: AutomationState.COMPLETED,
        WorkflowState.HOLD: AutomationState.HOLD,
        WorkflowState.BLOCKED: AutomationState.BLOCKED,
        WorkflowState.ESCALATE: AutomationState.ESCALATE,
        WorkflowState.HUMAN_APPROVAL: AutomationState.HUMAN_APPROVAL,
    }
    return mapping.get(state, AutomationState.HOLD)


def _result(
    run_id: str,
    trigger_id: str,
    workflow_id: str | None,
    started: str,
    state: AutomationState,
    result: Mapping[str, Any],
    reason: str,
    attempt: int,
    ended: str | None = None,
) -> AutomationRun:
    return AutomationRun(
        run_id=run_id,
        trigger_id=trigger_id,
        workflow_id=workflow_id,
        start_time=started,
        end_time=ended,
        state=state,
        result=deepcopy(dict(result)),
        reason=reason,
        attempt=attempt,
    )


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
