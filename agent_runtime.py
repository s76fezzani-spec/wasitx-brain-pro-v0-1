"""Controlled, local Agent execution through the WASITx Data Access layer."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from threading import Lock
from types import MappingProxyType
from typing import Any

from agent_foundation import (
    ActivityRecord,
    AgentRegistry,
    Permission,
    create_activity_record,
)
from data_access import DataAccessService


class RuntimeAction(str, Enum):
    SEARCH_INTERNAL = "SEARCH_INTERNAL"
    GET_VERIFICATION_CONTEXT = "GET_VERIFICATION_CONTEXT"
    GET_PARTY = "GET_PARTY"
    FIND_PARTIES = "FIND_PARTIES"
    GET_PARTY_HISTORY = "GET_PARTY_HISTORY"
    GET_OPPORTUNITY = "GET_OPPORTUNITY"
    FIND_OPPORTUNITIES = "FIND_OPPORTUNITIES"
    GET_OPPORTUNITY_HISTORY = "GET_OPPORTUNITY_HISTORY"
    GET_EVALUATION = "GET_EVALUATION"
    FIND_EVALUATIONS = "FIND_EVALUATIONS"
    GET_EVALUATION_HISTORY = "GET_EVALUATION_HISTORY"
    GET_PARTY_EVALUATIONS = "GET_PARTY_EVALUATIONS"
    GET_OPPORTUNITY_EVALUATIONS = "GET_OPPORTUNITY_EVALUATIONS"
    FIND_COMMUNICATIONS = "FIND_COMMUNICATIONS"


class AgentRunStatus(str, Enum):
    COMPLETED = "COMPLETED"
    BLOCKED = "BLOCKED"
    INVALID_AGENT = "INVALID_AGENT"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"


@dataclass(frozen=True, slots=True)
class AgentRunResult:
    """Outcome of one runtime request, including its activity attribution."""

    status: AgentRunStatus
    agent_id: str
    action: str
    result: Any
    reason: str
    activity: ActivityRecord | None


_READ_ACTIONS = MappingProxyType(
    {
        RuntimeAction.SEARCH_INTERNAL: "search_internal",
        RuntimeAction.GET_VERIFICATION_CONTEXT: "get_verification_context",
        RuntimeAction.GET_PARTY: "get_party",
        RuntimeAction.FIND_PARTIES: "find_parties",
        RuntimeAction.GET_PARTY_HISTORY: "get_party_history",
        RuntimeAction.GET_OPPORTUNITY: "get_opportunity",
        RuntimeAction.FIND_OPPORTUNITIES: "find_opportunities",
        RuntimeAction.GET_OPPORTUNITY_HISTORY: "get_opportunity_history",
        RuntimeAction.GET_EVALUATION: "get_evaluation",
        RuntimeAction.FIND_EVALUATIONS: "find_evaluations",
        RuntimeAction.GET_EVALUATION_HISTORY: "get_evaluation_history",
        RuntimeAction.GET_PARTY_EVALUATIONS: "get_party_evaluations",
        RuntimeAction.GET_OPPORTUNITY_EVALUATIONS: "get_opportunity_evaluations",
        RuntimeAction.FIND_COMMUNICATIONS: "find_communications",
    }
)

_ACTION_PERMISSIONS: Mapping[str, Permission] = MappingProxyType(
    {permission.value: permission for permission in Permission}
)


class AgentRuntime:
    """Run explicit local analysis or read actions with activity attribution."""

    def __init__(
        self,
        data_access: DataAccessService,
        registry: AgentRegistry | None = None,
        *,
        persist_activities: bool = True,
        intelligence_agent: Any | None = None,
    ) -> None:
        if not isinstance(data_access, DataAccessService):
            raise ValueError("data_access must be a DataAccessService instance.")
        if registry is not None and not isinstance(registry, AgentRegistry):
            raise ValueError("registry must be an AgentRegistry instance or None.")
        if not isinstance(persist_activities, bool):
            raise ValueError("persist_activities must be a boolean.")
        self._data_access = data_access
        self._registry = registry or AgentRegistry()
        self._persist_activities = persist_activities
        if intelligence_agent is None:
            # Import lazily because GuardianRuntime itself depends on this module.
            from guardian_runtime import GuardianRuntime
            from intelligence_agent import IntelligenceAgent

            intelligence_agent = IntelligenceAgent(
                GuardianRuntime(data_access.data_store, self._registry)
            )
        if not callable(getattr(intelligence_agent, "analyze", None)):
            raise ValueError("intelligence_agent must expose analyze().")
        self._intelligence_agent = intelligence_agent
        self._activity_records: list[ActivityRecord] = []
        self._activity_lock = Lock()

    @property
    def activity_records(self) -> tuple[ActivityRecord, ...]:
        """Return an immutable snapshot of this process-local activity log."""
        with self._activity_lock:
            return tuple(self._activity_records)

    def run(
        self,
        agent_id: str,
        action: str | RuntimeAction | Permission,
        input_data: Mapping[str, Any] | None = None,
        *,
        reason: str = "",
    ) -> AgentRunResult:
        """Execute AG-01 analysis or one allowlisted DataAccessService read."""
        action_name = action.value if isinstance(action, Enum) else action
        if not isinstance(action_name, str):
            raise ValueError("action must be a string or a supported enum.")
        if input_data is None:
            input_data = {}
        if not isinstance(input_data, Mapping):
            raise ValueError("input_data must be a mapping or None.")
        if not isinstance(reason, str):
            raise ValueError("reason must be a string.")

        agent = self._registry.get_agent(agent_id)
        if agent is None:
            return AgentRunResult(
                status=AgentRunStatus.INVALID_AGENT,
                agent_id=agent_id,
                action=action_name,
                result=None,
                reason="Unknown Agent ID.",
                activity=None,
            )

        try:
            runtime_action = RuntimeAction(action_name)
        except ValueError:
            runtime_action = None

        required_permission = (
            self._required_permission(runtime_action, input_data)
            if runtime_action is not None
            else _ACTION_PERMISSIONS.get(action_name)
        )
        if required_permission is None:
            return self._record_outcome(
                agent_id=agent_id,
                action=action_name,
                input_data=input_data,
                reason=reason,
                authorization="DENIED:UNKNOWN_ACTION",
                status=AgentRunStatus.BLOCKED,
                message="Unknown runtime action; access denied.",
            )

        if not self._registry.can(agent_id, required_permission):
            return self._record_outcome(
                agent_id=agent_id,
                action=action_name,
                input_data=input_data,
                reason=reason,
                authorization=f"DENIED:{required_permission.value}",
                status=AgentRunStatus.BLOCKED,
                message=(
                    f"Agent {agent_id} does not have "
                    f"{required_permission.value} permission."
                ),
            )

        if action_name == Permission.ANALYZE.value and agent_id == "AG-01":
            arguments = self._analysis_arguments(input_data)
            outcome = "FAILED"
            blocked = False
            value = None
            try:
                value = self._intelligence_agent.analyze(**arguments)
                outcome = "COMPLETED"
            except PermissionError:
                outcome = "BLOCKED"
                blocked = True
            finally:
                activity = self._make_activity(
                    agent_id=agent_id,
                    action=action_name,
                    input_data=input_data,
                    reason=reason,
                    authorization=(
                        f"DENIED:{required_permission.value}"
                        if blocked
                        else f"ALLOWED:{required_permission.value}"
                    ),
                    result=outcome,
                )
                self._append_activity(activity)
            return AgentRunResult(
                status=(
                    AgentRunStatus.BLOCKED if blocked else AgentRunStatus.COMPLETED
                ),
                agent_id=agent_id,
                action=action_name,
                result=value,
                reason=(
                    "Guardian blocked AG-01 analysis."
                    if blocked
                    else "AG-01 analysis completed."
                ),
                activity=activity,
            )

        if runtime_action is None:
            return self._record_outcome(
                agent_id=agent_id,
                action=action_name,
                input_data=input_data,
                reason=reason,
                authorization=f"ALLOWED:{required_permission.value}",
                status=AgentRunStatus.NOT_IMPLEMENTED,
                message="The permission is granted, but this action is not implemented.",
            )

        handler_name = _READ_ACTIONS[runtime_action]
        handler = getattr(self._data_access, handler_name)
        arguments = self._arguments(runtime_action, input_data)

        outcome = "FAILED"
        try:
            value = handler(**arguments)
            outcome = "COMPLETED"
        finally:
            activity = self._make_activity(
                agent_id=agent_id,
                action=action_name,
                input_data=input_data,
                reason=reason,
                authorization=f"ALLOWED:{required_permission.value}",
                result=outcome,
            )
            self._append_activity(activity)
        return AgentRunResult(
            status=AgentRunStatus.COMPLETED,
            agent_id=agent_id,
            action=action_name,
            result=value,
            reason="Action completed.",
            activity=activity,
        )

    @staticmethod
    def _required_permission(
        action: RuntimeAction,
        input_data: Mapping[str, Any],
    ) -> Permission:
        if action is RuntimeAction.SEARCH_INTERNAL:
            return Permission.SEARCH_INTERNAL
        if action is RuntimeAction.GET_VERIFICATION_CONTEXT:
            return Permission.READ_DATA
        if action is RuntimeAction.FIND_COMMUNICATIONS:
            return Permission.READ_HISTORY
        if action in {
            RuntimeAction.GET_PARTY_HISTORY,
            RuntimeAction.GET_OPPORTUNITY_HISTORY,
            RuntimeAction.GET_EVALUATION_HISTORY,
        }:
            return Permission.READ_HISTORY
        if action in {
            RuntimeAction.FIND_PARTIES,
            RuntimeAction.FIND_OPPORTUNITIES,
            RuntimeAction.FIND_EVALUATIONS,
            RuntimeAction.GET_PARTY_EVALUATIONS,
            RuntimeAction.GET_OPPORTUNITY_EVALUATIONS,
            RuntimeAction.FIND_COMMUNICATIONS,
        }:
            include_history = input_data.get("include_history", False)
            if not isinstance(include_history, bool):
                raise ValueError("include_history must be a boolean.")
            if include_history:
                return Permission.READ_HISTORY
        return Permission.READ_DATA

    @staticmethod
    def _analysis_arguments(input_data: Mapping[str, Any]) -> dict[str, Any]:
        allowed = {"request_text", "opportunity_id", "prior_claims"}
        if set(input_data) - allowed:
            raise ValueError("ANALYZE received unsupported input fields.")
        request_text = input_data.get("request_text")
        opportunity_id = input_data.get("opportunity_id")
        if not isinstance(request_text, str) or not request_text.strip():
            raise ValueError("request_text must be a non-empty string.")
        if not isinstance(opportunity_id, str) or not opportunity_id.strip():
            raise ValueError("opportunity_id must be a non-empty string.")
        prior_claims = input_data.get("prior_claims")
        if prior_claims is not None and not isinstance(prior_claims, Mapping):
            raise ValueError("prior_claims must be a mapping or None.")
        return {
            "request_text": request_text,
            "opportunity_id": opportunity_id,
            "prior_claims": prior_claims,
        }

    @staticmethod
    def _arguments(
        action: RuntimeAction,
        input_data: Mapping[str, Any],
    ) -> dict[str, Any]:
        if action in {
            RuntimeAction.GET_PARTY,
            RuntimeAction.GET_PARTY_HISTORY,
            RuntimeAction.GET_PARTY_EVALUATIONS,
        }:
            return {"party_id": _required_identifier(input_data, "party_id")}
        if action in {
            RuntimeAction.GET_OPPORTUNITY,
            RuntimeAction.GET_OPPORTUNITY_HISTORY,
            RuntimeAction.GET_OPPORTUNITY_EVALUATIONS,
        }:
            return {
                "opportunity_id": _required_identifier(
                    input_data,
                    "opportunity_id",
                )
            }
        if action in {
            RuntimeAction.GET_EVALUATION,
            RuntimeAction.GET_EVALUATION_HISTORY,
        }:
            return {
                "evaluation_id": _required_identifier(
                    input_data,
                    "evaluation_id",
                )
            }
        if action is RuntimeAction.GET_VERIFICATION_CONTEXT:
            arguments = {"party_id": _required_identifier(input_data, "party_id")}
            opportunity_id = input_data.get("opportunity_id")
            if opportunity_id is not None:
                arguments["opportunity_id"] = _required_identifier(
                    input_data,
                    "opportunity_id",
                )
            return arguments

        allowed_fields = {
            RuntimeAction.SEARCH_INTERNAL: {
                "query",
                "entity_type",
                "filters",
            },
            RuntimeAction.FIND_PARTIES: {"status", "party_id", "include_history"},
            RuntimeAction.FIND_OPPORTUNITIES: {
                "status",
                "opportunity_id",
                "include_history",
            },
            RuntimeAction.FIND_EVALUATIONS: {
                "status",
                "party_id",
                "opportunity_id",
                "include_history",
            },
            RuntimeAction.FIND_COMMUNICATIONS: {
                "party_id",
                "opportunity_id",
                "include_history",
            },
        }
        if action in {
            RuntimeAction.GET_PARTY_EVALUATIONS,
            RuntimeAction.GET_OPPORTUNITY_EVALUATIONS,
        }:
            key = (
                "party_id"
                if action is RuntimeAction.GET_PARTY_EVALUATIONS
                else "opportunity_id"
            )
            arguments: dict[str, Any] = {
                key: _required_identifier(input_data, key)
            }
            if "include_history" in input_data:
                include_history = input_data["include_history"]
                if not isinstance(include_history, bool):
                    raise ValueError("include_history must be a boolean.")
                arguments["include_history"] = include_history
            return arguments
        if action not in allowed_fields:
            raise ValueError(f"Unsupported runtime action: {action.value}.")
        arguments = {
            field: input_data[field]
            for field in allowed_fields[action]
            if field in input_data
        }
        if action is RuntimeAction.SEARCH_INTERNAL:
            query = arguments.get("query")
            if not isinstance(query, str) or not query.strip():
                raise ValueError("query must be a non-empty string.")
            entity_type = arguments.get("entity_type", "all")
            if not isinstance(entity_type, str) or entity_type not in {
                "all",
                "party",
                "opportunity",
            }:
                raise ValueError(
                    "entity_type must be all, party, or opportunity."
                )
            filters = arguments.get("filters", {})
            if not isinstance(filters, Mapping):
                raise ValueError("filters must be a mapping.")
        if action is RuntimeAction.SEARCH_INTERNAL:
            return arguments
        if action is RuntimeAction.FIND_COMMUNICATIONS and not (
            arguments.get("party_id") or arguments.get("opportunity_id")
        ):
            raise ValueError(
                "FIND_COMMUNICATIONS requires party_id or opportunity_id."
            )
        if "include_history" in arguments and not isinstance(
            arguments["include_history"],
            bool,
        ):
            raise ValueError("include_history must be a boolean.")
        return arguments

    def _record_outcome(
        self,
        *,
        agent_id: str,
        action: str,
        input_data: Mapping[str, Any],
        reason: str,
        authorization: str,
        status: AgentRunStatus,
        message: str,
    ) -> AgentRunResult:
        activity = self._make_activity(
            agent_id=agent_id,
            action=action,
            input_data=input_data,
            reason=reason,
            authorization=authorization,
            result=status.value,
        )
        self._append_activity(activity)
        return AgentRunResult(
            status=status,
            agent_id=agent_id,
            action=action,
            result=None,
            reason=message,
            activity=activity,
        )

    @staticmethod
    def _make_activity(
        *,
        agent_id: str,
        action: str,
        input_data: Mapping[str, Any],
        reason: str,
        authorization: str,
        result: str,
    ) -> ActivityRecord:
        opportunity_id = _optional_identifier(input_data, "opportunity_id")
        party_id = _optional_identifier(input_data, "party_id")
        return create_activity_record(
            agent_id=agent_id,
            action=action,
            authorization=authorization,
            result=result,
            opportunity_id=opportunity_id,
            party_id=party_id,
            reason=reason,
        )

    def _append_activity(self, activity: ActivityRecord) -> None:
        with self._activity_lock:
            self._activity_records.append(activity)
            if self._persist_activities:
                self._data_access.data_store.create_activity(activity)


def _required_identifier(input_data: Mapping[str, Any], field: str) -> str:
    value = input_data.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string.")
    return value.strip()


def _optional_identifier(
    input_data: Mapping[str, Any],
    field: str,
) -> str | None:
    value = input_data.get(field)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string or None.")
    return value
