"""Durable, explicitly processed local workflow events (Automation v0.3)."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from hashlib import sha256
import json
from typing import Any

from agent_foundation import create_activity_record
from automation_engine import (
    AutomationEngine,
    AutomationTrigger,
    TriggerType,
)
from data_store import DataStore
from workflow_coordinator import SixAgentWorkflowCoordinator


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


class EventType(str, Enum):
    EMAIL_RECEIVED = "EMAIL_RECEIVED"
    OPPORTUNITY_QUALIFIED = "OPPORTUNITY_QUALIFIED"
    VERIFICATION_UPDATED = "VERIFICATION_UPDATED"
    EVALUATION_UPDATED = "EVALUATION_UPDATED"
    HUMAN_APPROVAL_AVAILABLE = "HUMAN_APPROVAL_AVAILABLE"
    WORKFLOW_PAUSED = "WORKFLOW_PAUSED"
    WORKFLOW_RESUME_REQUESTED = "WORKFLOW_RESUME_REQUESTED"
    QUALIFIED_OPPORTUNITY_READY = "QUALIFIED_OPPORTUNITY_READY"  # v0.1 compatibility


class EventStatus(str, Enum):
    RECEIVED = "RECEIVED"
    VALIDATED = "VALIDATED"
    RECORDED = "RECORDED"
    MAPPED = "MAPPED"
    UNMAPPED = "UNMAPPED"
    AMBIGUOUS = "AMBIGUOUS"
    ELIGIBLE = "ELIGIBLE"
    HELD = "HELD"
    STALE = "STALE"
    REJECTED = "REJECTED"
    PROCESSED = "PROCESSED"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class WorkflowEvent:
    """Minimal event envelope; payload supports references and versions only."""

    event_type: EventType | str
    source: str
    idempotency_key: str
    payload: Mapping[str, Any] = field(default_factory=dict)
    workflow_id: str | None = None
    opportunity_id: str | None = None
    automation_run_id: str | None = None
    correlation_id: str | None = None
    created_at: str = field(default_factory=_utc_timestamp)
    schema_version: int = 1


class EventEngine:
    """Persist and inspect events; only an explicit resume event can resume."""

    _VERSIONED_TYPES = frozenset({
        EventType.OPPORTUNITY_QUALIFIED,
        EventType.VERIFICATION_UPDATED,
        EventType.EVALUATION_UPDATED,
        EventType.QUALIFIED_OPPORTUNITY_READY,
    })

    def __init__(
        self,
        data_store: DataStore,
        coordinator: SixAgentWorkflowCoordinator | None = None,
        automation: AutomationEngine | None = None,
    ) -> None:
        if not isinstance(data_store, DataStore):
            raise ValueError("data_store must be a DataStore instance.")
        self._store = data_store
        self._coordinator = coordinator or SixAgentWorkflowCoordinator(data_store)
        self._automation = automation or AutomationEngine(data_store, self._coordinator)

    def record_event(self, event: WorkflowEvent) -> dict[str, Any]:
        """Validate and atomically persist by (source, idempotency_key)."""
        normalized = _normalize_event(event)
        event_id = _event_id(normalized["source"], normalized["idempotency_key"])
        payload_fingerprint = _fingerprint(normalized)
        data = {
            **normalized,
            "event_id": event_id,
            "payload_fingerprint": payload_fingerprint,
            "received_at": _utc_timestamp(),
            "status": EventStatus.RECORDED.value,
            "result_code": "RECORDED",
            "reason": "Validated and durably recorded; no event is processed automatically.",
            "lifecycle": ["RECEIVED", "VALIDATED", "RECORDED"],
        }
        try:
            record = self._store.create_record(
                event_id, "events", data, EventStatus.RECORDED.value, "WASITx Event Engine"
            )
            self._audit(record["data"], "RECORDED", "Event durably recorded.")
            return record["data"]
        except ValueError:
            try:
                existing = self._store.get_record(event_id)
            except Exception:
                raise
            existing_data = existing.get("data", {})
            if existing.get("entity_type") != "events":
                return _event_result(event_id, "IDEMPOTENCY_CONFLICT", "Key collides with a non-event record.")
            if existing_data.get("payload_fingerprint") != payload_fingerprint:
                return _event_result(event_id, "IDEMPOTENCY_CONFLICT", "The idempotency key was already used with different event content.")
            return deepcopy(existing_data)

    def get_event(self, event_id: str) -> dict[str, Any]:
        record = self._store.get_record(_required_text(event_id, "event_id"))
        if record.get("entity_type") != "events":
            raise KeyError(f"Event {event_id!r} does not exist.")
        return deepcopy(record["data"])

    def inspect_event(self, event_id: str) -> dict[str, Any]:
        """Read the event and current mapping/eligibility without executing it."""
        event = self.get_event(event_id)
        mapping = self._map_event(event)
        return {"event": event, **mapping, "executed": False}

    def process_event(self, event_id: str) -> dict[str, Any]:
        """Explicitly evaluate an event; resume only WORKFLOW_RESUME_REQUESTED."""
        event = self.get_event(event_id)
        if event.get("status") == EventStatus.PROCESSED.value:
            return {**event, "duplicate": True, "executed": False}
        if event.get("status") in {EventStatus.REJECTED.value, EventStatus.FAILED.value}:
            return {**event, "executed": False}

        mapped = self._map_event(event)
        if mapped["status"] != EventStatus.MAPPED.value:
            return self._save_outcome(event, mapped["status"], mapped["result_code"], mapped["reason"], mapped.get("workflow_id"))

        workflow_id = mapped["workflow_id"]
        event = self._save_outcome(event, EventStatus.MAPPED.value, mapped["result_code"], mapped["reason"], workflow_id)
        event_type = EventType(event["event_type"])
        try:
            if self._is_stale(event, workflow_id):
                return self._save_outcome(event, EventStatus.STALE.value, "STALE_VERSION", "Event references an out-of-date record version.", workflow_id)

            if event_type is EventType.HUMAN_APPROVAL_AVAILABLE:
                # This trigger is strictly an eligibility/readiness check.
                event = self._save_outcome(event, EventStatus.ELIGIBLE.value, "ELIGIBILITY_CHECK", "Inspecting current Human Gate / workflow eligibility only.", workflow_id)
                automation_result = self._automation.execute(
                    self._automation_trigger(event, TriggerType.HUMAN_APPROVAL_AVAILABLE, workflow_id)
                )
                status = EventStatus.ELIGIBLE.value if automation_result.state.value in {"HOLD", "HUMAN_APPROVAL"} else EventStatus.HELD.value
                return self._save_outcome(event, status, automation_result.result.get("code", automation_result.state.value), automation_result.reason, workflow_id, automation_result.run_id)

            if event_type is EventType.WORKFLOW_RESUME_REQUESTED:
                inspection = self._coordinator.inspect_resume(workflow_id)
                if inspection.get("eligibility") != "RESUMABLE":
                    status = EventStatus.STALE.value if inspection.get("blocking_condition") in {"READ_SET_INVALID", "STALE_CHECKPOINT", "MISSING_WORKFLOW"} else EventStatus.HELD.value
                    return self._save_outcome(event, status, str(inspection.get("eligibility", "NOT_RESUMABLE")), str(inspection.get("reason", "Workflow is not resumable.")), workflow_id)
                event = self._save_outcome(event, EventStatus.ELIGIBLE.value, "RESUME_ELIGIBLE", "Explicit resume request is eligible; coordinator will revalidate before claiming one stage.", workflow_id)
                automation_result = self._automation.execute(
                    self._automation_trigger(event, TriggerType.WORKFLOW_RESUME, workflow_id)
                )
                status = EventStatus.PROCESSED.value if automation_result.state.value in {"COMPLETED", "HOLD", "BLOCKED", "ESCALATE", "HUMAN_APPROVAL"} else EventStatus.FAILED.value
                return self._save_outcome(event, status, automation_result.result.get("code", automation_result.state.value), automation_result.reason, workflow_id, automation_result.run_id)

            # Informational updates never initiate workflow stages.
            if event_type in self._VERSIONED_TYPES:
                result_code = "VERSION_RECHECKED" if event.get("payload", {}).get("record_versions") else "RECORDED_NO_ACTION"
                reason = "Current references were checked; no workflow stage was started."
            elif event_type in {EventType.WORKFLOW_PAUSED, EventType.EMAIL_RECEIVED}:
                result_code, reason = "PAUSE_OBSERVED", "Pause event recorded; no workflow action was initiated."
            else:  # exhaustiveness / fail closed for future additions
                return self._save_outcome(event, EventStatus.REJECTED.value, "UNSUPPORTED_EVENT", "Event type has no processing route.", workflow_id)
            event = self._save_outcome(event, EventStatus.ELIGIBLE.value, result_code, reason, workflow_id)
            return self._save_outcome(event, EventStatus.PROCESSED.value, result_code, reason, workflow_id)
        except Exception as exc:
            return self._save_outcome(event, EventStatus.FAILED.value, "PROCESSING_ERROR", f"Event processing failed safely: {type(exc).__name__}.", workflow_id)

    def _map_event(self, event: Mapping[str, Any]) -> dict[str, Any]:
        workflow_id = event.get("workflow_id")
        opportunity_id = event.get("opportunity_id")
        if workflow_id:
            try:
                record = self._store.get_record(workflow_id)
            except KeyError:
                return _mapping(EventStatus.REJECTED, "UNKNOWN_WORKFLOW", "Explicit workflow_id does not exist.")
            if record.get("entity_type") != "workflow_runs":
                return _mapping(EventStatus.REJECTED, "INVALID_WORKFLOW_REFERENCE", "Explicit workflow_id is not a workflow run.")
            stored_opportunity = _workflow_opportunity(record.get("data", {}))
            if opportunity_id and stored_opportunity != opportunity_id:
                return _mapping(EventStatus.REJECTED, "WORKFLOW_OPPORTUNITY_MISMATCH", "Event opportunity does not match the explicit workflow.")
            return _mapping(EventStatus.MAPPED, "MAPPED_BY_WORKFLOW_ID", "Mapped using explicit workflow_id.", workflow_id)
        if not opportunity_id:
            return _mapping(EventStatus.UNMAPPED, "NO_WORKFLOW_MAPPING", "Neither workflow_id nor opportunity_id was provided.")
        matches = [
            record for record in self._store.list_records(entity_type="workflow_runs")
            if _workflow_opportunity(record.get("data", {})) == opportunity_id
        ]
        if not matches:
            return _mapping(EventStatus.UNMAPPED, "NO_WORKFLOW_MAPPING", "No workflow is linked to this opportunity.")
        if len(matches) > 1:
            return _mapping(EventStatus.AMBIGUOUS, "MULTIPLE_WORKFLOW_MAPPINGS", "More than one workflow is linked to this opportunity.")
        return _mapping(EventStatus.MAPPED, "MAPPED_BY_OPPORTUNITY_ID", "Mapped using the unique opportunity_id reference.", matches[0]["record_id"])

    def _is_stale(self, event: Mapping[str, Any], workflow_id: str) -> bool:
        versions = event.get("payload", {}).get("record_versions", {})
        if not versions:
            return False
        for record_id, expected_version in versions.items():
            try:
                current = self._store.get_record(record_id)
            except KeyError:
                return True
            if current.get("version") != expected_version:
                return True
        if event.get("workflow_id") and event["workflow_id"] != workflow_id:
            return True
        return False

    def _automation_trigger(self, event: Mapping[str, Any], trigger_type: TriggerType, workflow_id: str) -> AutomationTrigger:
        return AutomationTrigger(
            trigger_id=f"EVENT-{event['event_id']}",
            trigger_type=trigger_type,
            source=f"EVENT:{event['source']}",
            reason=f"Explicit processing of event {event['event_id']}",
            workflow_id=workflow_id,
            opportunity_id=event.get("opportunity_id"),
            created_at=event["created_at"],
            context={"event_id": event["event_id"]},
        )

    def _save_outcome(self, event: Mapping[str, Any], status: str, code: str, reason: str, workflow_id: str | None = None, automation_run_id: str | None = None) -> dict[str, Any]:
        event_id = event["event_id"]
        current = self._store.get_record(event_id)
        data = {
            "status": status,
            "result_code": code,
            "reason": reason,
            "workflow_id": workflow_id or event.get("workflow_id"),
            "automation_run_id": automation_run_id or event.get("automation_run_id"),
            "processed_at": _utc_timestamp(),
            "lifecycle": list(event.get("lifecycle", [])) + ([status] if status not in event.get("lifecycle", []) else []),
        }
        updated = self._store.compare_and_update_record(
            event_id, current["version"], current["status"], data, status, "WASITx Event Engine"
        )
        if updated is None:
            latest = self._store.get_record(event_id)
            if latest.get("status") == EventStatus.PROCESSED.value:
                return {**latest["data"], "duplicate": True, "executed": False}
            raise RuntimeError("Event outcome changed concurrently; no success was recorded.")
        self._audit(updated["data"], status, reason)
        return deepcopy(updated["data"])

    def _audit(self, event: Mapping[str, Any], status: str, reason: str) -> None:
        activity = create_activity_record(
            agent_id="AG-06",
            action="EVENT_" + status,
            authorization="SYSTEM:EVENT_ENGINE",
            result=str(event.get("result_code", status)),
            reason=f"Event {event.get('event_id')}; type={event.get('event_type')}; source={event.get('source')}; workflow={event.get('workflow_id')}; automation_run={event.get('automation_run_id')}; {reason}",
            opportunity_id=event.get("opportunity_id"),
        )
        self._store.create_activity(activity)


def _normalize_event(event: WorkflowEvent) -> dict[str, Any]:
    if not isinstance(event, WorkflowEvent):
        raise ValueError("event must be a WorkflowEvent.")
    try:
        event_type = EventType(event.event_type).value
    except (TypeError, ValueError) as exc:
        raise ValueError("event_type is unsupported.") from exc
    source = _required_text(event.source, "source")
    key = _required_text(event.idempotency_key, "idempotency_key")
    created = _required_text(event.created_at, "created_at")
    if isinstance(event.schema_version, bool) or event.schema_version != 1:
        raise ValueError("schema_version must be 1.")
    for name in ("workflow_id", "opportunity_id", "automation_run_id", "correlation_id"):
        value = getattr(event, name)
        if value is not None:
            _required_text(value, name)
    if not isinstance(event.payload, Mapping):
        raise ValueError("payload must be a mapping.")
    payload = deepcopy(dict(event.payload))
    if set(payload) - {"record_versions"}:
        raise ValueError("payload may contain only record_versions references.")
    versions = payload.get("record_versions", {})
    if not isinstance(versions, Mapping):
        raise ValueError("record_versions must be a mapping.")
    safe_versions: dict[str, int] = {}
    for record_id, version in versions.items():
        safe_versions[_required_text(record_id, "record_versions key")] = _positive_int(version, "record version")
    if EventType(event_type) in {
        EventType.OPPORTUNITY_QUALIFIED,
        EventType.VERIFICATION_UPDATED,
        EventType.EVALUATION_UPDATED,
        EventType.QUALIFIED_OPPORTUNITY_READY,
    } and not safe_versions:
        raise ValueError(f"{event_type} requires record_versions for stale-event detection.")
    return {
        "event_type": event_type,
        "schema_version": 1,
        "created_at": created,
        "source": source,
        "correlation_id": event.correlation_id,
        "workflow_id": event.workflow_id,
        "opportunity_id": event.opportunity_id,
        "automation_run_id": event.automation_run_id,
        "idempotency_key": key,
        "payload": {"record_versions": safe_versions} if safe_versions else {},
    }


def _mapping(status: EventStatus, result_code: str, reason: str, workflow_id: str | None = None) -> dict[str, Any]:
    return {"status": status.value, "result_code": result_code, "reason": reason, "workflow_id": workflow_id}


def _event_result(event_id: str, code: str, reason: str) -> dict[str, Any]:
    return {"event_id": event_id, "status": EventStatus.REJECTED.value, "result_code": code, "reason": reason, "executed": False}


def _workflow_opportunity(data: Mapping[str, Any]) -> str | None:
    references = data.get("record_references", {})
    if isinstance(references, Mapping) and isinstance(references.get("opportunity_id"), str):
        return references["opportunity_id"]
    value = data.get("opportunity_id")
    return value if isinstance(value, str) else None


def _event_id(source: str, key: str) -> str:
    digest = sha256(f"{source}\0{key}".encode("utf-8")).hexdigest().upper()
    return "EVT-" + digest


def _fingerprint(data: Mapping[str, Any]) -> str:
    # created_at is envelope timing metadata, not payload identity; a redelivery
    # may be re-enveloped while retaining the same source key and event content.
    stable = {key: data[key] for key in ("event_type", "schema_version", "source", "correlation_id", "workflow_id", "opportunity_id", "automation_run_id", "idempotency_key", "payload")}
    raw = json.dumps(stable, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256(raw.encode("utf-8")).hexdigest()


def _required_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string.")
    return value.strip()


def _positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer.")
    return value


