"""Application boundary for local WASITx Platform UI."""
from __future__ import annotations
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4
from data_access import DataAccessService
from data_store import DataStore
from event_engine import EventEngine
from human_gate_integration import HumanDecision
from opportunity_manager import OpportunityManager
from workflow_coordinator import SixAgentWorkflowCoordinator, WorkflowRequest
from email_adapter import EmailAdapter, EmailSettings
from agent_foundation import Permission
from agent_runtime import AgentRuntime
from guardian_runtime import GuardianRuntime
from human_gate_integration import HumanGateIntegration
from orchestrator import OrchestrationRequest, Orchestrator

class PlatformApplication:
    """UI facade; existing Brain APIs remain authoritative for rules and permissions."""
    def __init__(self, data_store: DataStore, email_adapter: EmailAdapter | None = None) -> None:
        if not isinstance(data_store, DataStore):
            raise ValueError("data_store must be a DataStore instance.")
        self._store = data_store
        self._data = DataAccessService(data_store)
        self._opportunities = OpportunityManager(data_store)
        self._workflows = SixAgentWorkflowCoordinator(data_store)
        self._events = EventEngine(data_store, self._workflows)
        self._email = email_adapter or EmailAdapter()
        self._email_gate = HumanGateIntegration(
            GuardianRuntime(data_store), Orchestrator(AgentRuntime(self._data)), data_store,
            durable_state=True,
        )
        self._email_drafts: dict[str, dict[str, str]] = {}
        self._email_gate_drafts: dict[str, str] = {}
        self._email_messages: dict[str, dict[str, str]] = {}

    def close(self) -> None:
        self._store.close()

    def email_connection_status(self) -> dict[str, Any]:
        return self._email.connection_status()

    def read_emails(self, limit: int = 50) -> list[dict[str, str]]:
        """Fetch messages on demand; nothing is stored in SQLite."""
        messages = self._email.fetch_messages(limit)
        self._email_messages = {item["message_id"]: item for item in messages}
        return deepcopy(messages)

    def record_email_signal(self, message_id: str) -> dict[str, Any]:
        """Record a reference-only informational event; never starts a workflow."""
        message_id = _required_email_text(message_id, "message_id")
        message = self._email_messages.get(message_id)
        if message is None:
            raise KeyError("Read the message in this session before converting it to a signal.")
        from event_engine import EventType, WorkflowEvent
        event = self._events.record_event(WorkflowEvent(
            EventType.EMAIL_RECEIVED, "EMAIL_ADAPTER", f"imap:{message_id}", payload={}
        ))
        # This is a review candidate, not a qualification or workflow decision.
        signal = {"signal_id": f"EMAIL-SIGNAL-{message_id}", "source": "email",
                  "source_message_id": message_id, "from": message.get("from", ""),
                  "subject": message.get("subject", ""), "received_at": message.get("date", ""),
                  "content": message.get("body", ""), "review_status": "UNREVIEWED"}
        return {**event, "opportunity_signal": signal}

    def create_email_draft(self, draft_id: str, to: str, subject: str, body: str) -> dict[str, str]:
        draft_id = _required_email_text(draft_id, "draft_id")
        draft = {"draft_id": draft_id, "to": _required_email_text(to, "to"),
                 "subject": _required_email_text(subject, "subject"), "body": _required_email_text(body, "body")}
        self._email_drafts[draft_id] = draft
        return {"draft_id": draft_id, "status": "DRAFT", "to": draft["to"], "subject": draft["subject"]}

    def request_email_send_approval(self, draft_id: str) -> dict[str, Any]:
        draft = self._email_drafts.get(draft_id)
        if draft is None:
            raise KeyError(f"Email draft {draft_id!r} is not available in this session.")
        result = self._email_gate.submit(OrchestrationRequest(
            "AG-05", Permission.SEND_MESSAGE,
            {"message_reference": draft_id},
            reason=f"Explicit send approval requested for email draft {draft_id}",
        ), reason="External email sending requires Human Gate approval.")
        if not result.gate_request_id:
            return {"status": result.status.value, "reason": result.reason, "executed": False}
        self._email_gate_drafts[result.gate_request_id] = draft_id
        return {"gate_request_id": result.gate_request_id, "status": result.status.value,
                "draft_id": draft_id, "executed": False}

    def send_approved_email(self, gate_request_id: str) -> dict[str, Any]:
        """Send only after a persisted SEND_MESSAGE Human Gate approval."""
        draft_id = self._email_gate_drafts.get(gate_request_id)
        if draft_id is None:
            raise ValueError("This session has no approved email draft bound to that gate request.")
        gate = self._store.get_record(gate_request_id)
        draft = self._email_drafts.get(draft_id)
        if (gate.get("entity_type") != "human_gate_requests" or gate.get("status") != "APPROVED"
                or gate.get("data", {}).get("action") != Permission.SEND_MESSAGE.value
                or draft is None):
            raise PermissionError("Email draft requires an approved matching Human Gate request.")
        self._email.send(to=draft["to"], subject=draft["subject"], body=draft["body"])
        del self._email_gate_drafts[gate_request_id]
        del self._email_drafts[draft_id]
        return {"draft_id": draft_id, "status": "SENT"}

    def overview(self) -> dict[str, Any]:
        return {"opportunities": self.list_opportunities(),
                "pending_human_gate": self.pending_human_gate(),
                "workflows": self.list_workflows(), "events": self.list_events()}

    def list_opportunities(
        self, *, status: str | None = None, include_archived: bool = False
    ) -> list[dict[str, Any]]:
        if not isinstance(include_archived, bool):
            raise ValueError("include_archived must be a boolean.")
        records = self._data.find_opportunities(status=status, include_history=True)
        return [
            record for record in records
            if bool(record.get("data", {}).get("platform_archived", False)) == include_archived
        ]

    def archive_opportunity(self, opportunity_id: str, reason: str) -> dict[str, Any]:
        return self._set_opportunity_archived(opportunity_id, True, reason)

    def restore_opportunity(self, opportunity_id: str, reason: str) -> dict[str, Any]:
        return self._set_opportunity_archived(opportunity_id, False, reason)

    def _set_opportunity_archived(
        self, opportunity_id: str, archived: bool, reason: str
    ) -> dict[str, Any]:
        opportunity_id = _required_email_text(opportunity_id, "opportunity_id")
        reason = _required_email_text(reason, "reason")
        record = self._store.get_record(opportunity_id)
        if record.get("entity_type") != "opportunities":
            raise KeyError(f"Opportunity {opportunity_id!r} does not exist.")
        current = bool(record.get("data", {}).get("platform_archived", False))
        if current == archived:
            raise ValueError("Opportunity is already in the requested archive state.")
        archived_at = datetime.now(timezone.utc).isoformat() if archived else None
        return self._store.update_record(
            opportunity_id,
            data={
                "platform_archived": archived,
                "platform_archived_at": archived_at,
                "platform_archive_reason": reason,
            },
            source="WASITx Platform Archive",
        )

    def get_opportunity(self, opportunity_id: str) -> dict[str, Any] | None:
        record = self._data.get_opportunity(opportunity_id, include_history=True)
        if record is None:
            return None
        related = self._store.query_records(opportunity_id=opportunity_id)
        related = [item for item in related if not _party_linked(item)]
        return {"opportunity": _safe_display(record),
                "related_records": [_safe_display(item) for item in related],
                "activities": self.activity(opportunity_id=opportunity_id)}

    def create_opportunity(self, opportunity_id: str, opportunity_type: str, title: str) -> dict[str, Any]:
        return deepcopy(self._opportunities.create_opportunity(opportunity_id, opportunity_type, title))

    def add_opportunity_update(
        self, opportunity_id: str, content: str, *, source_channel: str = "WHATSAPP"
    ) -> dict[str, Any]:
        """Append source-labelled information without changing opportunity facts or status."""
        opportunity_id = _required_email_text(opportunity_id, "opportunity_id")
        content = _required_email_text(content, "content")
        if not isinstance(source_channel, str) or source_channel.strip().upper() not in {
            "WHATSAPP", "EMAIL", "PHONE", "MANUAL"
        }:
            raise ValueError("source_channel must be WHATSAPP, EMAIL, PHONE, or MANUAL.")
        opportunity = self._store.get_record(opportunity_id)
        if opportunity.get("entity_type") != "opportunities":
            raise KeyError(f"Opportunity {opportunity_id!r} does not exist.")
        update_id = f"OPU-{uuid4().hex.upper()}"
        return self._store.create_record(
            record_id=update_id,
            entity_type="opportunity_updates",
            data={
                "opportunity_id": opportunity_id,
                "source_channel": source_channel.strip().upper(),
                "content": content,
                "received_at": datetime.now(timezone.utc).isoformat(),
                "review_status": "UNREVIEWED",
            },
            status="UNREVIEWED",
            source="Platform user entry",
        )

    def transition_opportunity(self, opportunity_id: str, status: str, reason: str) -> dict[str, Any]:
        return deepcopy(self._opportunities.transition(opportunity_id, status, reason))

    def search(self, query: str, *, entity_type: str = "all", filters: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        return self._data.search_internal(query, entity_type=entity_type, filters=filters)

    def run_workflow(self, request_text: str, opportunity_id: str, *, party_id: str | None = None) -> dict[str, Any]:
        if not isinstance(request_text, str) or not request_text.strip():
            raise ValueError("request_text must be a non-empty string.")
        opportunity_id = _required_email_text(opportunity_id, "opportunity_id")
        opportunity = self._store.get_record(opportunity_id)
        if opportunity.get("entity_type") != "opportunities":
            raise KeyError(f"Opportunity {opportunity_id!r} does not exist.")

        # Keep user-entered context and source-labelled updates together for
        # analysis, while preserving each update's channel and reported status.
        # This does not promote updates to verified opportunity facts.
        updates = self._store.query_records(
            entity_type="opportunity_updates", opportunity_id=opportunity_id
        )
        context_parts = [request_text.strip()]
        for update in updates:
            data = update.get("data", {})
            content = data.get("content")
            if not isinstance(content, str) or not content.strip():
                continue
            channel = str(data.get("source_channel", "UNKNOWN")).strip().upper()
            status = str(data.get("review_status", "UNREVIEWED")).strip().upper()
            context_parts.append(
                f"\n[Previously recorded opportunity update; channel={channel}; "
                f"review_status={status}; record_id={update.get('record_id', '')}]\n"
                f"{content.strip()}"
            )
        combined_request = "\n".join(context_parts)
        r = self._workflows.run(
            WorkflowRequest(combined_request, opportunity_id, party_id=party_id)
        )
        return {"workflow_id": r.workflow_id, "state": r.state.value, "current_stage": r.current_stage,
                "stages": _safe_display(deepcopy(dict(r.stages))), "reason": r.reason, "human_gate_request_id": r.human_gate_request_id}

    def pending_human_gate(self) -> list[dict[str, Any]]:
        return [_safe_display(x) for x in self._store.list_records(entity_type="human_gate_requests", status="PENDING")]

    def decide_human_gate(self, request_id: str, decision: str, reason: str, *, actor_reference: str | None = None) -> dict[str, Any]:
        if request_id in self._email_gate_drafts:
            result = self._email_gate.record_decision(
                request_id, HumanDecision(decision), reason=reason, actor_reference=actor_reference
            )
            return {"request_id": request_id, "status": result.get("status"), "executed": False,
                    "send_required_as_separate_action": True}
        r = self._workflows.record_human_decision(request_id, HumanDecision(decision),
                                                  reason=reason, actor_reference=actor_reference)
        return {"workflow_id": r.workflow_id, "state": r.state.value, "current_stage": r.current_stage,
                "reason": r.reason, "executed": False}

    def list_workflows(self) -> list[dict[str, Any]]:
        return self._store.list_records(entity_type="workflow_runs")

    def inspect_resume(self, workflow_id: str) -> dict[str, Any]:
        return deepcopy(self._workflows.inspect_resume(workflow_id))

    def resume_workflow(self, workflow_id: str, resume_request_id: str) -> dict[str, Any]:
        if not isinstance(resume_request_id, str) or not resume_request_id.strip():
            raise ValueError("An explicit resume_request_id is required.")
        return deepcopy(self._workflows.resume(workflow_id, resume_request_id))

    def get_human_gate_request(self, request_id: str) -> dict[str, Any]:
        record = self._store.get_record(request_id)
        if record.get("entity_type") != "human_gate_requests":
            raise KeyError(f"Human Gate request {request_id!r} does not exist.")
        return _safe_display(record)

    def get_workflow(self, workflow_id: str) -> dict[str, Any]:
        record = self._store.get_record(workflow_id)
        if record.get("entity_type") != "workflow_runs":
            raise KeyError(f"Workflow {workflow_id!r} does not exist.")
        return _safe_display(record)

    def record_event(self, event: Any) -> dict[str, Any]:
        return deepcopy(self._events.record_event(event))

    def list_events(self) -> list[dict[str, Any]]:
        return self._store.list_records(entity_type="events")

    def inspect_event(self, event_id: str) -> dict[str, Any]:
        return deepcopy(self._events.inspect_event(event_id))

    def process_event(self, event_id: str) -> dict[str, Any]:
        return deepcopy(self._events.process_event(event_id))

    def get_automation_run(self, run_id: str) -> dict[str, Any]:
        record = self._store.get_record(run_id)
        if record.get("entity_type") != "automation_runs":
            raise KeyError(f"Automation run {run_id!r} does not exist.")
        return deepcopy(record)

    def list_automation_runs(self) -> list[dict[str, Any]]:
        return self._store.list_records(entity_type="automation_runs")

    def activity(self, *, opportunity_id: str | None = None, agent_id: str | None = None) -> list[dict[str, Any]]:
        return [{"activity_id": x.activity_id, "agent_id": x.agent_id, "action": x.action,
                 "timestamp": x.timestamp, "opportunity_id": x.opportunity_id, "party_id": None,
                 "reason": x.reason, "authorization": x.authorization, "result": x.result}
                for x in self._store.list_activities(opportunity_id=opportunity_id, agent_id=agent_id)
                if x.party_id is None]


def create_platform_application(db_path: str | None = None) -> PlatformApplication:
    """Create the local SQLite-backed application boundary for the UI."""
    return PlatformApplication(DataStore(db_path))


def _required_email_text(value: str, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string.")
    return value.strip()


_PRIVATE_FIELDS = frozenset({
    "party", "party_id", "party_ids", "supplier", "supplier_id", "supplier_ids",
    "buyer", "buyer_id", "client", "client_id", "legal_name", "registered_name",
    "contact", "contact_name", "contact_details", "email", "phone", "mobile",
    "telephone", "address", "direct_contact", "name", "company",
    "company_name", "party_name", "supplier_name", "buyer_name",
    "candidate", "candidates", "candidate_ids",
})


def _safe_display(value: Any) -> Any:
    """Remove direct party/contact fields before showing opportunity-linked data."""
    if isinstance(value, dict):
        return {key: _safe_display(item) for key, item in value.items()
                if str(key).strip().casefold().replace("-", "_") not in _PRIVATE_FIELDS}
    if isinstance(value, list):
        return [_safe_display(item) for item in value]
    return value


def _party_linked(record: dict[str, Any]) -> bool:
    if record.get("entity_type") in {"party", "parties", "communication", "communications"}:
        return True
    data = record.get("data", {})
    return isinstance(data, dict) and any(
        str(key).strip().casefold().replace("-", "_") in
        {"party_id", "party_ids", "supplier_id", "supplier_ids", "buyer_id", "client_id"}
        for key in data
    )
