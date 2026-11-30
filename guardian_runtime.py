"""Deterministic local governance decisions for existing WASITx Agents."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from agent_foundation import (
    HUMAN_APPROVAL_REQUIREMENTS,
    ActivityRecord,
    AgentRegistry,
    AutonomyLevel,
    Permission,
    create_activity_record,
)
from agent_runtime import AgentRuntime, RuntimeAction
from data_store import DataStore


class GuardianDecisionType(str, Enum):
    ALLOW = "ALLOW"
    BLOCK = "BLOCK"
    ESCALATE = "ESCALATE"


@dataclass(frozen=True, slots=True)
class GuardianDecision:
    """Immutable governance outcome for one explicit Agent action."""

    decision_id: str
    agent_id: str | None
    action: str | None
    decision: GuardianDecisionType
    reason: str
    timestamp: str
    authorization_status: str
    human_approval_required: bool
    task_id: str | None
    orchestration_id: str | None
    activity: ActivityRecord


class GuardianRuntime:
    """Evaluate governance without executing or authorizing business actions."""

    def __init__(
        self,
        data_store: DataStore,
        registry: AgentRegistry | None = None,
    ) -> None:
        if not isinstance(data_store, DataStore):
            raise ValueError("data_store must be a DataStore instance.")
        if registry is not None and not isinstance(registry, AgentRegistry):
            raise ValueError("registry must be an AgentRegistry instance or None.")
        self._data_store = data_store
        self._registry = registry or AgentRegistry()

    def evaluate(
        self,
        agent_id: str | None,
        action: str | RuntimeAction | Permission | None,
        input_data: Mapping[str, Any] | None = None,
        *,
        task_id: str | None = None,
        orchestration_id: str | None = None,
    ) -> GuardianDecision:
        """Return and persist one ALLOW, BLOCK, or ESCALATE decision."""
        normalized_agent = _optional_text(agent_id, "agent_id")
        normalized_action = _action_name(action)
        normalized_task_id = _optional_text(task_id, "task_id")
        normalized_orchestration_id = _optional_text(
            orchestration_id,
            "orchestration_id",
        )
        if input_data is not None and not isinstance(input_data, Mapping):
            raise ValueError("input_data must be a mapping or None.")
        request_data = dict(input_data) if input_data is not None else {}

        decision, authorization_status, human_required, reason = self._decide(
            normalized_agent,
            normalized_action,
            request_data,
        )
        decision_id = f"GDEC-{uuid4().hex.upper()}"
        timestamp = _utc_timestamp()
        activity_reason = _audit_reason(
            decision_id=decision_id,
            agent_id=normalized_agent,
            reason=reason,
            task_id=normalized_task_id,
            orchestration_id=normalized_orchestration_id,
        )
        activity = create_activity_record(
            agent_id="AG-06",
            action=normalized_action or "MISSING_ACTION",
            authorization=f"GUARDIAN:{authorization_status}",
            result=decision.value,
            reason=activity_reason,
        )
        self._data_store.create_activity(activity)

        return GuardianDecision(
            decision_id=decision_id,
            agent_id=normalized_agent,
            action=normalized_action,
            decision=decision,
            reason=reason,
            timestamp=timestamp,
            authorization_status=authorization_status,
            human_approval_required=human_required,
            task_id=normalized_task_id,
            orchestration_id=normalized_orchestration_id,
            activity=activity,
        )

    def _decide(
        self,
        agent_id: str | None,
        action: str | None,
        input_data: Mapping[str, Any],
    ) -> tuple[GuardianDecisionType, str, bool, str]:
        if agent_id is None:
            return (
                GuardianDecisionType.BLOCK,
                "DENIED",
                False,
                "agent_id is required; default-deny applies.",
            )
        agent = self._registry.get_agent(agent_id)
        if agent is None:
            return (
                GuardianDecisionType.BLOCK,
                "DENIED",
                False,
                f"Unknown Agent ID {agent_id!r}; default-deny applies.",
            )
        if action is None:
            return (
                GuardianDecisionType.BLOCK,
                "DENIED",
                False,
                "action is required; default-deny applies.",
            )

        required_permission = _required_permission(action, input_data)
        if required_permission is None:
            return (
                GuardianDecisionType.BLOCK,
                "DENIED",
                False,
                f"Unknown action {action!r}; default-deny applies.",
            )

        try:
            runtime_action = RuntimeAction(action)
        except ValueError:
            runtime_action = None
        if runtime_action is not None:
            try:
                AgentRuntime._arguments(runtime_action, input_data)
            except ValueError as exc:
                return (
                    GuardianDecisionType.BLOCK,
                    "DENIED",
                    False,
                    f"Action input is incomplete or invalid: {exc}",
                )
        if "verification_review_required" in input_data and not isinstance(
            input_data["verification_review_required"],
            bool,
        ):
            return (
                GuardianDecisionType.BLOCK,
                "DENIED",
                False,
                "verification_review_required must be a boolean.",
            )

        try:
            requested_permission = Permission(action)
        except ValueError:
            requested_permission = None

        if requested_permission in HUMAN_APPROVAL_REQUIREMENTS:
            # Escalation requests human review; it does not grant Agent permission.
            return (
                GuardianDecisionType.ESCALATE,
                "PENDING_HUMAN",
                True,
                "This action requires human approval; Guardian cannot authorize it.",
            )

        if not self._registry.can(agent_id, required_permission):
            return (
                GuardianDecisionType.BLOCK,
                "DENIED",
                False,
                f"Agent {agent_id} does not have {required_permission.value} permission.",
            )

        required_autonomy = _required_autonomy(required_permission)
        if agent.autonomy_level < required_autonomy:
            return (
                GuardianDecisionType.BLOCK,
                "DENIED",
                False,
                (
                    f"Agent {agent_id} autonomy level "
                    f"{agent.autonomy_level.name} is below the required "
                    f"{required_autonomy.name} level."
                ),
            )

        if input_data.get("verification_review_required", False):
            verification_status = input_data.get("verification_status")
            if (
                agent_id == "AG-03"
                and action == RuntimeAction.GET_VERIFICATION_CONTEXT.value
                and isinstance(verification_status, str)
                and verification_status in {"CONFLICTING", "UNVERIFIED"}
            ):
                return (
                    GuardianDecisionType.ESCALATE,
                    "PENDING_HUMAN",
                    True,
                    (
                        "Verification evidence requires human review; "
                        "approval does not grant Runtime permission."
                    ),
                )
            return (
                GuardianDecisionType.BLOCK,
                "DENIED",
                False,
                "Invalid verification review escalation context.",
            )

        return (
            GuardianDecisionType.ALLOW,
            "AUTHORIZED",
            False,
            f"Agent {agent_id} has the required {required_permission.value} permission.",
        )


def _required_permission(
    action: str,
    input_data: Mapping[str, Any],
) -> Permission | None:
    try:
        runtime_action = RuntimeAction(action)
    except ValueError:
        try:
            return Permission(action)
        except ValueError:
            return None
    try:
        return AgentRuntime._required_permission(runtime_action, input_data)
    except ValueError:
        return None


def _required_autonomy(permission: Permission) -> AutonomyLevel:
    if permission in {Permission.READ_DATA, Permission.READ_HISTORY}:
        return AutonomyLevel.READ
    if permission in {
        Permission.ANALYZE,
        Permission.SEARCH_INTERNAL,
        Permission.PREPARE_MESSAGE,
        Permission.BLOCK_ACTION,
        Permission.ESCALATE_TO_HUMAN,
    }:
        return AutonomyLevel.PREPARE_ANALYZE
    return AutonomyLevel.CONTROLLED_ACTION


def _action_name(action: str | RuntimeAction | Permission | None) -> str | None:
    if isinstance(action, Enum):
        action = action.value
    if action is None:
        return None
    if not isinstance(action, str) or not action.strip():
        return None
    return action.strip()


def _optional_text(value: str | None, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string or None.")
    return value.strip()


def _audit_reason(
    *,
    decision_id: str,
    agent_id: str | None,
    reason: str,
    task_id: str | None,
    orchestration_id: str | None,
) -> str:
    parts = [
        f"Decision: {decision_id}.",
        f"Evaluated agent: {agent_id or 'MISSING'}.",
    ]
    if task_id is not None:
        parts.append(f"Task: {task_id}.")
    if orchestration_id is not None:
        parts.append(f"Orchestration: {orchestration_id}.")
    parts.append(reason)
    return " ".join(parts)


def _utc_timestamp() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )
