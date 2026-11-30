"""Local claim verification using the existing VerificationEngine."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from threading import Lock
from typing import Any
from uuid import uuid4

from agent_runtime import AgentRuntime, RuntimeAction
from data_access import DataAccessService
from data_store import DataStore
from guardian_runtime import GuardianDecision, GuardianRuntime
from human_gate_integration import (
    HumanDecision,
    HumanGateIntegration,
    HumanGateIntegrationResult,
    HumanGateStatus,
)
from orchestrator import (
    OrchestrationRequest,
    OrchestrationResult,
    OrchestrationStatus,
    Orchestrator,
)
from verification_engine import VerificationEngine


_CLAIM_STATUSES = frozenset(
    {"REPORTED", "VERIFIED", "CONFLICTING", "UNVERIFIED", "SUPERSEDED"}
)


@dataclass(frozen=True, slots=True)
class VerificationResult:
    """Immutable envelope carrying claims, evidence, governance, and history."""

    outcome: str
    party_id: str
    field: str
    status: str
    claims: tuple[dict[str, Any], ...]
    source: str | None
    source_type: str | None
    conflict: bool
    action: str
    confidence: float | None
    context: dict[str, Any]
    history: tuple[dict[str, Any], ...]
    reason: str
    guardian_decision: GuardianDecision | None
    orchestration_result: OrchestrationResult | None
    human_gate_result: HumanGateIntegrationResult | None


@dataclass(frozen=True, slots=True)
class _ReadOutcome:
    outcome: str
    context: dict[str, Any] | None
    reason: str
    guardian_decision: GuardianDecision | None
    orchestration_result: OrchestrationResult | None
    human_gate_result: HumanGateIntegrationResult | None


@dataclass(frozen=True, slots=True)
class _PendingReview:
    result: VerificationResult
    gate_request_id: str


class VerificationAgent:
    """AG-03 local verifier; it never mutates Party, Opportunity, or Evaluation."""

    agent_id = "AG-03"
    name = "WASITx Verification"

    def __init__(self, data_store: DataStore, *, human_gate_integration: HumanGateIntegration | None = None) -> None:
        if not isinstance(data_store, DataStore):
            raise ValueError("data_store must be a DataStore instance.")
        self._data_store = data_store
        self._data_access = DataAccessService(data_store)
        self._runtime = AgentRuntime(self._data_access)
        self._orchestrator = Orchestrator(self._runtime)
        self._guardian = GuardianRuntime(data_store)
        if human_gate_integration is not None and not isinstance(human_gate_integration, HumanGateIntegration):
            raise ValueError("human_gate_integration must be a HumanGateIntegration or None.")
        self._human_gate = human_gate_integration or HumanGateIntegration(
            self._guardian, self._orchestrator, data_store
        )
        self._engine = VerificationEngine()
        self._pending_reviews: dict[str, _PendingReview] = {}
        self._lock = Lock()

    def record_claim(
        self,
        party_id: str,
        field: str,
        value: Any,
        *,
        source: str,
        source_type: str,
        confidence: float | None = None,
        opportunity_id: str | None = None,
        agent_id: str = "AG-03",
    ) -> VerificationResult:
        """Append a new reported claim without modifying its Party record."""
        _validate_identifiers(party_id, field, opportunity_id)
        _validate_source(source, source_type)
        read = self._read_context(
            party_id,
            opportunity_id=opportunity_id,
            agent_id=agent_id,
        )
        if read.outcome != "COMPLETED" or read.context is None:
            return _result_from_read(
                party_id=party_id,
                field=field,
                read=read,
                status="UNVERIFIED",
                action="CONFIRMATION_REQUIRED",
            )
        if read.context.get("party") is None:
            return _result_from_read(
                party_id=party_id,
                field=field,
                read=read,
                status="UNVERIFIED",
                action="CONFIRMATION_REQUIRED",
                outcome="NOT_FOUND",
            )
        try:
            claim = self._engine.create_claim(
                value=deepcopy(value),
                source=source,
                source_type=source_type,
                confidence=confidence,
            )
            claim.update(
                {
                    "claim_id": f"VCL-{uuid4().hex.upper()}",
                    "party_id": party_id,
                    "opportunity_id": opportunity_id,
                    "field": field.strip(),
                    "status": "REPORTED",
                }
            )
            claim_record = self._data_store.create_record(
                record_id=claim["claim_id"],
                entity_type="verification_claims",
                data=claim,
                status="REPORTED",
                source=source.strip(),
            )
            event = self._append_event(
                party_id=party_id,
                opportunity_id=opportunity_id,
                field=field.strip(),
                action="CLAIM_RECORDED",
                status="REPORTED",
                claim_ids=[claim["claim_id"]],
                reason="A sourced claim was appended; no verification was inferred.",
            )
        except Exception as exc:
            return _result_from_read(
                party_id=party_id,
                field=field,
                read=read,
                status="UNVERIFIED",
                action="ERROR",
                outcome="ERROR",
                reason=f"Claim persistence failed: {type(exc).__name__}: {exc}",
            )
        claim_data = deepcopy(claim_record["data"])
        return self._result(
            outcome="COMPLETED",
            party_id=party_id,
            field=field.strip(),
            status="REPORTED",
            claims=(claim_data,),
            source=source.strip(),
            source_type=source_type.strip(),
            conflict=False,
            action="VERIFY_IF_REQUIRED",
            confidence=claim_data["confidence"],
            context=_context(party_id, opportunity_id),
            history=(
                *_event_data(read.context),
                deepcopy(event["data"]),
            ),
            reason="Claim appended as REPORTED; it was not marked VERIFIED.",
            read=read,
        )

    def verify(
        self,
        party_id: str,
        field: str,
        *,
        opportunity_id: str | None = None,
        agent_id: str = "AG-03",
        approved_gate_request_id: str | None = None,
        workflow_id: str | None = None,
    ) -> VerificationResult:
        """Compare persisted/local claims and request review when evidence needs it."""
        _validate_identifiers(party_id, field, opportunity_id)
        normalized_field = field.strip()
        read = self._read_context(
            party_id,
            opportunity_id=opportunity_id,
            agent_id=agent_id,
        )
        if read.outcome != "COMPLETED" or read.context is None:
            return _result_from_read(
                party_id=party_id,
                field=normalized_field,
                read=read,
                status="UNVERIFIED",
                action="CONFIRMATION_REQUIRED",
            )
        party_record = read.context.get("party")
        if not isinstance(party_record, Mapping):
            return _result_from_read(
                party_id=party_id,
                field=normalized_field,
                read=read,
                status="UNVERIFIED",
                action="CONFIRMATION_REQUIRED",
                outcome="NOT_FOUND",
            )

        claims = _claims_for_field(read.context, normalized_field)
        active_claims = [
            claim for claim in claims if claim["status"] != "SUPERSEDED"
        ]
        comparison_claims = [
            {key: deepcopy(value) for key, value in claim.items() if key != "status"}
            | {"status": claim["status"]}
            for claim in active_claims
        ]
        comparison = self._engine.compare_claims(
            normalized_field,
            comparison_claims,
        )
        if not active_claims:
            status = "UNVERIFIED"
            action = "CONFIRMATION_REQUIRED"
        elif comparison["status"] == "CONFLICTING":
            status = "CONFLICTING"
            action = "REQUEST_CURRENT_CONFIRMATION"
        elif any(claim["status"] == "VERIFIED" for claim in active_claims):
            status = "VERIFIED"
            action = "NO_ACTION_REQUIRED"
        else:
            status = "UNVERIFIED"
            action = "CONFIRMATION_REQUIRED"
        conflict = status == "CONFLICTING"
        confidence = _preserved_confidence(active_claims, conflict=conflict)
        history = list(_event_data(read.context))
        try:
            event = self._append_event(
                party_id=party_id,
                opportunity_id=opportunity_id,
                field=normalized_field,
                action="VERIFICATION_COMPLETED",
                status=status,
                claim_ids=[
                    claim["claim_id"]
                    for claim in claims
                    if claim["claim_id"]
                ],
                reason=action,
            )
        except Exception as exc:
            return self._result(
                outcome="ERROR",
                party_id=party_id,
                field=normalized_field,
                status=status,
                claims=tuple(claims),
                source=_single_source(claims),
                source_type=_single_source_type(claims),
                conflict=conflict,
                action="ERROR",
                confidence=confidence,
                context=_context(party_id, opportunity_id),
                history=tuple(history),
                reason=f"Verification history persistence failed: {type(exc).__name__}: {exc}",
                read=read,
            )
        history.append(deepcopy(event["data"]))

        review: _ReadOutcome | None = None
        if status in {"CONFLICTING", "UNVERIFIED"}:
            review = self._read_context(
                party_id,
                opportunity_id=opportunity_id,
                review_status=status,
                agent_id=agent_id,
                approved_gate_request_id=approved_gate_request_id,
                workflow_id=workflow_id,
            )
            if review.outcome == "ERROR":
                return self._result(
                    outcome="ERROR",
                    party_id=party_id,
                    field=normalized_field,
                    status=status,
                    claims=tuple(claims),
                    source=_single_source(claims),
                    source_type=_single_source_type(claims),
                    conflict=conflict,
                    action=action,
                    confidence=confidence,
                    context=_context(party_id, opportunity_id),
                    history=tuple(history),
                    reason=review.reason,
                    read=review,
                )
            gate_result = review.human_gate_result
            if gate_result is None:
                return self._result(
                    outcome="ERROR",
                    party_id=party_id,
                    field=normalized_field,
                    status=status,
                    claims=tuple(claims),
                    source=_single_source(claims),
                    source_type=_single_source_type(claims),
                    conflict=conflict,
                    action=action,
                    confidence=confidence,
                    context=_context(party_id, opportunity_id),
                    history=tuple(history),
                    reason="Human Gate returned no review result.",
                    read=review,
                )
            if gate_result.status is HumanGateStatus.PENDING:
                gate_id = gate_result.gate_request_id
                if gate_id is None:
                    return self._result(
                        outcome="ERROR",
                        party_id=party_id,
                        field=normalized_field,
                        status=status,
                        claims=tuple(claims),
                        source=_single_source(claims),
                        source_type=_single_source_type(claims),
                        conflict=conflict,
                        action=action,
                        confidence=confidence,
                        context=_context(party_id, opportunity_id),
                        history=tuple(history),
                        reason="Guardian escalated without a Human Gate request ID.",
                        read=review,
                    )
                event = self._append_event(
                    party_id=party_id,
                    opportunity_id=opportunity_id,
                    field=normalized_field,
                    action="HUMAN_REVIEW_REQUESTED",
                    status=status,
                    claim_ids=[claim["claim_id"] for claim in claims if claim["claim_id"]],
                    reason=f"Human Gate request: {gate_id}",
                )
                history.append(deepcopy(event["data"]))
                result = self._result(
                    outcome="PENDING",
                    party_id=party_id,
                    field=normalized_field,
                    status=status,
                    claims=tuple(claims),
                    source=_single_source(claims),
                    source_type=_single_source_type(claims),
                    conflict=conflict,
                    action=action,
                    confidence=confidence,
                    context=_context(party_id, opportunity_id),
                    history=tuple(history),
                    reason=review.reason,
                    read=review,
                )
                with self._lock:
                    self._pending_reviews[gate_id] = _PendingReview(result, gate_id)
                return result
            if gate_result.status is HumanGateStatus.FINAL_BLOCKED:
                return self._result(
                    outcome="BLOCKED",
                    party_id=party_id,
                    field=normalized_field,
                    status=status,
                    claims=tuple(claims),
                    source=_single_source(claims),
                    source_type=_single_source_type(claims),
                    conflict=conflict,
                    action=action,
                    confidence=confidence,
                    context=_context(party_id, opportunity_id),
                    history=tuple(history),
                    reason=review.reason,
                    read=review,
                )

        return self._result(
            outcome="COMPLETED",
            party_id=party_id,
            field=normalized_field,
            status=status,
            claims=tuple(claims),
            source=_single_source(claims),
            source_type=_single_source_type(claims),
            conflict=conflict,
            action=action,
            confidence=confidence,
            context=_context(party_id, opportunity_id),
            history=tuple(history),
            reason=(
                "Claims agree with an existing explicit verification status."
                if status == "VERIFIED"
                else action
            ),
            read=read,
        )

    def decide_human(
        self,
        gate_request_id: str,
        decision: HumanDecision,
        *,
        reason: str = "",
    ) -> VerificationResult:
        """Record a human review; approval only repeats the authorized read."""
        if not isinstance(gate_request_id, str) or not gate_request_id.strip():
            raise ValueError("gate_request_id must be a non-empty string.")
        with self._lock:
            pending = self._pending_reviews.get(gate_request_id)
        if pending is None:
            raise KeyError(f"Verification review {gate_request_id!r} is not pending.")
        try:
            gate_result = self._human_gate.decide(
                gate_request_id,
                decision,
                reason=reason,
            )
        except Exception as exc:
            return replace(
                pending.result,
                outcome="ERROR",
                reason=f"Human decision failed: {type(exc).__name__}: {exc}",
            )
        with self._lock:
            self._pending_reviews.pop(gate_request_id, None)
        try:
            event = self._append_event(
                party_id=pending.result.party_id,
                opportunity_id=pending.result.context.get("opportunity_id"),
                field=pending.result.field,
                action="HUMAN_REVIEW_DECISION",
                status=gate_result.status.value,
                claim_ids=[
                    claim["claim_id"]
                    for claim in pending.result.claims
                    if claim.get("claim_id")
                ],
                reason=reason or gate_result.reason,
            )
        except Exception as exc:
            return replace(
                pending.result,
                outcome="ERROR",
                reason=f"Human decision history persistence failed: {type(exc).__name__}: {exc}",
                guardian_decision=gate_result.guardian_decision,
                orchestration_result=gate_result.orchestration_result,
                human_gate_result=gate_result,
            )
        approved = gate_result.status is HumanGateStatus.FINAL_ALLOWED
        orchestration = gate_result.orchestration_result
        outcome = (
            "COMPLETED"
            if approved
            and orchestration is not None
            and orchestration.status is OrchestrationStatus.COMPLETED
            else "BLOCKED"
        )
        reason_text = (
            "Human review approved the read; claim statuses were not changed."
            if outcome == "COMPLETED"
            else gate_result.reason
        )
        return replace(
            pending.result,
            outcome=outcome,
            history=(*pending.result.history, deepcopy(event["data"])),
            reason=reason_text,
            guardian_decision=gate_result.guardian_decision,
            orchestration_result=orchestration,
            human_gate_result=gate_result,
        )

    def _read_context(
        self,
        party_id: str,
        *,
        opportunity_id: str | None = None,
        review_status: str | None = None,
        agent_id: str = "AG-03",
        approved_gate_request_id: str | None = None,
        workflow_id: str | None = None,
    ) -> _ReadOutcome:
        request_data: dict[str, Any] = {"party_id": party_id}
        if opportunity_id is not None:
            request_data["opportunity_id"] = opportunity_id
        if review_status is not None:
            request_data.update(
                {
                    "verification_review_required": True,
                    "verification_status": review_status,
                }
            )
        request = OrchestrationRequest(
            agent_id=agent_id,
            operation=RuntimeAction.GET_VERIFICATION_CONTEXT,
            input_data=request_data,
            reason="Read local Verification claims and history.",
        )
        try:
            gate_result = self._human_gate.submit(
                request,
                reason=(
                    f"Verification review required: {review_status}."
                    if review_status is not None
                    else "Read-only verification context retrieval."
                ),
                approved_gate_request_id=approved_gate_request_id,
                workflow_id=workflow_id,
            )
        except Exception as exc:
            return _ReadOutcome(
                outcome="ERROR",
                context=None,
                reason=f"Verification read failed: {type(exc).__name__}: {exc}",
                guardian_decision=None,
                orchestration_result=None,
                human_gate_result=None,
            )
        orchestration = gate_result.orchestration_result
        if gate_result.status is HumanGateStatus.PENDING:
            outcome = "PENDING"
            context = None
        elif orchestration is not None and orchestration.status in {
            OrchestrationStatus.FAILED,
            OrchestrationStatus.INVALID_REQUEST,
        }:
            outcome = "ERROR"
            context = None
        elif gate_result.status is HumanGateStatus.FINAL_BLOCKED:
            outcome = "BLOCKED"
            context = None
        elif orchestration is None:
            outcome = "ERROR"
            context = None
        elif orchestration.status is OrchestrationStatus.COMPLETED:
            if orchestration.result is None:
                outcome = "NOT_FOUND"
                context = None
            elif isinstance(orchestration.result, dict):
                outcome = "COMPLETED"
                context = deepcopy(orchestration.result)
            else:
                outcome = "ERROR"
                context = None
        else:
            outcome = "BLOCKED"
            context = None
        return _ReadOutcome(
            outcome=outcome,
            context=context,
            reason=(
                orchestration.reason
                if orchestration is not None
                else gate_result.reason
            ),
            guardian_decision=gate_result.guardian_decision,
            orchestration_result=orchestration,
            human_gate_result=gate_result,
        )

    def _append_event(
        self,
        *,
        party_id: str,
        opportunity_id: str | None,
        field: str,
        action: str,
        status: str,
        claim_ids: list[str],
        reason: str,
    ) -> dict[str, Any]:
        event_id = f"VEV-{uuid4().hex.upper()}"
        event_data = {
            "event_id": event_id,
            "timestamp": _utc_timestamp(),
            "party_id": party_id,
            "opportunity_id": opportunity_id,
            "field": field,
            "action": action,
            "status": status,
            "claim_ids": list(claim_ids),
            "reason": reason,
        }
        return self._data_store.create_record(
            record_id=event_id,
            entity_type="verification_events",
            data=event_data,
            status=status,
            source="Verification Agent",
        )

    @staticmethod
    def _result(
        *,
        outcome: str,
        party_id: str,
        field: str,
        status: str,
        claims: tuple[dict[str, Any], ...],
        source: str | None,
        source_type: str | None,
        conflict: bool,
        action: str,
        confidence: float | None,
        context: dict[str, Any],
        history: tuple[dict[str, Any], ...],
        reason: str,
        read: _ReadOutcome,
    ) -> VerificationResult:
        return VerificationResult(
            outcome=outcome,
            party_id=party_id,
            field=field,
            status=status,
            claims=tuple(deepcopy(claims)),
            source=source,
            source_type=source_type,
            conflict=conflict,
            action=action,
            confidence=confidence,
            context=deepcopy(context),
            history=tuple(deepcopy(history)),
            reason=reason,
            guardian_decision=deepcopy(read.guardian_decision),
            orchestration_result=deepcopy(read.orchestration_result),
            human_gate_result=deepcopy(read.human_gate_result),
        )


def _validate_identifiers(
    party_id: str,
    field: str,
    opportunity_id: str | None,
) -> None:
    if not isinstance(party_id, str) or not party_id.strip():
        raise ValueError("party_id must be a non-empty string.")
    if not isinstance(field, str) or not field.strip():
        raise ValueError("field must be a non-empty string.")
    if opportunity_id is not None and (
        not isinstance(opportunity_id, str) or not opportunity_id.strip()
    ):
        raise ValueError("opportunity_id must be a non-empty string or None.")


def _validate_source(source: str, source_type: str) -> None:
    if not isinstance(source, str) or not source.strip():
        raise ValueError("source must be a non-empty string.")
    if not isinstance(source_type, str) or not source_type.strip():
        raise ValueError("source_type must be a non-empty string.")


def _claims_for_field(
    context: Mapping[str, Any],
    field: str,
) -> list[dict[str, Any]]:
    claims: list[dict[str, Any]] = []
    party = context.get("party")
    party_data = party.get("data") if isinstance(party, Mapping) else None
    party_claims = party_data.get("claims") if isinstance(party_data, Mapping) else None
    embedded = party_claims.get(field, []) if isinstance(party_claims, Mapping) else []
    if isinstance(embedded, list):
        for claim in embedded:
            if isinstance(claim, Mapping) and "value" in claim:
                claims.append(_normalize_claim(claim, field))
    records = context.get("claims", [])
    if isinstance(records, list):
        for record in records:
            data = record.get("data") if isinstance(record, Mapping) else None
            if (
                isinstance(data, Mapping)
                and data.get("field") == field
                and "value" in data
            ):
                claims.append(_normalize_claim(data, field))
    return claims


def _normalize_claim(claim: Mapping[str, Any], field: str) -> dict[str, Any]:
    status = claim.get("status", claim.get("verification_status", "REPORTED"))
    if not isinstance(status, str) or status not in _CLAIM_STATUSES:
        status = "REPORTED"
    return {
        "claim_id": claim.get("claim_id"),
        "field": field,
        "value": deepcopy(claim["value"]),
        "source": claim.get("source"),
        "source_type": claim.get("source_type"),
        "status": status,
        "recorded_at": claim.get("recorded_at"),
        "confidence": claim.get("confidence"),
        "party_id": claim.get("party_id"),
        "opportunity_id": claim.get("opportunity_id"),
    }


def _event_data(context: Mapping[str, Any] | None) -> tuple[dict[str, Any], ...]:
    if context is None or not isinstance(context.get("events"), list):
        return ()
    events: list[dict[str, Any]] = []
    for record in context["events"]:
        data = record.get("data") if isinstance(record, Mapping) else None
        if isinstance(data, Mapping):
            events.append(deepcopy(dict(data)))
    return tuple(events)


def _single_source(claims: Sequence[Mapping[str, Any]]) -> str | None:
    values = {claim.get("source") for claim in claims}
    if len(values) != 1:
        return None
    value = next(iter(values))
    return value if isinstance(value, str) else None


def _single_source_type(claims: Sequence[Mapping[str, Any]]) -> str | None:
    values = {claim.get("source_type") for claim in claims}
    if len(values) != 1:
        return None
    value = next(iter(values))
    return value if isinstance(value, str) else None


def _preserved_confidence(
    claims: Sequence[Mapping[str, Any]],
    *,
    conflict: bool,
) -> float | None:
    if conflict or not claims:
        return None
    values = {claim.get("confidence") for claim in claims}
    if len(values) == 1:
        value = next(iter(values))
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return value
    return None


def _context(party_id: str, opportunity_id: str | None) -> dict[str, Any]:
    context: dict[str, Any] = {"party_id": party_id}
    if opportunity_id is not None:
        context["opportunity_id"] = opportunity_id
    return context


def _result_from_read(
    *,
    party_id: str,
    field: str,
    read: _ReadOutcome,
    status: str,
    action: str,
    outcome: str | None = None,
    reason: str | None = None,
) -> VerificationResult:
    context = {"party_id": party_id}
    return VerificationResult(
        outcome=outcome or read.outcome,
        party_id=party_id,
        field=field.strip(),
        status=status,
        claims=(),
        source=None,
        source_type=None,
        conflict=False,
        action=action,
        confidence=None,
        context=context,
        history=(),
        reason=reason or read.reason,
        guardian_decision=deepcopy(read.guardian_decision),
        orchestration_result=deepcopy(read.orchestration_result),
        human_gate_result=deepcopy(read.human_gate_result),
    )


def _utc_timestamp() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )
