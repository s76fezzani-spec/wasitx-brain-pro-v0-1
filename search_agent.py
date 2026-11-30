from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from data_access import DataAccessService
from data_store import DataStore
from agent_runtime import AgentRuntime, RuntimeAction
from guardian_runtime import GuardianDecision, GuardianRuntime
from human_gate_integration import (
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


@dataclass(frozen=True, slots=True)
class SearchAgentResult:
    """Defensive response envelope for one internal search request."""

    status: str
    results: tuple[dict[str, Any], ...]
    governance: HumanGateIntegrationResult | None
    reason: str
    query: str
    entity_type: str
    opportunity_id: str | None
    party_id: str | None
    guardian_decision: GuardianDecision | None
    orchestration_result: OrchestrationResult | None


class SearchAgent:
    """AG-02 internal-only search routed through existing governance layers."""

    agent_id = "AG-02"
    name = "WASITx Search"

    def __init__(self, data_store: DataStore) -> None:
        if not isinstance(data_store, DataStore):
            raise ValueError("data_store must be a DataStore instance.")
        self._data_access = DataAccessService(data_store)
        self._runtime = AgentRuntime(self._data_access)
        self._guardian = GuardianRuntime(data_store)
        self._orchestrator = Orchestrator(self._runtime)
        self._flow = HumanGateIntegration(
            self._guardian,
            self._orchestrator,
            data_store,
        )

    def search(
        self,
        query: str,
        *,
        entity_type: str = "all",
        filters: Mapping[str, Any] | None = None,
        agent_id: str = "AG-02",
        opportunity_id: str | None = None,
        party_id: str | None = None,
        reason: str = "Internal WASITx search.",
    ) -> SearchAgentResult:
        """Search local Party and Opportunity records; this method has no network path."""
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string.")
        if not isinstance(entity_type, str) or entity_type not in {
            "all",
            "party",
            "opportunity",
        }:
            raise ValueError("entity_type must be all, party, or opportunity.")
        if filters is not None and not isinstance(filters, Mapping):
            raise ValueError("filters must be a mapping or None.")
        supported_filters = {
            "party_id", "opportunity_id", "legal_name", "country",
            "party_type", "website", "product", "category", "market",
            "export_capability", "status", "destination", "source_market",
            "quantity", "title", "type",
        }
        unsupported = set(filters or {}) - supported_filters
        if unsupported:
            raise ValueError(
                "Unsupported search filters: "
                + ", ".join(sorted(str(key) for key in unsupported))
                + "."
            )
        if not isinstance(reason, str):
            raise ValueError("reason must be a string.")
        if not isinstance(agent_id, str) or not agent_id.strip():
            raise ValueError("agent_id must be a non-empty string.")
        _validate_context_id(opportunity_id, "opportunity_id")
        _validate_context_id(party_id, "party_id")
        normalized_query = query.strip()
        normalized_opportunity_id = (
            opportunity_id.strip() if opportunity_id is not None else None
        )
        normalized_party_id = party_id.strip() if party_id is not None else None
        search_input: dict[str, Any] = {
            "query": normalized_query,
            "entity_type": entity_type,
            "filters": deepcopy(dict(filters or {})),
        }
        if normalized_opportunity_id is not None:
            search_input["opportunity_id"] = normalized_opportunity_id
        if normalized_party_id is not None:
            search_input["party_id"] = normalized_party_id
        request = OrchestrationRequest(
            agent_id=agent_id.strip(),
            operation=RuntimeAction.SEARCH_INTERNAL,
            input_data=search_input,
            reason=reason,
        )
        try:
            governance = self._flow.submit(request, reason=reason)
        except Exception as exc:
            return self._make_result(
                status="ERROR",
                results=(),
                governance=None,
                reason=f"Internal search failed: {type(exc).__name__}: {exc}",
                query=normalized_query,
                entity_type=entity_type,
                opportunity_id=normalized_opportunity_id,
                party_id=normalized_party_id,
                guardian_decision=None,
                orchestration_result=None,
            )
        orchestration = governance.orchestration_result
        if governance.status is HumanGateStatus.PENDING:
            status = "PENDING"
            results: tuple[dict[str, Any], ...] = ()
            outcome_reason = governance.reason
        elif orchestration is not None and (
            orchestration.status is OrchestrationStatus.NOT_IMPLEMENTED
        ):
            status = "NOT_IMPLEMENTED"
            results = ()
            outcome_reason = orchestration.reason
        elif orchestration is not None and orchestration.status in {
            OrchestrationStatus.FAILED,
            OrchestrationStatus.INVALID_REQUEST,
        }:
            status = "ERROR"
            results = ()
            outcome_reason = orchestration.reason
        elif governance.status is HumanGateStatus.FINAL_BLOCKED:
            status = "BLOCKED"
            results = ()
            outcome_reason = governance.reason
        elif orchestration is None:
            status = "ERROR"
            results = ()
            outcome_reason = "Governance completed without an Orchestrator result."
        elif orchestration.status is OrchestrationStatus.COMPLETED:
            if not isinstance(orchestration.result, list):
                status = "ERROR"
                results = ()
                outcome_reason = "Runtime returned an invalid search result shape."
            elif orchestration.result:
                status = "COMPLETED"
                results = tuple(deepcopy(orchestration.result))
                outcome_reason = "Internal search completed."
            else:
                status = "NO_RESULTS"
                results = ()
                outcome_reason = "No local records matched the query and filters."
        elif orchestration.status in {
            OrchestrationStatus.BLOCKED,
            OrchestrationStatus.UNAUTHORIZED,
        }:
            status = "BLOCKED"
            results = ()
            outcome_reason = orchestration.reason
        else:
            status = "ERROR"
            results = ()
            outcome_reason = orchestration.reason
        return self._make_result(
            status=status,
            results=results,
            governance=governance,
            reason=outcome_reason,
            query=normalized_query,
            entity_type=entity_type,
            opportunity_id=normalized_opportunity_id,
            party_id=normalized_party_id,
            guardian_decision=governance.guardian_decision,
            orchestration_result=orchestration,
        )

    @staticmethod
    def _make_result(
        *,
        status: str,
        results: tuple[dict[str, Any], ...],
        governance: HumanGateIntegrationResult | None,
        reason: str,
        query: str,
        entity_type: str,
        opportunity_id: str | None,
        party_id: str | None,
        guardian_decision: GuardianDecision | None,
        orchestration_result: OrchestrationResult | None,
    ) -> SearchAgentResult:
        return SearchAgentResult(
            status=status,
            results=tuple(deepcopy(results)),
            governance=deepcopy(governance),
            reason=reason,
            query=query,
            entity_type=entity_type,
            opportunity_id=opportunity_id,
            party_id=party_id,
            guardian_decision=deepcopy(guardian_decision),
            orchestration_result=deepcopy(orchestration_result),
        )


def _validate_context_id(value: str | None, name: str) -> None:
    if value is not None and (not isinstance(value, str) or not value.strip()):
        raise ValueError(f"{name} must be a non-empty string or None.")
