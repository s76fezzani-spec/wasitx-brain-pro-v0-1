"""Local end-to-end coordination using existing WASITx components."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, replace
from enum import Enum
from threading import Lock
from typing import Any
from uuid import uuid4

from agent_foundation import ActivityRecord, create_activity_record, get_agent
from agent_runtime import AgentRuntime, RuntimeAction
from agent_task import AgentTask, create_agent_task
from core_engine import analyze_request
from data_access import DataAccessService
from data_store import DataStore
from evaluation_engine import EvaluationEngine
from guardian_runtime import GuardianDecision, GuardianRuntime
from human_gate_integration import (
    HumanDecision,
    HumanGateIntegration,
    HumanGateIntegrationResult,
    HumanGateStatus,
)
from matching_engine import MatchingEngine
from opportunity_manager import OpportunityManager
from opportunity_pipeline import OpportunityPipeline
from opportunity_review import OpportunityReviewEngine
from orchestrator import OrchestrationRequest, Orchestrator
from party_registry import PartyRegistry


class CoreIntegrationStatus(str, Enum):
    COMPLETED = "COMPLETED"
    HOLD = "HOLD"
    PENDING = "PENDING"
    BLOCKED = "BLOCKED"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class CoreIntegrationRequest:
    request_text: str
    opportunity_id: str
    prior_claims: Mapping[str, list[dict[str, Any]]] | None = None
    assessments: list[Mapping[str, Any]] | None = None
    agent_id: str = "AG-01"
    runtime_action: str | RuntimeAction = RuntimeAction.GET_OPPORTUNITY
    runtime_input: Mapping[str, Any] | None = None
    reason: str = "Read the qualified opportunity through the controlled runtime."


@dataclass(frozen=True, slots=True)
class CoreIntegrationResult:
    """Defensive snapshot of the workflow stages and final governance state."""

    integration_id: str
    status: CoreIntegrationStatus
    request: CoreIntegrationRequest
    analysis: dict[str, Any] | None
    opportunity_review: dict[str, Any] | None
    opportunity: dict[str, Any] | None
    pipeline: dict[str, Any] | None
    task: AgentTask | None
    guardian_decision: GuardianDecision | None
    human_gate_result: HumanGateIntegrationResult | None
    activities: tuple[ActivityRecord, ...]
    reason: str


@dataclass(frozen=True, slots=True)
class _PendingWorkflow:
    result: CoreIntegrationResult
    gate_request_id: str


class CoreIntegration:
    """Run a bounded local flow across the existing WASITx components."""

    def __init__(
        self,
        data_store: DataStore,
        *,
        party_registry: PartyRegistry | None = None,
        opportunity_manager: OpportunityManager | None = None,
        review_engine: OpportunityReviewEngine | None = None,
        matching_engine: MatchingEngine | None = None,
        evaluation_engine: EvaluationEngine | None = None,
        runtime: AgentRuntime | None = None,
        guardian: GuardianRuntime | None = None,
        orchestrator: Orchestrator | None = None,
        human_gate: HumanGateIntegration | None = None,
    ) -> None:
        if not isinstance(data_store, DataStore):
            raise ValueError("data_store must be a DataStore instance.")
        self._data_store = data_store
        self._party_registry = party_registry or PartyRegistry(data_store)
        self._opportunity_manager = opportunity_manager or OpportunityManager(
            data_store
        )
        self._review_engine = review_engine or OpportunityReviewEngine()
        self._matching_engine = matching_engine or MatchingEngine()
        self._evaluation_engine = evaluation_engine or EvaluationEngine()
        self._data_access = DataAccessService(data_store)
        self._runtime = runtime or AgentRuntime(self._data_access)
        self._guardian = guardian or GuardianRuntime(data_store)
        self._orchestrator = orchestrator or Orchestrator(self._runtime)
        self._human_gate = human_gate or HumanGateIntegration(
            self._guardian,
            self._orchestrator,
            data_store,
        )
        self._pipeline = OpportunityPipeline(
            self._party_registry,
            self._review_engine,
            self._matching_engine,
            self._evaluation_engine,
            data_store,
        )
        self._pending_workflows: dict[str, _PendingWorkflow] = {}
        self._lock = Lock()

    def run(self, request: CoreIntegrationRequest) -> CoreIntegrationResult:
        """Run qualification, opportunity review, local matching, and governance."""
        integration_id = f"CORE-{uuid4().hex.upper()}"
        if not isinstance(request, CoreIntegrationRequest):
            return self._failure_result(
                integration_id,
                _empty_request(),
                "request must be a CoreIntegrationRequest instance.",
            )
        safe_request = _copy_request(request)
        self._record_event(
            integration_id,
            "CORE_INTEGRATION_STARTED",
            safe_request,
            "Integration workflow started.",
        )

        try:
            _validate_request(safe_request)
            if get_agent(safe_request.agent_id) is None:
                blocked = self._failure_result(
                    integration_id,
                    safe_request,
                    f"Unknown Agent ID: {safe_request.agent_id!r}.",
                    status=CoreIntegrationStatus.BLOCKED,
                )
                return self._complete_result(
                    blocked,
                    event_action="CORE_INTEGRATION_FINAL",
                )

            analysis = analyze_request(
                safe_request.request_text,
                safe_request.opportunity_id,
                (
                    deepcopy(dict(safe_request.prior_claims))
                    if safe_request.prior_claims is not None
                    else None
                ),
            )
            review = self._review_engine.review(
                opportunity_id=analysis["opportunity"]["id"],
                status=analysis["opportunity"]["status"],
                known=analysis["known"],
                missing=analysis["missing"],
                conflicts=analysis["conflicting_fields"],
            )
            self._record_event(
                integration_id,
                "CORE_INTELLIGENCE_RESULT",
                safe_request,
                (
                    f"Qualification: {analysis['opportunity']['status']}; "
                    f"review: {review['decision']}."
                ),
            )
            if (
                analysis["opportunity"]["status"] != "QUALIFIED"
                or review["decision"] != "PROCEED"
            ):
                held_result = self._build_result(
                    integration_id=integration_id,
                    status=CoreIntegrationStatus.HOLD,
                    request=safe_request,
                    analysis=analysis,
                    opportunity_review=review,
                    opportunity=None,
                    pipeline=None,
                    task=None,
                    guardian_decision=None,
                    human_gate_result=None,
                    activities=(),
                    reason="Request is incomplete or held; commercial workflow stopped.",
                )
                return self._complete_result(
                    held_result,
                    event_action="CORE_INTEGRATION_FINAL",
                )

            opportunity = self._get_or_create_opportunity(
                integration_id,
                safe_request,
                analysis["known"],
            )
            pipeline_input = {
                "id": safe_request.opportunity_id,
                "status": "QUALIFIED",
                "known": deepcopy(analysis["known"]),
                "missing": deepcopy(analysis["missing"]),
                "conflicting_fields": deepcopy(
                    analysis["conflicting_fields"]
                ),
            }
            pipeline = self._pipeline.run(
                pipeline_input,
                (
                    [deepcopy(dict(item)) for item in safe_request.assessments]
                    if safe_request.assessments is not None
                    else None
                ),
            )
            self._record_event(
                integration_id,
                "CORE_MATCHING_EVALUATION_RESULT",
                safe_request,
                (
                    f"Pipeline: {pipeline['pipeline_status']}; "
                    f"candidates: {pipeline['number_of_candidates']}."
                ),
            )

            party_id = (
                pipeline["candidates"][0]["party_id"]
                if pipeline["candidates"]
                else None
            )
            runtime_input = _build_runtime_input(
                safe_request,
                party_id=party_id,
            )

            task = create_agent_task(
                agent_id=safe_request.agent_id,
                action=_action_name(safe_request.runtime_action),
                input=runtime_input,
                opportunity_id=safe_request.opportunity_id,
                party_id=party_id,
            )
            self._record_event(
                integration_id,
                "CORE_AGENT_TASK_CREATED",
                safe_request,
                f"Task {task.task_id} created with PENDING authorization.",
                party_id=party_id,
            )

            orchestration_request = OrchestrationRequest(
                agent_id=safe_request.agent_id,
                operation=safe_request.runtime_action,
                input_data=runtime_input,
                reason=safe_request.reason,
            )
            gate_result = self._human_gate.submit(
                orchestration_request,
                reason=(
                    f"Core integration: {integration_id}. "
                    f"{safe_request.reason}"
                ),
            )
            self._record_event(
                integration_id,
                "CORE_GOVERNANCE_RESULT",
                safe_request,
                (
                    f"Guardian: {gate_result.guardian_decision.decision.value}; "
                    f"Human Gate: {gate_result.status.value}."
                ),
                party_id=party_id,
            )
            status = _map_gate_status(gate_result.status)
            final_reason = gate_result.reason
            result = self._build_result(
                integration_id=integration_id,
                status=status,
                request=safe_request,
                analysis=analysis,
                opportunity_review=review,
                opportunity=opportunity,
                pipeline=pipeline,
                task=task,
                guardian_decision=gate_result.guardian_decision,
                human_gate_result=gate_result,
                activities=(),
                reason=final_reason,
            )
            if gate_result.status is HumanGateStatus.PENDING:
                if gate_result.gate_request_id is None:
                    raise RuntimeError(
                        "Human Gate returned PENDING without a request ID."
                    )
                with self._lock:
                    self._pending_workflows[gate_result.gate_request_id] = (
                        _PendingWorkflow(
                            result=deepcopy(result),
                            gate_request_id=gate_result.gate_request_id,
                        )
                    )
            return self._complete_result(
                result,
                event_action=(
                    "CORE_INTEGRATION_PENDING"
                    if status is CoreIntegrationStatus.PENDING
                    else "CORE_INTEGRATION_FINAL"
                ),
            )
        except Exception as exc:
            self._record_event(
                integration_id,
                "CORE_INTEGRATION_FAILED",
                safe_request,
                f"{type(exc).__name__}: {exc}",
            )
            failed = self._failure_result(
                integration_id,
                safe_request,
                f"Integration failed: {type(exc).__name__}: {exc}",
            )
            return self._with_activities(failed)

    def decide_human(
        self,
        gate_request_id: str,
        decision: HumanDecision,
        *,
        reason: str = "",
    ) -> CoreIntegrationResult:
        """Resume one pending workflow after a single Human Gate decision."""
        if not isinstance(gate_request_id, str) or not gate_request_id.strip():
            raise ValueError("gate_request_id must be a non-empty string.")
        with self._lock:
            pending = self._pending_workflows.get(gate_request_id)
        if pending is None:
            raise KeyError(f"Workflow {gate_request_id!r} is not pending.")
        try:
            gate_result = self._human_gate.decide(
                gate_request_id,
                decision,
                reason=reason,
            )
        except Exception:
            raise
        with self._lock:
            del self._pending_workflows[gate_request_id]
        result = replace(
            pending.result,
            status=_map_gate_status(gate_result.status),
            human_gate_result=gate_result,
            activities=(),
            reason=gate_result.reason,
        )
        return self._complete_result(
            result,
            event_action="CORE_INTEGRATION_FINAL",
            party_id=gate_result.activity.party_id,
        )

    def _get_or_create_opportunity(
        self,
        integration_id: str,
        request: CoreIntegrationRequest,
        known: Mapping[str, Any],
    ) -> dict[str, Any]:
        try:
            opportunity = self._opportunity_manager.get_opportunity(
                request.opportunity_id
            )
        except KeyError:
            product = known.get("product")
            destination = known.get("destination")
            title = (
                f"{product} for {destination}"
                if isinstance(product, str) and isinstance(destination, str)
                else request.request_text.strip()
            )
            opportunity = self._opportunity_manager.create_opportunity(
                request.opportunity_id,
                "BUYER_REQUEST",
                title,
            )

        status = opportunity["status"]
        if status == "NEW":
            opportunity = self._opportunity_manager.transition(
                request.opportunity_id,
                "UNDERSTANDING",
                "Core Integration began request qualification.",
            )
            status = opportunity["status"]
        if status == "UNDERSTANDING":
            opportunity = self._opportunity_manager.transition(
                request.opportunity_id,
                "QUALIFIED",
                "Core Engine and Opportunity Review confirmed qualification.",
            )
            status = opportunity["status"]
        if status == "QUALIFIED":
            opportunity = self._opportunity_manager.transition(
                request.opportunity_id,
                "OPPORTUNITY REVIEW",
                "Opportunity Review permits local pipeline processing.",
            )
        elif status != "OPPORTUNITY REVIEW":
            raise ValueError(
                f"Existing opportunity status {status!r} cannot enter "
                "the qualified Integration flow."
            )
        self._record_event(
            integration_id,
            "CORE_OPPORTUNITY_READY",
            request,
            f"Opportunity {request.opportunity_id} is ready for local pipeline.",
        )
        return deepcopy(self._opportunity_manager.get_opportunity(request.opportunity_id))

    def _record_event(
        self,
        integration_id: str,
        action: str,
        request: CoreIntegrationRequest,
        reason: str,
        *,
        party_id: str | None = None,
    ) -> ActivityRecord:
        agent_id = request.agent_id if get_agent(request.agent_id) else "AG-06"
        activity = create_activity_record(
            agent_id=agent_id,
            action=action,
            authorization="INTEGRATION:METADATA_ONLY",
            result=action,
            opportunity_id=(
                request.opportunity_id
                if isinstance(request.opportunity_id, str)
                and request.opportunity_id.strip()
                else None
            ),
            party_id=party_id,
            reason=f"Core integration: {integration_id}. {reason}",
        )
        return self._data_store.create_activity(activity)

    def _build_result(
        self,
        *,
        integration_id: str,
        status: CoreIntegrationStatus,
        request: CoreIntegrationRequest,
        analysis: dict[str, Any] | None,
        opportunity_review: dict[str, Any] | None,
        opportunity: dict[str, Any] | None,
        pipeline: dict[str, Any] | None,
        task: AgentTask | None,
        guardian_decision: GuardianDecision | None,
        human_gate_result: HumanGateIntegrationResult | None,
        activities: tuple[ActivityRecord, ...],
        reason: str,
    ) -> CoreIntegrationResult:
        return CoreIntegrationResult(
            integration_id=integration_id,
            status=status,
            request=deepcopy(request),
            analysis=deepcopy(analysis),
            opportunity_review=deepcopy(opportunity_review),
            opportunity=deepcopy(opportunity),
            pipeline=deepcopy(pipeline),
            task=deepcopy(task),
            guardian_decision=deepcopy(guardian_decision),
            human_gate_result=deepcopy(human_gate_result),
            activities=tuple(deepcopy(activities)),
            reason=reason,
        )

    def _with_activities(self, result: CoreIntegrationResult) -> CoreIntegrationResult:
        activities = tuple(
            activity
            for activity in self._data_store.list_activities(
                opportunity_id=result.request.opportunity_id,
            )
            if result.integration_id in activity.reason
        )
        return replace(result, activities=tuple(deepcopy(activities)))

    def _complete_result(
        self,
        result: CoreIntegrationResult,
        *,
        event_action: str,
        party_id: str | None = None,
    ) -> CoreIntegrationResult:
        self._record_event(
            result.integration_id,
            event_action,
            result.request,
            f"Workflow status: {result.status.value}. {result.reason}",
            party_id=party_id,
        )
        return self._with_activities(result)

    def _failure_result(
        self,
        integration_id: str,
        request: CoreIntegrationRequest,
        reason: str,
        *,
        status: CoreIntegrationStatus = CoreIntegrationStatus.FAILED,
    ) -> CoreIntegrationResult:
        return self._build_result(
            integration_id=integration_id,
            status=status,
            request=request,
            analysis=None,
            opportunity_review=None,
            opportunity=None,
            pipeline=None,
            task=None,
            guardian_decision=None,
            human_gate_result=None,
            activities=(),
            reason=reason,
        )


def _validate_request(request: CoreIntegrationRequest) -> None:
    if not isinstance(request.request_text, str) or not request.request_text.strip():
        raise ValueError("request_text must be a non-empty string.")
    if not isinstance(request.opportunity_id, str) or not request.opportunity_id.strip():
        raise ValueError("opportunity_id must be a non-empty string.")
    if not isinstance(request.agent_id, str) or not request.agent_id.strip():
        raise ValueError("agent_id must be a non-empty string.")
    if not isinstance(_action_name(request.runtime_action), str):
        raise ValueError("runtime_action must be a valid string or enum.")
    if request.prior_claims is not None and not isinstance(
        request.prior_claims,
        Mapping,
    ):
        raise ValueError("prior_claims must be a mapping or None.")
    if request.assessments is not None and not isinstance(request.assessments, list):
        raise ValueError("assessments must be a list or None.")
    if request.runtime_input is not None and not isinstance(
        request.runtime_input,
        Mapping,
    ):
        raise ValueError("runtime_input must be a mapping or None.")


def _copy_request(request: CoreIntegrationRequest) -> CoreIntegrationRequest:
    return CoreIntegrationRequest(
        request_text=request.request_text,
        opportunity_id=request.opportunity_id,
        prior_claims=deepcopy(request.prior_claims),
        assessments=deepcopy(request.assessments),
        agent_id=request.agent_id,
        runtime_action=request.runtime_action,
        runtime_input=deepcopy(request.runtime_input),
        reason=request.reason,
    )


def _empty_request() -> CoreIntegrationRequest:
    return CoreIntegrationRequest(request_text="", opportunity_id="")


def _action_name(action: str | RuntimeAction) -> str:
    return action.value if isinstance(action, Enum) else action


def _map_gate_status(status: HumanGateStatus) -> CoreIntegrationStatus:
    if status is HumanGateStatus.PENDING:
        return CoreIntegrationStatus.PENDING
    if status is HumanGateStatus.FINAL_ALLOWED:
        return CoreIntegrationStatus.COMPLETED
    return CoreIntegrationStatus.BLOCKED


def _build_runtime_input(
    request: CoreIntegrationRequest,
    *,
    party_id: str | None,
) -> dict[str, Any]:
    if request.runtime_input is not None:
        return deepcopy(dict(request.runtime_input))
    context = {"opportunity_id": request.opportunity_id}
    if party_id is not None:
        context["party_id"] = party_id
    action = _action_name(request.runtime_action)
    if action in {
        RuntimeAction.GET_PARTY.value,
        RuntimeAction.GET_PARTY_HISTORY.value,
        RuntimeAction.GET_PARTY_EVALUATIONS.value,
    }:
        return context
    if action in {
        RuntimeAction.GET_EVALUATION.value,
        RuntimeAction.GET_EVALUATION_HISTORY.value,
    }:
        return context
    return context
