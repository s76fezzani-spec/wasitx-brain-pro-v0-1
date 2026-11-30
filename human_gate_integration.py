"""Explicit Human Gate flow layered over Guardian and Orchestrator."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from threading import Lock
from typing import Any

from agent_foundation import ActivityRecord, create_activity_record, get_agent
from data_store import DataStore
from guardian_runtime import GuardianDecision, GuardianDecisionType, GuardianRuntime
from human_gate import HumanGate
from orchestrator import (
    OrchestrationRequest,
    OrchestrationResult,
    OrchestrationStatus,
    Orchestrator,
)


class HumanDecision(str, Enum):
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class HumanGateStatus(str, Enum):
    PENDING = "PENDING"
    FINAL_ALLOWED = "FINAL_ALLOWED"
    FINAL_BLOCKED = "FINAL_BLOCKED"


@dataclass(frozen=True, slots=True)
class HumanGateIntegrationResult:
    """Immutable outcome of a Guardian/Human Gate/Runtime decision flow."""

    gate_request_id: str | None
    agent_id: str | None
    action: str | None
    status: HumanGateStatus
    guardian_decision: GuardianDecision
    human_decision: HumanDecision | None
    orchestration_result: OrchestrationResult | None
    reason: str
    timestamp: str
    activity: ActivityRecord


@dataclass(frozen=True, slots=True)
class _PendingRequest:
    request: OrchestrationRequest
    guardian_decision: GuardianDecision
    opportunity_id: str | None
    party_id: str | None
    reason: str


class HumanGateIntegration:
    """Route Guardian outcomes to stop, execution, or explicit human review."""

    def __init__(
        self,
        guardian: GuardianRuntime,
        orchestrator: Orchestrator,
        data_store: DataStore,
        human_gate: HumanGate | None = None,
        *,
        durable_state: bool = False,
    ) -> None:
        if not isinstance(guardian, GuardianRuntime):
            raise ValueError("guardian must be a GuardianRuntime instance.")
        if not isinstance(orchestrator, Orchestrator):
            raise ValueError("orchestrator must be an Orchestrator instance.")
        if not isinstance(data_store, DataStore):
            raise ValueError("data_store must be a DataStore instance.")
        if human_gate is not None and not isinstance(human_gate, HumanGate):
            raise ValueError("human_gate must be a HumanGate instance or None.")
        if not isinstance(durable_state, bool):
            raise ValueError("durable_state must be a boolean.")
        self._guardian = guardian
        self._orchestrator = orchestrator
        self._data_store = data_store
        self._human_gate = human_gate or HumanGate()
        self._durable_state = durable_state
        self._pending: dict[str, _PendingRequest] = {}
        self._lock = Lock()
        if self._durable_state:
            self._restore_pending_records()

    def submit(
        self,
        request: OrchestrationRequest,
        *,
        reason: str = "",
        approved_gate_request_id: str | None = None,
        workflow_id: str | None = None,
    ) -> HumanGateIntegrationResult:
        """Evaluate Guardian first; never execute while a request is pending."""
        copied_request = _copy_request(request)
        input_data = copied_request.input_data or {}
        opportunity_id = _context_id(input_data, "opportunity_id")
        party_id = _context_id(input_data, "party_id")
        agent_id = copied_request.agent_id
        action = _action_name(copied_request.operation)
        guardian_decision = self._guardian.evaluate(
            agent_id,
            copied_request.operation,
            input_data,
        )
        if guardian_decision.decision is GuardianDecisionType.BLOCK:
            event_reference = f"BLOCK-{guardian_decision.decision_id}"
            activity = self._record_event(
                action="HUMAN_GATE_FINAL",
                agent_id=agent_id,
                operation=action,
                event="BLOCKED",
                reason=reason or guardian_decision.reason,
                guardian_decision=guardian_decision,
                human_decision=None,
                final_status=HumanGateStatus.FINAL_BLOCKED,
                opportunity_id=opportunity_id,
                party_id=party_id,
                gate_request_id=event_reference,
            )
            return self._result(
                request_id=None,
                request=copied_request,
                guardian_decision=guardian_decision,
                status=HumanGateStatus.FINAL_BLOCKED,
                human_decision=None,
                orchestration_result=None,
                reason=guardian_decision.reason,
                activity=activity,
            )

        if guardian_decision.decision is GuardianDecisionType.ESCALATE:
            if approved_gate_request_id and self._durable_state:
                try:
                    approved = self._data_store.get_record(approved_gate_request_id)
                except KeyError:
                    approved = None
                if (
                    approved is not None
                    and approved.get("entity_type") == "human_gate_requests"
                    and approved.get("status") == HumanDecision.APPROVED.value
                    and approved["data"].get("execution_status") == "NOT_EXECUTED"
                    and approved["data"].get("workflow_id") == workflow_id
                    and approved["data"].get("agent_id") == agent_id
                    and approved["data"].get("action") == action
                    and approved["data"].get("opportunity_id") == opportunity_id
                    and approved["data"].get("party_id") == party_id
                    and all(
                        approved["data"].get("safe_context_reference", {}).get(key) == input_data.get(key)
                        for key in ("verification_review_required", "verification_status")
                        if key in input_data
                    )
                ):
                    execution_claim = self._data_store.compare_and_update_record(
                        approved_gate_request_id,
                        approved["version"],
                        HumanDecision.APPROVED.value,
                        {"execution_status": "EXECUTING", "execution_attempted_at": _utc_timestamp()},
                        HumanDecision.APPROVED.value,
                        "WASITx Human Gate Integration",
                    )
                    if execution_claim is None:
                        activity = self._record_event(
                            action="HUMAN_GATE_FINAL", agent_id=agent_id, operation=action,
                            event="BLOCKED", reason="Approved gate was already claimed or changed.",
                            guardian_decision=guardian_decision, human_decision=HumanDecision.APPROVED,
                            final_status=HumanGateStatus.FINAL_BLOCKED,
                            opportunity_id=opportunity_id, party_id=party_id,
                            gate_request_id=approved_gate_request_id,
                        )
                        return self._result(
                            request_id=approved_gate_request_id, request=copied_request,
                            guardian_decision=guardian_decision, status=HumanGateStatus.FINAL_BLOCKED,
                            human_decision=HumanDecision.APPROVED, orchestration_result=None,
                            reason="Approved gate was already claimed or changed.", activity=activity,
                        )
                    orchestration_result = self._orchestrator.orchestrate(copied_request)
                    outcome = "EXECUTED" if orchestration_result.status is OrchestrationStatus.COMPLETED else "BLOCKED"
                    self._data_store.compare_and_update_record(
                        approved_gate_request_id,
                        execution_claim["version"],
                        HumanDecision.APPROVED.value,
                        {"execution_status": outcome},
                        HumanDecision.APPROVED.value,
                        "WASITx Human Gate Integration",
                    )
                    self._record_event(
                        action="HUMAN_GATE_RUNTIME_RESULT", agent_id=agent_id, operation=action,
                        event=outcome, reason=orchestration_result.reason,
                        guardian_decision=guardian_decision, human_decision=HumanDecision.APPROVED,
                        final_status=None, opportunity_id=opportunity_id, party_id=party_id,
                        gate_request_id=approved_gate_request_id,
                    )
                    return self._finish(
                        request_reference=approved_gate_request_id,
                        gate_request_id=approved_gate_request_id,
                        request=copied_request,
                        guardian_decision=guardian_decision,
                        human_decision=HumanDecision.APPROVED,
                        orchestration_result=orchestration_result,
                        opportunity_id=opportunity_id,
                        party_id=party_id,
                        reason=reason or guardian_decision.reason,
                    )
            gate_request = self._human_gate.request_approval(
                guardian_decision=guardian_decision,
                agent_id=agent_id or "",
                action=action or "",
                opportunity_id=opportunity_id,
                party_id=party_id,
                reason=reason or guardian_decision.reason,
            )
            request_id = gate_request["request_id"]
            if self._durable_state:
                self._data_store.create_record(
                    request_id,
                    "human_gate_requests",
                    {
                        **gate_request,
                        "workflow_id": None,
                        "automation_run_id": None,
                        "guardian_decision_reference": guardian_decision.decision_id,
                        "guardian_decision_reason": guardian_decision.reason,
                        "actor_reference": None,
                        "actor_identity_verified": False,
                        "safe_context_reference": {
                            key: value
                            for key, value in (("opportunity_id", opportunity_id), ("party_id", party_id))
                            if value is not None
                        } | {
                            key: value for key, value in input_data.items()
                            if key in {"verification_review_required", "verification_status"}
                            and isinstance(value, (str, bool))
                        },
                        "replayable_after_restart": False,
                    },
                    "PENDING",
                    "WASITx Human Gate Integration",
                )
            activity = self._record_event(
                action="HUMAN_GATE_PENDING",
                agent_id=agent_id,
                operation=action,
                event="PENDING",
                reason=reason or guardian_decision.reason,
                guardian_decision=guardian_decision,
                human_decision=None,
                final_status=HumanGateStatus.PENDING,
                opportunity_id=opportunity_id,
                party_id=party_id,
                gate_request_id=request_id,
            )
            with self._lock:
                self._pending[request_id] = _PendingRequest(
                    request=copied_request,
                    guardian_decision=guardian_decision,
                    opportunity_id=opportunity_id,
                    party_id=party_id,
                    reason=reason or guardian_decision.reason,
                )
            return self._result(
                request_id=request_id,
                request=copied_request,
                guardian_decision=guardian_decision,
                status=HumanGateStatus.PENDING,
                human_decision=None,
                orchestration_result=None,
                reason="Human approval is pending; the operation was not executed.",
                activity=activity,
            )

        orchestration_result = self._orchestrator.orchestrate(copied_request)
        event_reference = f"FLOW-{guardian_decision.decision_id}"
        return self._finish(
            request_reference=event_reference,
            gate_request_id=None,
            request=copied_request,
            guardian_decision=guardian_decision,
            human_decision=None,
            orchestration_result=orchestration_result,
            opportunity_id=opportunity_id,
            party_id=party_id,
            reason=reason or guardian_decision.reason,
        )

    def decide(
        self,
        gate_request_id: str,
        decision: HumanDecision,
        *,
        reason: str = "",
        actor_reference: str | None = None,
    ) -> HumanGateIntegrationResult:
        """Record one human decision; approval still passes through Runtime."""
        if not isinstance(gate_request_id, str) or not gate_request_id.strip():
            raise ValueError("gate_request_id must be a non-empty string.")
        if actor_reference is not None and not isinstance(actor_reference, str):
            raise ValueError("actor_reference must be a string or None.")
        try:
            human_decision = HumanDecision(decision)
        except (TypeError, ValueError) as exc:
            raise ValueError("decision must be APPROVED or REJECTED.") from exc

        with self._lock:
            pending = self._pending.get(gate_request_id)
            if pending is None:
                raise KeyError(
                    f"Human Gate request {gate_request_id!r} is not pending."
                )
            self._record_event(
                action="HUMAN_GATE_DECISION",
                agent_id=pending.request.agent_id,
                operation=_action_name(pending.request.operation),
                event=human_decision.value,
                reason=reason or pending.reason,
                guardian_decision=pending.guardian_decision,
                human_decision=human_decision,
                final_status=None,
                opportunity_id=pending.opportunity_id,
                party_id=pending.party_id,
                gate_request_id=gate_request_id,
            )
            gate_decision = self._human_gate.decide_request(
                gate_request_id,
                approved=human_decision is HumanDecision.APPROVED,
                reason=reason,
                actor_reference=actor_reference,
            )
            human_decision = HumanDecision(gate_decision["human_decision"])
            del self._pending[gate_request_id]
            if self._durable_state:
                self._data_store.update_record(
                    gate_request_id,
                    data={
                        "status": human_decision.value,
                        "human_decision": human_decision.value,
                        "decision_reason": reason,
                        "actor_reference": actor_reference,
                        "actor_identity_verified": False,
                        "decided_at": gate_decision["timestamp"],
                    },
                    status=human_decision.value,
                    source="WASITx Human Gate Integration",
                )

        if human_decision is HumanDecision.REJECTED:
            final_activity = self._record_event(
                action="HUMAN_GATE_FINAL",
                agent_id=pending.request.agent_id,
                operation=_action_name(pending.request.operation),
                event="FINAL_BLOCKED",
                reason=reason or "Human rejected the request.",
                guardian_decision=pending.guardian_decision,
                human_decision=human_decision,
                final_status=HumanGateStatus.FINAL_BLOCKED,
                opportunity_id=pending.opportunity_id,
                party_id=pending.party_id,
                gate_request_id=gate_request_id,
            )
            return self._result(
                request_id=gate_request_id,
                request=pending.request,
                guardian_decision=pending.guardian_decision,
                status=HumanGateStatus.FINAL_BLOCKED,
                human_decision=human_decision,
                orchestration_result=None,
                reason=reason or "Human rejected the request; operation was not executed.",
                activity=final_activity,
            )

        orchestration_result = self._orchestrator.orchestrate(pending.request)
        return self._finish(
            request=pending.request,
            guardian_decision=pending.guardian_decision,
            human_decision=human_decision,
            orchestration_result=orchestration_result,
            opportunity_id=pending.opportunity_id,
            party_id=pending.party_id,
            reason=reason or pending.reason,
            request_reference=gate_request_id,
            gate_request_id=gate_request_id,
        )

    def get_pending_request_ids(self) -> tuple[str, ...]:
        """Return a stable immutable snapshot of outstanding gate requests."""
        with self._lock:
            return tuple(sorted(self._pending))

    def record_decision(
        self,
        gate_request_id: str,
        decision: HumanDecision,
        *,
        reason: str = "",
        actor_reference: str | None = None,
    ) -> dict[str, Any]:
        """Persist a one-time human decision without executing the gated action."""
        if not isinstance(gate_request_id, str) or not gate_request_id.strip():
            raise ValueError("gate_request_id must be a non-empty string.")
        try:
            decision = HumanDecision(decision)
        except (TypeError, ValueError) as exc:
            raise ValueError("decision must be APPROVED or REJECTED.") from exc
        if not isinstance(reason, str):
            raise ValueError("reason must be a string.")
        if actor_reference is not None and not isinstance(actor_reference, str):
            raise ValueError("actor_reference must be a string or None.")

        record = self._data_store.get_record(gate_request_id)
        if record.get("entity_type") != "human_gate_requests":
            raise KeyError(f"Human Gate request {gate_request_id!r} does not exist.")
        current = record.get("status")
        if current in {HumanDecision.APPROVED.value, HumanDecision.REJECTED.value}:
            if current == decision.value:
                return deepcopy(record["data"])
            raise ValueError("A final Human Gate decision cannot be reversed.")
        if current != "PENDING":
            raise ValueError(f"Human Gate request is not pending: {current}.")

        now = _utc_timestamp()
        data = {
            "status": decision.value,
            "human_decision": decision.value,
            "decision_reason": reason,
            "actor_reference": actor_reference,
            "actor_identity_verified": False,
            "decided_at": now,
            "execution_status": "NOT_EXECUTED",
        }
        updated = self._data_store.compare_and_update_record(
            gate_request_id,
            record["version"],
            current,
            data,
            decision.value,
            "WASITx Human Gate Integration",
        )
        if updated is None:
            latest = self._data_store.get_record(gate_request_id)
            if latest.get("status") == decision.value:
                return deepcopy(latest["data"])
            raise ValueError("Human Gate decision lost a concurrent update; no decision was overwritten.")
        request_data = updated["data"]
        activity = create_activity_record(
            agent_id=request_data["agent_id"],
            action="HUMAN_GATE_DECISION",
            authorization=(
                f"GUARDIAN:ESCALATE;HUMAN:{decision.value};RUNTIME:NOT_EXECUTED"
            ),
            result=decision.value,
            reason=(
                f"Gate request: {gate_request_id}. "
                f"Guardian decision ID: {request_data['guardian_decision_reference']}. "
                f"Actor reference (unverified): {actor_reference or 'UNSPECIFIED'}. "
                f"{reason}"
            ),
            opportunity_id=request_data.get("opportunity_id"),
            party_id=request_data.get("party_id"),
        )
        self._data_store.create_activity(activity)
        return deepcopy(request_data)

    def link_workflow(
        self,
        gate_request_id: str,
        workflow_id: str,
        *,
        pending_kind: str,
        automation_run_id: str | None = None,
    ) -> dict[str, Any]:
        """Attach durable workflow references without copying business facts."""
        if not isinstance(gate_request_id, str) or not gate_request_id.strip():
            raise ValueError("gate_request_id must be a non-empty string.")
        if not isinstance(workflow_id, str) or not workflow_id.strip():
            raise ValueError("workflow_id must be a non-empty string.")
        if not isinstance(pending_kind, str) or not pending_kind.strip():
            raise ValueError("pending_kind must be a non-empty string.")
        data: dict[str, Any] = {"workflow_id": workflow_id, "pending_kind": pending_kind}
        if automation_run_id is not None:
            data["automation_run_id"] = automation_run_id
        return self._data_store.update_record(
            gate_request_id,
            data=data,
            source="WASITx Human Gate Integration",
        )

    def list_pending_requests(self) -> list[dict[str, Any]]:
        """Return pending durable request metadata without executing it."""
        return self._data_store.list_records(
            entity_type="human_gate_requests",
            status="PENDING",
        )

    def _restore_pending_records(self) -> None:
        """Restore Human Gate visibility only; action inputs are never replayed."""
        for record in self._data_store.list_records(
            entity_type="human_gate_requests",
            status="PENDING",
        ):
            data = record.get("data", {})
            request = {
                key: data.get(key)
                for key in (
                    "request_id", "guardian_decision", "guardian_decision_id",
                    "agent_id", "action", "opportunity_id", "party_id",
                    "reason", "status", "human_decision", "timestamp",
                )
            }
            self._human_gate.restore_pending_request(request)

    def _finish(
        self,
        *,
        request_reference: str,
        gate_request_id: str | None,
        request: OrchestrationRequest,
        guardian_decision: GuardianDecision,
        human_decision: HumanDecision | None,
        orchestration_result: OrchestrationResult,
        opportunity_id: str | None,
        party_id: str | None,
        reason: str,
    ) -> HumanGateIntegrationResult:
        final_status = (
            HumanGateStatus.FINAL_ALLOWED
            if orchestration_result.status is OrchestrationStatus.COMPLETED
            else HumanGateStatus.FINAL_BLOCKED
        )
        activity = self._record_event(
            action="HUMAN_GATE_FINAL",
            agent_id=request.agent_id,
            operation=_action_name(request.operation),
            event=final_status.value,
            reason=reason,
            guardian_decision=guardian_decision,
            human_decision=human_decision,
            final_status=final_status,
            opportunity_id=opportunity_id,
            party_id=party_id,
            gate_request_id=request_reference,
            runtime_authorization=orchestration_result.authorization,
        )
        return self._result(
            request_id=gate_request_id,
            request=request,
            guardian_decision=guardian_decision,
            status=final_status,
            human_decision=human_decision,
            orchestration_result=orchestration_result,
            reason=(
                orchestration_result.reason
                if final_status is HumanGateStatus.FINAL_BLOCKED
                else "Operation completed under Runtime authorization."
            ),
            activity=activity,
        )

    def _record_event(
        self,
        *,
        action: str,
        agent_id: str | None,
        operation: str | None,
        event: str,
        reason: str,
        guardian_decision: GuardianDecision,
        human_decision: HumanDecision | None,
        final_status: HumanGateStatus | None,
        opportunity_id: str | None,
        party_id: str | None,
        gate_request_id: str,
        runtime_authorization: str | None = None,
    ) -> ActivityRecord:
        agent_definition = get_agent(agent_id) if agent_id is not None else None
        actor_agent_id = (
            agent_definition.agent_id
            if agent_definition is not None
            else "AG-06"
        )
        activity = create_activity_record(
            agent_id=actor_agent_id,
            action=action,
            authorization=_authorization_summary(
                guardian_decision=guardian_decision,
                human_decision=human_decision,
                final_status=final_status,
                runtime_authorization=runtime_authorization,
            ),
            result=event,
            reason=_audit_reason(
                gate_request_id=gate_request_id,
                operation=operation,
                reason=reason,
                guardian_decision=guardian_decision,
                human_decision=human_decision,
                final_status=final_status,
            ),
            opportunity_id=opportunity_id,
            party_id=party_id,
        )
        return self._data_store.create_activity(activity)

    @staticmethod
    def _result(
        *,
        request_id: str | None,
        request: OrchestrationRequest,
        guardian_decision: GuardianDecision,
        status: HumanGateStatus,
        human_decision: HumanDecision | None,
        orchestration_result: OrchestrationResult | None,
        reason: str,
        activity: ActivityRecord,
    ) -> HumanGateIntegrationResult:
        return HumanGateIntegrationResult(
            gate_request_id=request_id,
            agent_id=request.agent_id,
            action=_action_name(request.operation),
            status=status,
            guardian_decision=guardian_decision,
            human_decision=human_decision,
            orchestration_result=deepcopy(orchestration_result),
            reason=reason,
            timestamp=_utc_timestamp(),
            activity=activity,
        )


def _copy_request(request: OrchestrationRequest) -> OrchestrationRequest:
    if not isinstance(request, OrchestrationRequest):
        raise ValueError("request must be an OrchestrationRequest instance.")
    if request.input_data is not None and not isinstance(request.input_data, Mapping):
        raise ValueError("request input_data must be a mapping or None.")
    return OrchestrationRequest(
        agent_id=request.agent_id,
        operation=request.operation,
        input_data=deepcopy(dict(request.input_data or {})),
        reason=request.reason,
    )


def _context_id(input_data: Mapping[str, Any], key: str) -> str | None:
    value = input_data.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()


def _action_name(action: object) -> str | None:
    value = getattr(action, "value", action)
    return value if isinstance(value, str) else None


def _audit_reason(
    *,
    gate_request_id: str,
    operation: str | None,
    reason: str,
    guardian_decision: GuardianDecision,
    human_decision: HumanDecision | None,
    final_status: HumanGateStatus | None,
) -> str:
    values = [
        f"Gate request: {gate_request_id}.",
        f"Action: {operation or 'MISSING_ACTION'}.",
        f"Guardian decision: {guardian_decision.decision.value}.",
        f"Guardian decision ID: {guardian_decision.decision_id}.",
    ]
    if human_decision is not None:
        values.append(f"Human decision: {human_decision.value}.")
    if final_status is not None:
        values.append(f"Final status: {final_status.value}.")
    if reason:
        values.append(f"Reason: {reason}")
    values.append(f"Event timestamp: {_utc_timestamp()}.")
    return " ".join(values)


def _authorization_summary(
    *,
    guardian_decision: GuardianDecision,
    human_decision: HumanDecision | None,
    final_status: HumanGateStatus | None,
    runtime_authorization: str | None,
) -> str:
    values = [f"GUARDIAN:{guardian_decision.decision.value}"]
    if human_decision is not None:
        values.append(f"HUMAN:{human_decision.value}")
    elif final_status is HumanGateStatus.PENDING:
        values.append("HUMAN:PENDING")
    if runtime_authorization is not None:
        values.append(f"RUNTIME:{runtime_authorization}")
    return ";".join(values)


def _utc_timestamp() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )
