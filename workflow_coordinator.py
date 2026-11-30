"""Thin, local coordinator for the existing six WASITx Agent APIs."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field, replace
from enum import Enum
from hashlib import sha256
import json
from typing import Any
from uuid import uuid4

from agent_foundation import Permission, create_activity_record
from agent_runtime import AgentRuntime, RuntimeAction
from commercial_agent import CommercialAgent
from data_access import DataAccessService
from data_store import DataStore
from guardian_runtime import GuardianDecision, GuardianDecisionType, GuardianRuntime
from human_gate_integration import HumanDecision, HumanGateIntegration, HumanGateStatus
from orchestrator import (
    OrchestrationRequest,
    OrchestrationStatus,
    Orchestrator,
)
from relations_agent import CommunicationType, RelationsAgent
from search_agent import SearchAgent
from verification_agent import VerificationAgent


class WorkflowState(str, Enum):
    NEW = "NEW"
    INTELLIGENCE = "INTELLIGENCE"
    SEARCH = "SEARCH"
    VERIFICATION = "VERIFICATION"
    COMMERCIAL = "COMMERCIAL"
    RELATIONS_PREPARATION = "RELATIONS_PREPARATION"
    GUARDIAN = "GUARDIAN"
    HUMAN_APPROVAL = "HUMAN_APPROVAL"
    COMPLETED = "COMPLETED"
    HOLD = "HOLD"
    BLOCKED = "BLOCKED"
    ESCALATE = "ESCALATE"
    PAUSED = "PAUSED"


@dataclass(frozen=True, slots=True)
class WorkflowRequest:
    """Caller-provided request and explicit candidate/context choices."""

    request_text: str
    opportunity_id: str
    prior_claims: Mapping[str, list[dict[str, Any]]] | None = None
    party_id: str | None = None
    sensitive_information_requested: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class WorkflowResult:
    """Detached workflow snapshot; it is not an Opportunity record."""

    workflow_id: str
    state: WorkflowState
    current_stage: str
    stages: Mapping[str, Any]
    reason: str
    human_gate_request_id: str | None = None
    final_decision: None = None


@dataclass(frozen=True, slots=True)
class _PendingStep:
    kind: str
    result: WorkflowResult


class SixAgentWorkflowCoordinator:
    """Sequence existing Agents without owning permissions or business state."""

    def __init__(self, data_store: DataStore) -> None:
        if not isinstance(data_store, DataStore):
            raise ValueError("data_store must be a DataStore instance.")
        self._data_store = data_store
        self._guardian = GuardianRuntime(data_store)
        self._runtime = AgentRuntime(DataAccessService(data_store))
        self._orchestrator = Orchestrator(self._runtime)
        self._entry_flow = HumanGateIntegration(
            self._guardian,
            self._orchestrator,
            data_store,
            durable_state=True,
        )
        self._search = SearchAgent(data_store)
        self._verification = VerificationAgent(data_store, human_gate_integration=self._entry_flow)
        self._commercial = CommercialAgent(data_store)
        self._relations = RelationsAgent(
            data_store,
            human_gate_integration=self._entry_flow,
        )
        self._pending: dict[str, _PendingStep] = {}
        self._recover_interrupted_workflows()
        self._restore_pending_workflows()

    def run(self, request: WorkflowRequest) -> WorkflowResult:
        workflow_id = f"WF-{uuid4().hex.upper()}"
        opportunity_id = (
            request.opportunity_id
            if isinstance(request, WorkflowRequest)
            and isinstance(request.opportunity_id, str)
            else None
        )
        started = _utc_timestamp()
        try:
            self._data_store.create_record(
                workflow_id,
                "workflow_runs",
                _initial_workflow_record(workflow_id, opportunity_id, started, self._data_store),
                "RUNNING",
                "WASITx Six-Agent Workflow Coordinator",
            )
        except Exception as exc:
            return replace(
                _workflow_result(
                    workflow_id, WorkflowState.BLOCKED, "PERSISTENCE", {},
                    "Workflow checkpoint could not be created.",
                ),
                state=WorkflowState.BLOCKED,
                current_stage="PERSISTENCE",
                reason=f"Workflow state could not be persisted: {type(exc).__name__}: {exc}",
            )
        result = self._run_once(request, workflow_id)
        try:
            self._data_store.update_record(
                result.workflow_id,
                data=_workflow_record_data(result, self._data_store),
                status=result.state.value,
                source="WASITx Six-Agent Workflow Coordinator",
            )
        except Exception as exc:
            return replace(
                result,
                state=WorkflowState.BLOCKED,
                current_stage="PERSISTENCE",
                reason=f"Workflow state could not be persisted: {type(exc).__name__}: {exc}",
            )
        if result.state is WorkflowState.HUMAN_APPROVAL and result.human_gate_request_id:
            try:
                self._entry_flow.link_workflow(
                    result.human_gate_request_id,
                    result.workflow_id,
                    pending_kind=_pending_kind_for_stage(result.current_stage),
                )
            except (KeyError, ValueError):
                pass
        return result

    def _checkpoint_stage(self, workflow_id: str, stage: str) -> None:
        """Claim a stage before execution; an interrupted claim is ambiguous."""
        try:
            record = self._data_store.get_record(workflow_id)
        except KeyError:
            return
        data = record.get("data", {})
        completed = list(data.get("completed_stages", []))
        ledger = list(data.get("stage_ledger", []))
        stage_execution_id = f"STG-{uuid4().hex.upper()}"
        ledger.append({
            "stage_execution_id": stage_execution_id,
            "stage": stage,
            "status": "RUNNING",
            "attempt_count": 1,
            "started_at": _utc_timestamp(),
            "input_references": {
                key: data.get("record_references", {}).get(key)
                for key in ("opportunity_id", "party_id")
                if data.get("record_references", {}).get(key) is not None
            },
            "read_set_references": deepcopy(data.get("read_set_references", [])),
            "read_set_versions": deepcopy(data.get("read_set_versions", [])),
            "result_code": None,
            "ambiguous": False,
        })
        previous = data.get("current_stage")
        if previous and previous != "NEW" and previous != stage and data.get("stage_state") == "IN_PROGRESS":
            if previous not in completed:
                completed.append(previous)
        self._data_store.update_record(
            workflow_id,
            data={
                "current_stage": stage,
                "next_stage": None,
                "completed_stages": completed,
                "stage_ledger": ledger,
                "active_stage_execution_id": stage_execution_id,
                "checkpoint_id": f"CP-{workflow_id}",
                "checkpoint_version": record["version"] + 1,
                "workflow_state": "RUNNING",
                "stage_state": "IN_PROGRESS",
                "waiting_for": None,
                "pause_reason": None,
                "updated_at": _utc_timestamp(),
            },
            status="RUNNING",
            source="WASITx Six-Agent Workflow Coordinator",
        )
        self._audit("STAGE_CLAIM", workflow_id, stage)

    def _complete_checkpoint_stage(
        self,
        workflow_id: str,
        stage: str,
        next_stage: str | None,
        *,
        result_code: str = "COMPLETED",
        references: Mapping[str, Any] | None = None,
    ) -> None:
        record = self._data_store.get_record(workflow_id)
        data = record["data"]
        ledger = list(data.get("stage_ledger", []))
        execution_id = data.get("active_stage_execution_id")
        entry = next((item for item in reversed(ledger) if item.get("stage_execution_id") == execution_id), None)
        if entry is None or entry.get("stage") != stage or entry.get("status") != "RUNNING":
            raise ValueError("Stage completion does not match the active stage execution.")
        entry.update({
            "status": "COMPLETED",
            "completed_at": _utc_timestamp(),
            "result_code": result_code,
            "result_reference": deepcopy(dict(references or {})),
            "ambiguous": False,
        })
        refs = dict(data.get("record_references", {}))
        refs.update(dict(references or {}))
        ref_versions = list(data.get("read_set_versions", []))
        for record_id, entity_type in ((refs.get("opportunity_id"), "opportunities"), (refs.get("party_id"), "parties")):
            if not isinstance(record_id, str) or not self._data_store.record_exists(record_id):
                continue
            current = self._data_store.get_record(record_id)
            if current.get("entity_type") != entity_type:
                continue
            ref_versions = [item for item in ref_versions if item.get("record_id") != record_id]
            ref_versions.append({"record_id": record_id, "entity_type": entity_type, "version": current["version"]})
        for record_id in refs.get("candidate_ids", []):
            if isinstance(record_id, str) and self._data_store.record_exists(record_id):
                current = self._data_store.get_record(record_id)
                if current.get("entity_type") == "parties":
                    ref_versions = [item for item in ref_versions if item.get("record_id") != record_id]
                    ref_versions.append({"record_id": record_id, "entity_type": "parties", "version": current["version"]})
        for record_id in refs.get("verification_claim_ids", []):
            if isinstance(record_id, str) and self._data_store.record_exists(record_id):
                current = self._data_store.get_record(record_id)
                ref_versions = [item for item in ref_versions if item.get("record_id") != record_id]
                ref_versions.append({"record_id": record_id, "entity_type": current.get("entity_type"), "version": current["version"]})
        self._data_store.update_record(
            workflow_id,
            data={
                "workflow_state": "RUNNING",
                "stage_state": "COMPLETED",
                "stage_ledger": ledger,
                "active_stage_execution_id": None,
                "current_stage": stage,
                "next_stage": next_stage,
                "record_references": refs,
                "read_set_versions": ref_versions,
                "context_fingerprint": (references or {}).get("context_fingerprint", data.get("context_fingerprint")),
                "candidate_set": list((references or {}).get("candidate_ids", data.get("candidate_set", []))),
                "checkpoint_version": record["version"] + 1,
                "updated_at": _utc_timestamp(),
            },
            status="RUNNING",
            source="WASITx Six-Agent Workflow Coordinator",
        )
        self._audit("STAGE_COMPLETION", workflow_id, f"{stage} -> {next_stage or 'END'}")

    def _recover_interrupted_workflows(self) -> None:
        """Recover only safe stage boundaries; never execute work at startup."""
        for record in self._data_store.list_records(entity_type="workflow_runs", status="RUNNING"):
            data = record.get("data", {})
            if data.get("checkpoint_schema_version") != 2:
                continue
            ledger = list(data.get("stage_ledger", []))
            active = next((item for item in reversed(ledger) if item.get("status") == "RUNNING"), None)
            if active is not None:
                active["status"] = "AMBIGUOUS"
                active["ambiguous"] = True
                active["completed_at"] = _utc_timestamp()
                state = "NOT_RESUMABLE"
                status = state
                pause_reason = "AMBIGUOUS_STAGE_EXECUTION"
            elif data.get("next_stage"):
                state = "PAUSED"
                status = state
                pause_reason = "INTERRUPTED_AT_STAGE_BOUNDARY"
            else:
                state = "NOT_RESUMABLE"
                status = state
                pause_reason = "NO_NEXT_STAGE_CHECKPOINT"
            self._data_store.update_record(
                record["record_id"],
                data={
                    "workflow_state": state,
                    "stage_state": "AMBIGUOUS" if active is not None else state,
                    "stage_ledger": ledger,
                    "waiting_for": None,
                    "resume_allowed": False,
                    "pause_reason": pause_reason,
                    "updated_at": _utc_timestamp(),
                },
                status=status,
                source="WASITx Durable Workflow Recovery",
            )
        for record in self._data_store.list_records(entity_type="workflow_runs", status="RESUMING"):
            data = record.get("data", {})
            if data.get("checkpoint_schema_version") != 2:
                continue
            ledger = list(data.get("stage_ledger", []))
            active = next((item for item in reversed(ledger) if item.get("status") == "RUNNING"), None)
            if active is not None:
                active.update({"status": "AMBIGUOUS", "ambiguous": True, "completed_at": _utc_timestamp()})
                state = "NOT_RESUMABLE"
                reason = "AMBIGUOUS_STAGE_EXECUTION"
            else:
                state = "PAUSED"
                reason = "CRASH_BEFORE_STAGE_CLAIM"
            self._data_store.update_record(
                record["record_id"],
                data={"workflow_state": state, "stage_state": "AMBIGUOUS" if active is not None else "PAUSED", "stage_ledger": ledger, "active_stage_execution_id": None, "resume_allowed": active is None, "pause_reason": reason, "updated_at": _utc_timestamp()},
                status=state,
                source="WASITx Durable Workflow Recovery",
            )

    def _restore_pending_workflows(self) -> None:
        for record in self._data_store.list_records(entity_type="workflow_runs"):
            data = record.get("data", {})
            if data.get("workflow_state") != "WAITING_HUMAN":
                continue
            gate_id = data.get("human_gate_request_id")
            if not isinstance(gate_id, str) or not gate_id:
                continue
            kind = data.get("pending_kind") or _pending_kind_for_stage(data.get("current_stage"))
            result = _workflow_result(
                record["record_id"],
                WorkflowState.HUMAN_APPROVAL,
                str(data.get("current_stage", "HUMAN_APPROVAL")),
                {},
                str(data.get("reason", "Restored pending Human Gate workflow.")),
                gate_id,
            )
            self._pending[gate_id] = _PendingStep(kind, result)

    def inspect_resume(self, workflow_id: str) -> dict[str, Any]:
        """Report safe resumability without executing or changing a workflow."""
        if not isinstance(workflow_id, str) or not workflow_id.strip():
            return _resume_inspection(workflow_id if isinstance(workflow_id, str) else None, "NOT_RESUMABLE", None, None, "workflow_id is required.", None, "INVALID_WORKFLOW_ID")
        try:
            record = self._data_store.get_record(workflow_id)
        except KeyError:
            return _resume_inspection(workflow_id, "NOT_RESUMABLE", None, None, "Workflow does not exist.", None, "MISSING_WORKFLOW")
        if record.get("entity_type") != "workflow_runs":
            return _resume_inspection(workflow_id, "NOT_RESUMABLE", record.get("status"), None, "Record is not a workflow run.", record.get("version"), "WRONG_ENTITY_TYPE")
        data = record.get("data", {})
        state = data.get("workflow_state", record.get("status"))
        if data.get("checkpoint_schema_version") != 2 or not isinstance(data.get("stage_ledger"), list) or not isinstance(data.get("read_set_versions"), list):
            return _resume_inspection(workflow_id, "NOT_RESUMABLE", state, None, "Legacy or incomplete checkpoint has no v0.2 resume metadata.", record.get("version"), "LEGACY_CHECKPOINT")
        if state == "WAITING_HUMAN":
            gate_id = data.get("human_gate_request_id")
            try:
                gate = self._data_store.get_record(gate_id) if gate_id else None
            except KeyError:
                gate = None
            if gate is None:
                return _resume_inspection(workflow_id, "NOT_RESUMABLE", state, data.get("next_stage"), "The referenced Human Gate request is missing.", record.get("version"), "MISSING_HUMAN_GATE")
            if gate.get("status") == "PENDING":
                return _resume_inspection(workflow_id, "WAITING_HUMAN", state, data.get("next_stage"), "Human decision is still pending.", record.get("version"), "HUMAN_DECISION_PENDING")
            if gate.get("status") == "REJECTED":
                return _resume_inspection(workflow_id, "NOT_RESUMABLE", state, None, "Human Gate rejected the operation.", record.get("version"), "HUMAN_REJECTED")
            if gate.get("status") == "APPROVED":
                if not data.get("context_fingerprint") or data.get("next_stage") == "INTELLIGENCE":
                    return _resume_inspection(workflow_id, "NOT_RESUMABLE", state, data.get("next_stage"), "Original request context cannot be reconstructed safely.", record.get("version"), "MISSING_REQUEST_CONTEXT")
                return _resume_inspection(workflow_id, "RESUMABLE", state, data.get("next_stage"), "Approval is recorded; explicit Resume is still required.", record.get("version"), None)
        if state == "PAUSED":
            next_stage = data.get("next_stage")
            if not next_stage or data.get("active_stage_execution_id"):
                return _resume_inspection(workflow_id, "NOT_RESUMABLE", state, next_stage, "Checkpoint does not identify a completed stage boundary.", record.get("version"), "INCOMPLETE_CHECKPOINT")
            if not data.get("context_fingerprint"):
                return _resume_inspection(workflow_id, "NOT_RESUMABLE", state, next_stage, "Validated AG-01 context fingerprint is missing.", record.get("version"), "MISSING_CONTEXT_FINGERPRINT")
            valid, reason = self._validate_read_set(data)
            if not valid:
                return _resume_inspection(workflow_id, "NOT_RESUMABLE", state, next_stage, reason, record.get("version"), "READ_SET_INVALID")
            return _resume_inspection(workflow_id, "RESUMABLE", state, next_stage, "Explicit one-stage resume is available.", record.get("version"), None)
        if state in {"RUNNING", "RESUMING"}:
            return _resume_inspection(workflow_id, "NOT_RESUMABLE", state, data.get("next_stage"), "Workflow is running or a previous resume claim is unresolved.", record.get("version"), "ACTIVE_OR_AMBIGUOUS")
        return _resume_inspection(workflow_id, "NOT_RESUMABLE", state, None, f"Workflow state is not resumable: {state}.", record.get("version"), str(state))

    def _validate_read_set(self, data: Mapping[str, Any]) -> tuple[bool, str]:
        refs = data.get("read_set_versions", [])
        if not isinstance(refs, list):
            return False, "Checkpoint read-set is invalid."
        for expected in refs:
            if not isinstance(expected, Mapping):
                return False, "Checkpoint read-set entry is invalid."
            record_id = expected.get("record_id")
            if not isinstance(record_id, str) or not record_id:
                return False, "Checkpoint read-set record_id is invalid."
            try:
                current = self._data_store.get_record(record_id)
            except (KeyError, ValueError):
                return False, f"Referenced record is missing: {record_id}."
            if current.get("entity_type") != expected.get("entity_type") or current.get("version") != expected.get("version"):
                return False, f"Referenced record changed: {record_id}."
        references = data.get("record_references", {})
        opportunity_id = references.get("opportunity_id") if isinstance(references, Mapping) else None
        fingerprint = data.get("context_fingerprint")
        if opportunity_id and fingerprint:
            try:
                opportunity = self._data_store.get_record(opportunity_id)
            except KeyError:
                return False, f"Referenced opportunity is missing: {opportunity_id}."
            known = opportunity.get("data", {}).get("known")
            if not isinstance(known, Mapping):
                return False, "Persisted Opportunity context is missing."
            current_fingerprint = sha256(json.dumps(dict(known), sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")).hexdigest()
            if current_fingerprint != fingerprint:
                return False, "Persisted Opportunity context differs from the AG-01 checkpoint."
        candidate_set = data.get("candidate_set", [])
        if candidate_set and opportunity_id:
            try:
                opportunity = self._data_store.get_record(opportunity_id)
            except KeyError:
                return False, f"Referenced opportunity is missing: {opportunity_id}."
            known = opportunity.get("data", {}).get("known", {})
            product = known.get("product") if isinstance(known, Mapping) else None
            if not isinstance(product, str):
                return False, "Candidate query context is unavailable."
            current_candidates = [item["record_id"] for item in DataAccessService(self._data_store).search_internal(product, entity_type="party")]
            if sorted(current_candidates) != sorted(candidate_set):
                return False, "Internal search candidate membership changed."
        return True, ""

    def resume(self, workflow_id: str, resume_request_id: str, automation_run_id: str | None = None) -> dict[str, Any]:
        """Explicitly claim and execute exactly one checkpointed stage."""
        if not isinstance(resume_request_id, str) or not resume_request_id.strip():
            return {"workflow_id": workflow_id, "eligibility": "NOT_RESUMABLE", "executed": False, "reason": "resume_request_id is required."}
        if automation_run_id is not None and (not isinstance(automation_run_id, str) or not automation_run_id.strip()):
            return {"workflow_id": workflow_id, "eligibility": "NOT_RESUMABLE", "executed": False, "reason": "automation_run_id must be non-empty or None."}
        key = "RR-" + sha256(f"{workflow_id}\0{resume_request_id}".encode("utf-8")).hexdigest().upper()
        if self._data_store.record_exists(key):
            prior = self._data_store.get_record(key)["data"]
            return {**deepcopy(prior), "duplicate": True, "executed": False}
        inspection = self.inspect_resume(workflow_id)
        attempt_data = {"workflow_id": workflow_id, "resume_request_id": resume_request_id, "automation_run_id": automation_run_id, "eligibility": inspection["eligibility"], "result": None}
        try:
            self._data_store.create_record(key, "workflow_resume_attempts", attempt_data, "RECORDED", "WASITx Durable Resume")
        except ValueError:
            prior = self._data_store.get_record(key)["data"]
            return {**deepcopy(prior), "duplicate": True, "executed": False}
        self._audit("RESUME_REQUEST", workflow_id, f"Eligibility: {inspection['eligibility']}")
        if inspection["eligibility"] != "RESUMABLE":
            result = {"workflow_id": workflow_id, "eligibility": inspection["eligibility"], "executed": False, "reason": inspection["reason"], "next_stage": inspection.get("next_stage")}
            self._data_store.update_record(key, data={"result": result}, status="NOT_RESUMABLE", source="WASITx Durable Resume")
            self._audit("RESUME_NOT_RESUMABLE", workflow_id, result["reason"])
            return result
        record = self._data_store.get_record(workflow_id)
        if record["version"] != inspection.get("checkpoint_version"):
            result = {"workflow_id": workflow_id, "eligibility": "NOT_RESUMABLE", "executed": False, "reason": "Workflow checkpoint changed after eligibility inspection.", "blocking_condition": "STALE_CHECKPOINT"}
            self._data_store.update_record(key, data={"result": result}, status="NOT_RESUMABLE", source="WASITx Durable Resume")
            self._audit("RESUME_STALE_CHECKPOINT", workflow_id, result["reason"])
            return result
        claimed = self._data_store.compare_and_update_record(
            workflow_id, record["version"], record["status"],
            {"workflow_state": "RESUMING", "resume_request_id": resume_request_id, "active_stage_execution_id": None, "updated_at": _utc_timestamp()},
            "RESUMING", "WASITx Durable Resume",
        )
        if claimed is None:
            result = {"workflow_id": workflow_id, "eligibility": "NOT_RESUMABLE", "executed": False, "reason": "Workflow checkpoint changed before atomic claim.", "blocking_condition": "STALE_CHECKPOINT"}
            self._data_store.update_record(key, data={"result": result}, status="NOT_RESUMABLE", source="WASITx Durable Resume")
            self._audit("RESUME_STALE_CHECKPOINT", workflow_id, result["reason"])
            return result
        try:
            current_data = claimed["data"]
            stage = current_data["next_stage"]
            stage_execution_id = f"STG-{uuid4().hex.upper()}"
            ledger = list(current_data.get("stage_ledger", []))
            ledger.append({"stage_execution_id": stage_execution_id, "stage": stage, "status": "RUNNING", "attempt_count": 1, "started_at": _utc_timestamp(), "input_references": {k: current_data.get("record_references", {}).get(k) for k in ("opportunity_id", "party_id") if current_data.get("record_references", {}).get(k)}, "read_set_references": deepcopy(current_data.get("read_set_references", [])), "read_set_versions": deepcopy(current_data.get("read_set_versions", [])), "result_code": None, "ambiguous": False})
            claimed = self._data_store.update_record(workflow_id, data={"active_stage_execution_id": stage_execution_id, "stage_ledger": ledger}, status="RESUMING", source="WASITx Durable Resume")
            current_data = claimed["data"]
            self._audit("STAGE_CLAIM", workflow_id, stage)
            valid, reason = self._validate_read_set(current_data)
            if not valid:
                return self._finish_resume(workflow_id, key, "HOLD", False, reason, current_data.get("next_stage"))
            output = self._execute_resumed_stage(workflow_id, stage, current_data)
            valid, reason = self._validate_read_set(current_data)
            if not valid:
                return self._finish_resume(workflow_id, key, "HOLD", True, f"Read-set changed during stage; result discarded: {reason}", stage)
            action_executed = output["state"] not in {"WAITING_HUMAN", "BLOCKED", "NOT_RESUMABLE"}
            return self._finish_resume(workflow_id, key, output["state"], action_executed, output["reason"], output.get("next_stage"), output.get("references", {}))
        except Exception as exc:
            return self._finish_resume(workflow_id, key, "NOT_RESUMABLE", False, f"Resume stopped safely: {type(exc).__name__}.", None)

    def _finish_resume(self, workflow_id: str, attempt_id: str, state: str, executed: bool, reason: str, next_stage: str | None, references: Mapping[str, Any] | None = None) -> dict[str, Any]:
        record = self._data_store.get_record(workflow_id)
        data = record["data"]
        ledger = list(data.get("stage_ledger", []))
        active = next((e for e in reversed(ledger) if e.get("stage_execution_id") == data.get("active_stage_execution_id")), None)
        if active and active.get("status") == "RUNNING":
            no_execution = state in {"HOLD", "BLOCKED", "NOT_RESUMABLE"} and not executed
            ledger_status = "WAITING_HUMAN" if state == "WAITING_HUMAN" else ("COMPLETED" if executed else ("NOT_EXECUTED" if no_execution else "AMBIGUOUS"))
            active.update({"status": ledger_status, "completed_at": _utc_timestamp(), "result_code": state, "result_reference": deepcopy(dict(references or {})), "ambiguous": not executed and not no_execution})
        new_state = state
        merged_refs = {**data.get("record_references", {}), **dict(references or {})}
        read_versions = list(data.get("read_set_versions", []))
        for rid, entity in ((merged_refs.get("opportunity_id"), "opportunities"), (merged_refs.get("party_id"), "parties")):
            if isinstance(rid, str) and self._data_store.record_exists(rid):
                current = self._data_store.get_record(rid)
                read_versions = [x for x in read_versions if x.get("record_id") != rid]
                read_versions.append({"record_id": rid, "entity_type": entity, "version": current["version"]})
        for rid in merged_refs.get("verification_claim_ids", []):
            if isinstance(rid, str) and self._data_store.record_exists(rid):
                current = self._data_store.get_record(rid)
                read_versions = [x for x in read_versions if x.get("record_id") != rid]
                read_versions.append({"record_id": rid, "entity_type": current["entity_type"], "version": current["version"]})
        for rid in merged_refs.get("candidate_ids", []):
            if isinstance(rid, str) and self._data_store.record_exists(rid):
                current = self._data_store.get_record(rid)
                if current.get("entity_type") == "parties":
                    read_versions = [x for x in read_versions if x.get("record_id") != rid]
                    read_versions.append({"record_id": rid, "entity_type": "parties", "version": current["version"]})
        final = self._data_store.update_record(workflow_id, data={"workflow_state": new_state, "stage_state": "WAITING_HUMAN" if new_state == "WAITING_HUMAN" else ("COMPLETED" if executed else state), "active_stage_execution_id": None, "stage_ledger": ledger, "current_stage": data.get("next_stage"), "next_stage": next_stage, "resume_allowed": new_state == "PAUSED", "pause_reason": reason, "human_gate_request_id": merged_refs.get("human_gate_request_id", data.get("human_gate_request_id")), "record_references": merged_refs, "candidate_set": list(merged_refs.get("candidate_ids", data.get("candidate_set", []))), "read_set_versions": read_versions, "checkpoint_version": record["version"] + 1, "updated_at": _utc_timestamp()}, status=new_state, source="WASITx Durable Resume")
        eligibility = "RESUMABLE" if new_state == "PAUSED" and next_stage else "NOT_RESUMABLE"
        result = {"workflow_id": workflow_id, "eligibility": eligibility, "workflow_state": new_state, "current_stage": data.get("next_stage"), "next_stage": next_stage, "executed": executed, "reason": reason, "checkpoint_version": final["version"]}
        self._data_store.update_record(attempt_id, data={"result": result}, status=new_state, source="WASITx Durable Resume")
        self._audit("RESUME_STAGE_COMPLETED" if executed else "RESUME_STOPPED", workflow_id, reason)
        if executed:
            self._audit("STAGE_COMPLETION", workflow_id, f"{data.get('next_stage')} -> {next_stage or 'END'}")
        return result

    def _execute_resumed_stage(self, workflow_id: str, stage: str, data: Mapping[str, Any]) -> dict[str, Any]:
        opp_id = data.get("record_references", {}).get("opportunity_id")
        party_id = data.get("record_references", {}).get("party_id")
        if not isinstance(opp_id, str) or not self._data_store.record_exists(opp_id):
            return {"state": "NOT_RESUMABLE", "reason": "Persisted opportunity is missing.", "next_stage": None}
        opp = self._data_store.get_record(opp_id)
        # Recheck Guardian for every resumed action. Existing Agent APIs still
        # perform their normal Orchestrator/Runtime permission checks.
        action_agent = {"DATA_CONTEXT": "AG-01", "SEARCH": "AG-02", "VERIFICATION": "AG-03", "COMMERCIAL": "AG-04", "RELATIONS_PREPARATION": "AG-05", "GUARDIAN": "AG-06"}.get(stage)
        if action_agent is None:
            return {"state": "NOT_RESUMABLE", "reason": f"Unsupported resume stage: {stage}.", "next_stage": None}
        operation = {"AG-01": RuntimeAction.GET_OPPORTUNITY, "AG-02": Permission.SEARCH_INTERNAL, "AG-03": Permission.READ_DATA, "AG-04": Permission.ANALYZE, "AG-05": Permission.PREPARE_MESSAGE, "AG-06": Permission.ANALYZE}[action_agent]
        safe_context = {"opportunity_id": opp_id, **({"party_id": party_id} if party_id else {})}
        decision = self._guardian.evaluate(action_agent, operation, safe_context)
        self._audit("GUARDIAN_RECHECK", workflow_id, decision.decision.value)
        if decision.decision is GuardianDecisionType.BLOCK:
            return {"state": "BLOCKED", "reason": decision.reason, "next_stage": None}
        if decision.decision is GuardianDecisionType.ESCALATE:
            approved_gate = None
            gate_id = data.get("human_gate_request_id")
            if stage == "VERIFICATION" and gate_id and self._data_store.record_exists(gate_id):
                approved_gate = self._data_store.get_record(gate_id)
            if not (stage == "VERIFICATION" and approved_gate and approved_gate.get("status") == "APPROVED"):
                gate = self._entry_flow.submit(OrchestrationRequest(action_agent, operation, safe_context, reason=f"Durable Resume: {stage}"), reason=decision.reason)
                if gate.status is HumanGateStatus.PENDING and gate.gate_request_id:
                    self._entry_flow.link_workflow(gate.gate_request_id, workflow_id, pending_kind=_pending_kind_for_stage(stage))
                    return {"state": "WAITING_HUMAN", "reason": gate.reason, "next_stage": stage, "references": {"human_gate_request_id": gate.gate_request_id}}
                return {"state": "BLOCKED", "reason": gate.reason, "next_stage": None}
        if stage == "DATA_CONTEXT":
            flow = self._entry_flow.submit(OrchestrationRequest("AG-01", RuntimeAction.GET_OPPORTUNITY, {"opportunity_id": opp_id}, reason=f"Resume {workflow_id}: context read"), reason="Durable Resume context read")
            if flow.status is not HumanGateStatus.FINAL_ALLOWED or flow.orchestration_result is None or flow.orchestration_result.status is not OrchestrationStatus.COMPLETED:
                return {"state": "BLOCKED", "reason": flow.reason, "next_stage": None}
            return {"state": "PAUSED", "reason": "Opportunity context revalidated.", "next_stage": "SEARCH"}
        if stage == "SEARCH":
            known = opp.get("data", {}).get("known", {})
            product = known.get("product") if isinstance(known, Mapping) else None
            if not isinstance(product, str) or not product.strip():
                return {"state": "HOLD", "reason": "Persisted product context is unavailable.", "next_stage": None}
            result = self._search.search(product, entity_type="party", opportunity_id=opp_id, reason=f"Resume {workflow_id}: internal search")
            candidate_ids = [x["record_id"] for x in result.results if x.get("entity_type") == "party"]
            selected = party_id if party_id in candidate_ids else (candidate_ids[0] if len(candidate_ids) == 1 else None)
            if selected is None:
                return {"state": "HOLD", "reason": "Search candidate membership changed or requires explicit selection.", "next_stage": None}
            return {"state": "PAUSED", "reason": "Single existing candidate revalidated.", "next_stage": "VERIFICATION", "references": {"party_id": selected, "candidate_ids": candidate_ids}}
        if stage == "VERIFICATION":
            if not party_id:
                return {"state": "NOT_RESUMABLE", "reason": "Party reference is missing.", "next_stage": None}
            result = self._verification.verify(party_id, "products", opportunity_id=opp_id, approved_gate_request_id=data.get("human_gate_request_id"), workflow_id=workflow_id)
            if result.outcome == "PENDING":
                gate_id = result.human_gate_result.gate_request_id if result.human_gate_result else None
                if gate_id:
                    self._entry_flow.link_workflow(gate_id, workflow_id, pending_kind="verification")
                return {"state": "WAITING_HUMAN", "reason": result.reason, "next_stage": stage, "references": {"human_gate_request_id": gate_id} if gate_id else {}}
            if result.outcome != "COMPLETED" or result.status != "VERIFIED":
                return {"state": "HOLD", "reason": result.reason, "next_stage": None}
            claim_ids = [claim.get("claim_id") for claim in result.claims if isinstance(claim, Mapping) and claim.get("claim_id")]
            return {"state": "PAUSED", "reason": "Verification read completed.", "next_stage": "COMMERCIAL", "references": {"verification_claim_ids": claim_ids, "verification_field": "products"}}
        if stage == "COMMERCIAL":
            if not party_id:
                return {"state": "NOT_RESUMABLE", "reason": "Party reference is missing.", "next_stage": None}
            result = self._commercial.evaluate(opp_id, party_id)
            if result.get("status") != "COMPLETED" or result.get("recommendation_is_final_decision") is not False:
                return {"state": "HOLD", "reason": str(result.get("reason", "Commercial evaluation held.")), "next_stage": None}
            return {"state": "PAUSED", "reason": "Non-final commercial evaluation completed.", "next_stage": "RELATIONS_PREPARATION"}
        if stage == "RELATIONS_PREPARATION":
            if not party_id:
                return {"state": "NOT_RESUMABLE", "reason": "Party reference is missing.", "next_stage": None}
            result = self._relations.prepare(CommunicationType.FIRST_CONTACT, "TO_SUPPLIER", opportunity_id=opp_id, party_id=party_id)
            message = result.get("message")
            if result.get("status") != "DRAFT" or not isinstance(message, Mapping) or message.get("external_sending_available") is not False:
                if result.get("status") == "PENDING_APPROVAL" and isinstance(message, Mapping) and message.get("human_gate_request_id"):
                    gate_id = message["human_gate_request_id"]
                    self._entry_flow.link_workflow(gate_id, workflow_id, pending_kind="disclosure")
                    return {"state": "WAITING_HUMAN", "reason": str(result.get("reason", "Human approval is pending.")), "next_stage": stage, "references": {"human_gate_request_id": gate_id}}
                return {"state": "BLOCKED", "reason": str(result.get("reason", "Relations preparation blocked.")), "next_stage": None}
            return {"state": "PAUSED", "reason": "Draft prepared; no communication sent.", "next_stage": "GUARDIAN"}
        guardian = self._guardian.evaluate("AG-06", Permission.ANALYZE, {"opportunity_id": opp_id})
        if guardian.decision is GuardianDecisionType.BLOCK:
            return {"state": "BLOCKED", "reason": guardian.reason, "next_stage": None}
        if guardian.decision is GuardianDecisionType.ESCALATE:
            return {"state": "HOLD", "reason": guardian.reason, "next_stage": None}
        return {"state": "COMPLETED", "reason": "All supported stages are complete.", "next_stage": None}

    def _audit(self, action: str, workflow_id: str, reason: str) -> None:
        activity = create_activity_record(agent_id="AG-06", action=action, authorization="SYSTEM:WORKFLOW_COORDINATOR", result="RECORDED", reason=f"Workflow {workflow_id}: {reason}")
        self._data_store.create_activity(activity)

    def _run_once(self, request: WorkflowRequest, workflow_id: str) -> WorkflowResult:
        """Run supported stages in order, stopping on holds and escalations."""
        stages: dict[str, Any] = {}
        stage = WorkflowState.NEW.value
        try:
            safe_request = _copy_and_validate_request(request)
            stage = WorkflowState.INTELLIGENCE.value
            self._checkpoint_stage(workflow_id, stage)
            analysis_flow = self._entry_flow.submit(
                OrchestrationRequest(
                    agent_id="AG-01",
                    operation=Permission.ANALYZE,
                    input_data={
                        "request_text": safe_request.request_text,
                        "opportunity_id": safe_request.opportunity_id,
                        "prior_claims": safe_request.prior_claims,
                    },
                    reason=f"Workflow {workflow_id}: AG-01 request analysis.",
                ),
                reason=f"Workflow {workflow_id}: AG-01 request analysis.",
            )
            if analysis_flow.status is HumanGateStatus.PENDING:
                result = _workflow_result(
                    workflow_id,
                    WorkflowState.HUMAN_APPROVAL,
                    stage,
                    stages,
                    analysis_flow.reason,
                    analysis_flow.gate_request_id,
                )
                self._remember_pending(analysis_flow.gate_request_id, "entry", result)
                return result
            orchestration = analysis_flow.orchestration_result
            if (
                analysis_flow.status is HumanGateStatus.FINAL_BLOCKED
                or orchestration is None
                or orchestration.status is not OrchestrationStatus.COMPLETED
            ):
                stages["AG-01"] = {
                    "status": "BLOCKED",
                    "guardian_decision": analysis_flow.guardian_decision.decision.value,
                    "reason": analysis_flow.reason,
                }
                return _workflow_result(
                    workflow_id,
                    WorkflowState.BLOCKED,
                    stage,
                    stages,
                    analysis_flow.reason,
                )

            analysis_result = orchestration.result
            if not isinstance(analysis_result, Mapping):
                return _workflow_result(
                    workflow_id,
                    WorkflowState.BLOCKED,
                    stage,
                    stages,
                    "AG-01 returned an invalid result shape.",
                )
            analysis = analysis_result.get("analysis")
            review = analysis_result.get("opportunity_review")
            if not isinstance(analysis, Mapping) or not isinstance(review, Mapping):
                return _workflow_result(
                    workflow_id,
                    WorkflowState.BLOCKED,
                    stage,
                    stages,
                    "AG-01 result is missing analysis or opportunity review.",
                )
            stages["AG-01"] = deepcopy(dict(analysis_result))
            if (
                review.get("decision") != "PROCEED"
                or review.get("search_permitted") is not True
            ):
                return _workflow_result(
                    workflow_id,
                    WorkflowState.HOLD,
                    "QUALIFICATION",
                    stages,
                    "AG-01 qualification/review did not permit search.",
                )

            known = analysis.get("known")
            if not isinstance(known, Mapping):
                return _workflow_result(
                    workflow_id,
                    WorkflowState.HOLD,
                    "DATA_CONTEXT",
                    stages,
                    "AG-01 did not provide a usable transient opportunity context.",
                )
            product = known.get("product")
            if not isinstance(product, str) or not product.strip():
                return _workflow_result(
                    workflow_id,
                    WorkflowState.HOLD,
                    "SEARCH",
                    stages,
                    "No explicit product value is available for internal search.",
                )

            context_fingerprint = sha256(
                json.dumps(dict(known), sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
            ).hexdigest()
            self._complete_checkpoint_stage(
                workflow_id, stage, "DATA_CONTEXT", references={"context_fingerprint": context_fingerprint}
            )

            stage = "DATA_CONTEXT"
            self._checkpoint_stage(workflow_id, stage)
            context_flow = self._entry_flow.submit(
                OrchestrationRequest(
                    agent_id="AG-01",
                    operation=RuntimeAction.GET_OPPORTUNITY,
                    input_data={"opportunity_id": safe_request.opportunity_id},
                    reason=f"Workflow {workflow_id}: read-only opportunity context check.",
                ),
                reason=f"Workflow {workflow_id}: read-only opportunity context check.",
            )
            if context_flow.status is HumanGateStatus.PENDING:
                result = _workflow_result(
                    workflow_id,
                    WorkflowState.HUMAN_APPROVAL,
                    stage,
                    stages,
                    context_flow.reason,
                    context_flow.gate_request_id,
                )
                self._remember_pending(context_flow.gate_request_id, "entry", result)
                return result
            context_orchestration = context_flow.orchestration_result
            if (
                context_flow.status is HumanGateStatus.FINAL_BLOCKED
                or context_orchestration is None
                or context_orchestration.status is not OrchestrationStatus.COMPLETED
            ):
                return _workflow_result(
                    workflow_id,
                    WorkflowState.BLOCKED,
                    stage,
                    stages,
                    context_flow.reason,
                )
            opportunity_record = context_orchestration.result
            if not isinstance(opportunity_record, Mapping):
                return _workflow_result(
                    workflow_id,
                    WorkflowState.HOLD,
                    stage,
                    stages,
                    "No persisted opportunity exists for downstream agents; no record was created.",
                )
            persisted_data = opportunity_record.get("data")
            persisted_known = (
                persisted_data.get("known")
                if isinstance(persisted_data, Mapping)
                else None
            )
            if opportunity_record.get("status") not in {
                "QUALIFIED",
                "OPPORTUNITY REVIEW",
            } or not isinstance(persisted_known, Mapping):
                return _workflow_result(
                    workflow_id,
                    WorkflowState.HOLD,
                    stage,
                    stages,
                    "Downstream agents require an existing qualified opportunity context.",
                )
            if dict(persisted_known) != dict(known):
                return _workflow_result(
                    workflow_id,
                    WorkflowState.HOLD,
                    stage,
                    stages,
                    "Persisted opportunity context differs from AG-01 transient analysis; no facts were merged.",
                )
            stages["DATA_CONTEXT"] = {
                "opportunity_id": safe_request.opportunity_id,
                "status": opportunity_record.get("status"),
                "known": deepcopy(dict(persisted_known)),
                "source": "existing persisted opportunity; unchanged",
            }
            self._complete_checkpoint_stage(workflow_id, stage, "SEARCH", references={"opportunity_id": safe_request.opportunity_id})

            stage = WorkflowState.SEARCH.value
            self._checkpoint_stage(workflow_id, stage)
            search_result = self._search.search(
                product.strip(),
                entity_type="party",
                opportunity_id=safe_request.opportunity_id,
                reason=f"Workflow {workflow_id}: AG-02 internal search.",
            )
            stages["AG-02"] = {
                "status": search_result.status,
                "query": search_result.query,
                "entity_type": search_result.entity_type,
                "candidate_ids": [
                    item["record_id"] for item in search_result.results
                ],
                "reason": search_result.reason,
            }
            if search_result.status == "PENDING":
                result = _workflow_result(
                    workflow_id,
                    WorkflowState.HUMAN_APPROVAL,
                    stage,
                    stages,
                    search_result.reason,
                    getattr(search_result.governance, "gate_request_id", None),
                )
                self._remember_pending(result.human_gate_request_id, "unsupported_search", result)
                return result
            if search_result.status in {"BLOCKED", "ERROR", "NOT_IMPLEMENTED"}:
                return _workflow_result(
                    workflow_id,
                    WorkflowState.BLOCKED,
                    stage,
                    stages,
                    search_result.reason,
                )
            candidates = [
                item["record_id"]
                for item in search_result.results
                if item.get("entity_type") == "party"
            ]
            if safe_request.party_id is not None:
                if safe_request.party_id not in candidates:
                    return _workflow_result(
                        workflow_id,
                        WorkflowState.HOLD,
                        stage,
                        stages,
                        "The caller-selected party is not among AG-02 search results.",
                    )
                party_id = safe_request.party_id
            elif len(candidates) == 1:
                party_id = candidates[0]
            elif not candidates:
                return _workflow_result(
                    workflow_id,
                    WorkflowState.HOLD,
                    stage,
                    stages,
                    "AG-02 found no local party candidate.",
                )
            else:
                return _workflow_result(
                    workflow_id,
                    WorkflowState.HOLD,
                    stage,
                    stages,
                    "AG-02 found multiple parties; caller selection is required.",
                )
            stages["SEARCH_HANDOFF"] = {
                "opportunity_id": safe_request.opportunity_id,
                "party_id": party_id,
                "analysis_context": deepcopy(dict(known)),
                "persisted": False,
            }
            self._complete_checkpoint_stage(
                workflow_id, stage, "VERIFICATION",
                references={"party_id": party_id, "candidate_ids": candidates},
            )

            stage = WorkflowState.VERIFICATION.value
            self._checkpoint_stage(workflow_id, stage)
            verification = self._verification.verify(
                party_id,
                "products",
                opportunity_id=safe_request.opportunity_id,
            )
            verification_summary = _verification_summary(verification)
            stages["AG-03"] = verification_summary
            if verification.outcome == "PENDING":
                gate_id = (
                    verification.human_gate_result.gate_request_id
                    if verification.human_gate_result is not None
                    else None
                )
                result = _workflow_result(
                    workflow_id,
                    WorkflowState.HUMAN_APPROVAL,
                    stage,
                    stages,
                    verification.reason,
                    gate_id,
                )
                self._remember_pending(gate_id, "verification", result)
                return result
            if verification.outcome == "BLOCKED":
                return _workflow_result(
                    workflow_id,
                    WorkflowState.BLOCKED,
                    stage,
                    stages,
                    verification.reason,
                )
            if verification.outcome != "COMPLETED" or verification.status != "VERIFIED":
                return _workflow_result(
                    workflow_id,
                    WorkflowState.HOLD,
                    stage,
                    stages,
                    "AG-03 did not return a VERIFIED product claim.",
                )
            stages["VERIFICATION_HANDOFF"] = {
                "party_id": party_id,
                "field": "products",
                "status": verification.status,
                "claim_mutation": False,
            }
            self._complete_checkpoint_stage(
                workflow_id, stage, "COMMERCIAL",
                references={"party_id": party_id, "verification_field": "products"},
            )

            stage = WorkflowState.COMMERCIAL.value
            self._checkpoint_stage(workflow_id, stage)
            commercial = self._commercial.evaluate(
                safe_request.opportunity_id,
                party_id,
            )
            stages["AG-04"] = _commercial_summary(commercial)
            if commercial.get("status") == "HOLD":
                return _workflow_result(
                    workflow_id,
                    WorkflowState.HOLD,
                    stage,
                    stages,
                    str(commercial.get("reason", "Commercial stage requires more context.")),
                )
            if commercial.get("status") != "COMPLETED":
                return _workflow_result(
                    workflow_id,
                    WorkflowState.BLOCKED,
                    stage,
                    stages,
                    str(commercial.get("reason", "Commercial stage failed safely.")),
                )
            if commercial.get("recommendation_is_final_decision") is not False:
                return _workflow_result(
                    workflow_id,
                    WorkflowState.BLOCKED,
                    stage,
                    stages,
                    "AG-04 result violated the non-final evaluation boundary.",
                )
            self._complete_checkpoint_stage(workflow_id, stage, "RELATIONS_PREPARATION", references={"party_id": party_id})

            stage = WorkflowState.RELATIONS_PREPARATION.value
            self._checkpoint_stage(workflow_id, stage)
            relation_result = self._relations.prepare(
                CommunicationType.FIRST_CONTACT,
                "TO_SUPPLIER",
                opportunity_id=safe_request.opportunity_id,
                party_id=party_id,
                sensitive_information_requested=list(
                    safe_request.sensitive_information_requested
                ),
            )
            message = relation_result.get("message")
            stages["AG-05"] = _relations_summary(relation_result)
            if relation_result.get("status") == "PENDING_APPROVAL":
                gate_id = (
                    message.get("human_gate_request_id")
                    if isinstance(message, Mapping)
                    else None
                )
                result = _workflow_result(
                    workflow_id,
                    WorkflowState.HUMAN_APPROVAL,
                    stage,
                    stages,
                    str(relation_result.get("reason", "Human approval is pending.")),
                    gate_id,
                )
                self._remember_pending(gate_id, "disclosure", result)
                return result
            if relation_result.get("status") != "DRAFT":
                state = (
                    WorkflowState.BLOCKED
                    if relation_result.get("status") in {"BLOCKED", "ERROR"}
                    else WorkflowState.HOLD
                )
                return _workflow_result(
                    workflow_id,
                    state,
                    stage,
                    stages,
                    str(relation_result.get("reason", "AG-05 could not prepare a draft.")),
                )
            if not isinstance(message, Mapping) or message.get("external_sending_available") is not False:
                return _workflow_result(
                    workflow_id,
                    WorkflowState.BLOCKED,
                    stage,
                    stages,
                    "AG-05 did not confirm that external sending is disabled.",
                )
            self._complete_checkpoint_stage(workflow_id, stage, "GUARDIAN", references={"party_id": party_id})

            stage = WorkflowState.GUARDIAN.value
            self._checkpoint_stage(workflow_id, stage)
            guardian_decision = self._guardian.evaluate(
                "AG-06",
                Permission.ANALYZE,
                {"opportunity_id": safe_request.opportunity_id},
            )
            stages["AG-06"] = {
                "decision": guardian_decision.decision.value,
                "authorization_status": guardian_decision.authorization_status,
                "scope": "AG-06 ANALYZE authorization only; no commercial decision.",
                "reason": guardian_decision.reason,
            }
            if guardian_decision.decision is GuardianDecisionType.BLOCK:
                return _workflow_result(
                    workflow_id,
                    WorkflowState.BLOCKED,
                    stage,
                    stages,
                    guardian_decision.reason,
                    guardian_decision=guardian_decision,
                )
            if guardian_decision.decision is GuardianDecisionType.ESCALATE:
                return _workflow_result(
                    workflow_id,
                    WorkflowState.ESCALATE,
                    stage,
                    stages,
                    "Guardian escalated; this ANALYZE check does not create a Human Gate request.",
                    guardian_decision=guardian_decision,
                )
            self._complete_checkpoint_stage(workflow_id, stage, None, result_code="COMPLETED")
            return _workflow_result(
                workflow_id,
                WorkflowState.COMPLETED,
                stage,
                stages,
                "All supported stages completed; no final commercial decision was made.",
                guardian_decision=guardian_decision,
            )
        except (TypeError, ValueError) as exc:
            return _workflow_result(
                workflow_id,
                WorkflowState.BLOCKED,
                stage,
                stages,
                f"Invalid workflow input: {exc}",
            )
        except Exception as exc:
            return _workflow_result(
                workflow_id,
                WorkflowState.BLOCKED,
                stage,
                stages,
                f"Workflow stopped safely at {stage}: {type(exc).__name__}: {exc}",
            )

    def decide_human(
        self,
        gate_request_id: str,
        decision: HumanDecision,
        *,
        reason: str = "",
    ) -> WorkflowResult:
        """Delegate a pending decision to its existing Agent/Human Gate API."""
        result = self._decide_human_once(
            gate_request_id,
            decision,
            reason=reason,
        )
        try:
            self._data_store.update_record(
                result.workflow_id,
                data=_workflow_record_data(result, self._data_store),
                status=result.state.value,
                source="WASITx Six-Agent Workflow Coordinator",
            )
        except Exception as exc:
            return replace(
                result,
                state=WorkflowState.BLOCKED,
                current_stage="PERSISTENCE",
                reason=f"Workflow decision could not be persisted: {type(exc).__name__}: {exc}",
            )
        return result

    def _decide_human_once(
        self,
        gate_request_id: str,
        decision: HumanDecision,
        *,
        reason: str = "",
    ) -> WorkflowResult:
        if not isinstance(gate_request_id, str) or not gate_request_id.strip():
            raise ValueError("gate_request_id must be a non-empty string.")
        pending = self._pending.pop(gate_request_id, None)
        if pending is None:
            raise KeyError(f"Workflow approval {gate_request_id!r} is not pending.")
        if pending.kind == "disclosure":
            decision_result = self._relations.decide_disclosure(
                gate_request_id,
                decision,
                reason=reason,
            )
            stages = deepcopy(dict(pending.result.stages))
            stages["HUMAN_APPROVAL_RESULT"] = deepcopy(decision_result)
            return _workflow_result(
                pending.result.workflow_id,
                WorkflowState.BLOCKED,
                "HUMAN_APPROVAL",
                stages,
                "Approval did not grant AG-05 disclosure permission; no information was disclosed.",
                gate_request_id,
            )
        if pending.kind == "verification":
            verification_result = self._verification.decide_human(
                gate_request_id,
                decision,
                reason=reason,
            )
            stages = deepcopy(dict(pending.result.stages))
            stages["HUMAN_APPROVAL_RESULT"] = _verification_summary(verification_result)
            state = (
                WorkflowState.BLOCKED
                if verification_result.outcome == "BLOCKED"
                else WorkflowState.HOLD
            )
            return _workflow_result(
                pending.result.workflow_id,
                state,
                "HUMAN_APPROVAL",
                stages,
                "Human review authorized the read only; the claim remains unresolved and downstream evaluation did not run.",
                gate_request_id,
            )
        if pending.kind == "entry":
            gate_result = self._entry_flow.decide(
                gate_request_id,
                decision,
                reason=reason,
            )
            stages = deepcopy(dict(pending.result.stages))
            stages["HUMAN_APPROVAL_RESULT"] = {
                "status": gate_result.status.value,
                "guardian_decision": gate_result.guardian_decision.decision.value,
                "orchestration_status": (
                    gate_result.orchestration_result.status.value
                    if gate_result.orchestration_result is not None
                    else None
                ),
            }
            state = (
                WorkflowState.HOLD
                if gate_result.status is HumanGateStatus.FINAL_ALLOWED
                else WorkflowState.BLOCKED
            )
            return _workflow_result(
                pending.result.workflow_id,
                state,
                "HUMAN_APPROVAL",
                stages,
                "Entry review completed; coordinator does not resume the workflow automatically.",
                gate_request_id,
            )
        stages = deepcopy(dict(pending.result.stages))
        stages["HUMAN_APPROVAL_RESULT"] = {
            "status": "UNAVAILABLE",
            "reason": "This Agent has no public Human Gate decision API.",
        }
        return _workflow_result(
            pending.result.workflow_id,
            WorkflowState.BLOCKED,
            "HUMAN_APPROVAL",
            stages,
            "Human Gate continuation is unavailable through the existing public Agent API.",
            gate_request_id,
        )

    def record_human_decision(
        self,
        gate_request_id: str,
        decision: HumanDecision,
        *,
        reason: str = "",
        actor_reference: str | None = None,
    ) -> WorkflowResult:
        """Persist a human decision without continuing any workflow stage."""
        try:
            decision = HumanDecision(decision)
        except (TypeError, ValueError) as exc:
            raise ValueError("decision must be APPROVED or REJECTED.") from exc
        gate_data = self._entry_flow.record_decision(
            gate_request_id,
            decision,
            reason=reason,
            actor_reference=actor_reference,
        )
        workflow_id = gate_data.get("workflow_id")
        if not isinstance(workflow_id, str) or not workflow_id:
            raise KeyError("Human Gate request is not linked to a workflow.")
        workflow = self._data_store.get_record(workflow_id)
        data = workflow.get("data", {})
        state = WorkflowState.BLOCKED if decision is HumanDecision.REJECTED else WorkflowState.HOLD
        if data.get("human_gate_decision") == decision.value:
            return _workflow_result(
                workflow_id,
                state,
                str(data.get("current_stage", "HUMAN_APPROVAL")),
                {},
                "Human decision was already recorded; no workflow stage was resumed or executed.",
                gate_request_id,
            )
        self._data_store.update_record(
            workflow_id,
            data={
                "workflow_state": "REJECTED" if decision is HumanDecision.REJECTED else "PAUSED",
                "stage_state": "PAUSED",
                "waiting_for": None,
                "human_gate_decision": decision.value,
                "human_actor_reference": actor_reference,
                "human_actor_identity_verified": False,
                "resume_allowed": False,
                "checkpoint_version": workflow["version"] + 1,
                "pause_reason": "HUMAN_DECISION_RECORDED_NO_AUTOMATIC_RESUME",
                "updated_at": _utc_timestamp(),
            },
            status=state.value,
            source="WASITx Durable Workflow Recovery",
        )
        return _workflow_result(
            workflow_id,
            state,
            str(data.get("current_stage", "HUMAN_APPROVAL")),
            {},
            "Human decision recorded; no workflow stage was resumed or executed.",
            gate_request_id,
        )

    def _remember_pending(
        self,
        gate_request_id: str | None,
        kind: str,
        result: WorkflowResult,
    ) -> None:
        if gate_request_id is not None:
            self._pending[gate_request_id] = _PendingStep(kind, deepcopy(result))


def _copy_and_validate_request(request: WorkflowRequest) -> WorkflowRequest:
    if not isinstance(request, WorkflowRequest):
        raise TypeError("request must be a WorkflowRequest instance.")
    if not isinstance(request.request_text, str) or not request.request_text.strip():
        raise ValueError("request_text must be a non-empty string.")
    if not isinstance(request.opportunity_id, str) or not request.opportunity_id.strip():
        raise ValueError("opportunity_id must be a non-empty string.")
    if request.party_id is not None and (
        not isinstance(request.party_id, str) or not request.party_id.strip()
    ):
        raise ValueError("party_id must be a non-empty string or None.")
    if request.prior_claims is not None and (
        not isinstance(request.prior_claims, Mapping)
        or any(not isinstance(items, list) for items in request.prior_claims.values())
    ):
        raise ValueError("prior_claims must map field names to lists of claims.")
    sensitive = request.sensitive_information_requested
    if not isinstance(sensitive, (tuple, list)) or any(
        not isinstance(item, str) or not item.strip() for item in sensitive
    ):
        raise ValueError("sensitive_information_requested must be a list or tuple of non-empty strings.")
    return replace(
        request,
        request_text=request.request_text.strip(),
        opportunity_id=request.opportunity_id.strip(),
        prior_claims=(deepcopy(dict(request.prior_claims)) if request.prior_claims is not None else None),
        party_id=request.party_id.strip() if request.party_id is not None else None,
        sensitive_information_requested=tuple(item.strip() for item in sensitive),
    )


def _workflow_result(
    workflow_id: str,
    state: WorkflowState,
    current_stage: str,
    stages: Mapping[str, Any],
    reason: str,
    human_gate_request_id: str | None = None,
    *,
    guardian_decision: GuardianDecision | None = None,
) -> WorkflowResult:
    safe_stages = deepcopy(dict(stages))
    if guardian_decision is not None:
        safe_stages.setdefault(
            "GUARDIAN_DECISION",
            {
                "decision": guardian_decision.decision.value,
                "reason": guardian_decision.reason,
            },
        )
    return WorkflowResult(
        workflow_id=workflow_id,
        state=state,
        current_stage=current_stage,
        stages=safe_stages,
        reason=reason,
        human_gate_request_id=human_gate_request_id,
        final_decision=None,
    )


def _verification_summary(result: Any) -> dict[str, Any]:
    gate = getattr(result, "human_gate_result", None)
    return {
        "outcome": getattr(result, "outcome", "ERROR"),
        "party_id": getattr(result, "party_id", None),
        "field": getattr(result, "field", None),
        "status": getattr(result, "status", "ERROR"),
        "conflict": getattr(result, "conflict", False),
        "guardian_decision": (
            result.guardian_decision.decision.value
            if getattr(result, "guardian_decision", None) is not None
            else None
        ),
        "human_gate_status": gate.status.value if gate is not None else None,
        "human_gate_request_id": gate.gate_request_id if gate is not None else None,
        "reason": getattr(result, "reason", ""),
    }


def _commercial_summary(result: Mapping[str, Any]) -> dict[str, Any]:
    keys = (
        "status",
        "opportunity_id",
        "party_id",
        "fit_score",
        "confidence",
        "commercial_value",
        "risk_score",
        "risk_level",
        "overall_score",
        "recommendation",
        "recommendation_is_final_decision",
        "human_final_decision",
        "unassessed_criteria",
        "uncertainties",
        "persisted",
        "reason",
    )
    return {key: deepcopy(result[key]) for key in keys if key in result}


def _relations_summary(result: Mapping[str, Any]) -> dict[str, Any]:
    message = result.get("message")
    summary: dict[str, Any] = {
        "status": result.get("status"),
        "reason": result.get("reason"),
    }
    if isinstance(message, Mapping):
        summary["message"] = {
            key: deepcopy(message[key])
            for key in (
                "message_id",
                "communication_type",
                "direction",
                "subject",
                "body",
                "requested_information",
                "included_information",
                "excluded_information",
                "approval_required",
                "status",
                "external_sending_available",
                "human_gate_request_id",
                "disclosure_review",
            )
            if key in message
        }
    return summary


def _initial_workflow_record(
    workflow_id: str,
    opportunity_id: str | None,
    timestamp: str,
    data_store: DataStore,
) -> dict[str, Any]:
    references: dict[str, Any] = {
        "opportunity_id": opportunity_id,
        "opportunity_version_at_start": None,
        "opportunity_version_at_checkpoint": None,
        "party_id": None,
        "party_version_at_checkpoint": None,
    }
    if opportunity_id and data_store.record_exists(opportunity_id):
        record = data_store.get_record(opportunity_id)
        references["opportunity_version_at_start"] = record.get("version")
        references["opportunity_version_at_checkpoint"] = record.get("version")
    return {
        "checkpoint_schema_version": 2,
        "workflow_id": workflow_id,
        "state": "RUNNING",
        "workflow_state": "RUNNING",
        "current_stage": "NEW",
        "next_stage": None,
        "completed_stage_names": [],
        "completed_stages": [],
        "stage_state": "NOT_STARTED",
        "checkpoint_id": f"CP-{workflow_id}",
        "checkpoint_version": 1,
        "record_references": references,
        "read_set_references": ([{"record_id": opportunity_id, "entity_type": "opportunities"}] if opportunity_id and data_store.record_exists(opportunity_id) else []),
        "read_set_versions": ([{"record_id": opportunity_id, "entity_type": "opportunities", "version": data_store.get_record(opportunity_id).get("version")}] if opportunity_id and data_store.record_exists(opportunity_id) else []),
        "stage_ledger": [],
        "active_stage_execution_id": None,
        "context_fingerprint": None,
        "candidate_set": [],
        "resume_request_ids": [],
        "human_gate_request_id": None,
        "pending_kind": None,
        "attempt_count": 1,
        "waiting_for": None,
        "resume_allowed": False,
        "final_decision": None,
        "created_at": timestamp,
        "updated_at": timestamp,
        "pause_reason": None,
    }


def _workflow_record_data(result: WorkflowResult, data_store: DataStore | None = None) -> dict[str, Any]:
    try:
        prior = data_store.get_record(result.workflow_id).get("data", {}) if data_store else {}
    except KeyError:
        prior = {}
    current_stage = result.current_stage
    state = result.state.value
    durable_state = {
        WorkflowState.HUMAN_APPROVAL.value: "WAITING_HUMAN",
        WorkflowState.ESCALATE.value: "HOLD",
    }.get(state, state)
    pending_kind = _pending_kind_for_stage(current_stage) if state == "HUMAN_APPROVAL" else None
    completed = list(prior.get("completed_stages", []))
    current = prior.get("current_stage")
    if current and current not in {"NEW", current_stage} and prior.get("stage_state") == "IN_PROGRESS":
        if current not in completed:
            completed.append(current)
    if state in {WorkflowState.COMPLETED.value, WorkflowState.HOLD.value, WorkflowState.BLOCKED.value}:
        if current_stage not in {"NEW", "PERSISTENCE"} and current_stage not in completed:
            completed.append(current_stage)
    refs = dict(prior.get("record_references", {}))
    opportunity_id = refs.get("opportunity_id") or prior.get("opportunity_id")
    handoff = result.stages.get("SEARCH_HANDOFF", {})
    party_id = handoff.get("party_id") if isinstance(handoff, Mapping) else None
    if data_store is not None and opportunity_id and data_store.record_exists(opportunity_id):
        current_opportunity = data_store.get_record(opportunity_id)
        refs["opportunity_version_at_checkpoint"] = current_opportunity.get("version")
        refs["opportunity_id"] = opportunity_id
    if data_store is not None and isinstance(party_id, str) and data_store.record_exists(party_id):
        refs["party_id"] = party_id
        refs["party_version_at_checkpoint"] = data_store.get_record(party_id).get("version")
    ledger = list(prior.get("stage_ledger", []))
    active_id = prior.get("active_stage_execution_id")
    if state == WorkflowState.HUMAN_APPROVAL.value and active_id:
        for item in reversed(ledger):
            if item.get("stage_execution_id") == active_id and item.get("status") == "RUNNING":
                item.update({"status": "WAITING_HUMAN", "completed_at": _utc_timestamp(), "result_code": "HUMAN_GATE_PENDING"})
                break
    elif state in {
        WorkflowState.COMPLETED.value,
        WorkflowState.HOLD.value,
        WorkflowState.BLOCKED.value,
    } and active_id:
        for item in reversed(ledger):
            if item.get("stage_execution_id") == active_id and item.get("status") == "RUNNING":
                item.update(
                    {
                        "status": "FINISHED",
                        "completed_at": _utc_timestamp(),
                        "result_code": state,
                    }
                )
                break
    return {
        "checkpoint_schema_version": prior.get("checkpoint_schema_version", 2),
        "workflow_id": result.workflow_id,
        "state": state,
        "workflow_state": durable_state,
        "current_stage": current_stage,
        "next_stage": current_stage if state == WorkflowState.HUMAN_APPROVAL.value else None,
        "completed_stage_names": list(result.stages),
        "completed_stages": completed,
        "stage_state": "WAITING_HUMAN" if durable_state == "WAITING_HUMAN" else "FINISHED",
        "checkpoint_id": prior.get("checkpoint_id", f"CP-{result.workflow_id}"),
        "checkpoint_version": (data_store.get_record(result.workflow_id).get("version", 0) + 1) if data_store else prior.get("checkpoint_version"),
        "record_references": refs,
        "read_set_references": prior.get("read_set_references", []),
        "read_set_versions": prior.get("read_set_versions", []),
        "stage_ledger": ledger,
        "active_stage_execution_id": None if state in {
            WorkflowState.HUMAN_APPROVAL.value,
            WorkflowState.COMPLETED.value,
            WorkflowState.HOLD.value,
            WorkflowState.BLOCKED.value,
        } else prior.get("active_stage_execution_id"),
        "context_fingerprint": prior.get("context_fingerprint"),
        "candidate_set": prior.get("candidate_set", []),
        "resume_request_ids": prior.get("resume_request_ids", []),
        "opportunity_id": opportunity_id,
        "party_id": party_id,
        "human_gate_request_id": result.human_gate_request_id,
        "pending_kind": pending_kind,
        "waiting_for": "HUMAN_DECISION" if durable_state == "WAITING_HUMAN" else None,
        "resume_allowed": False,
        "final_decision": None,
        "reason": result.reason,
        "updated_at": _utc_timestamp(),
        "pause_reason": result.reason if durable_state in {"HOLD", "BLOCKED", "ESCALATE"} else None,
    }


def _pending_kind_for_stage(stage: Any) -> str:
    return {
        "RELATIONS_PREPARATION": "disclosure",
        "VERIFICATION": "verification",
        "INTELLIGENCE": "entry",
        "DATA_CONTEXT": "entry",
    }.get(stage, "unsupported_search" if stage == "SEARCH" else "entry")


def _utc_timestamp() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _resume_inspection(workflow_id, eligibility, current_state, next_stage, reason, checkpoint_version, blocking_condition):
    return {
        "workflow_id": workflow_id,
        "eligibility": eligibility,
        "status": eligibility,
        "current_state": current_state,
        "next_stage": next_stage,
        "reason": reason,
        "checkpoint_version": checkpoint_version,
        "blocking_condition": blocking_condition,
        "executed": False,
    }
