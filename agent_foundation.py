"""Identity and explicit authorization definitions for WASITx Agents."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum, IntEnum
from types import MappingProxyType
from uuid import uuid4


class Permission(str, Enum):
    READ_DATA = "READ_DATA"
    READ_HISTORY = "READ_HISTORY"
    ANALYZE = "ANALYZE"
    SEARCH_INTERNAL = "SEARCH_INTERNAL"
    SEARCH_EXTERNAL = "SEARCH_EXTERNAL"
    PREPARE_MESSAGE = "PREPARE_MESSAGE"
    SEND_MESSAGE = "SEND_MESSAGE"
    DISCLOSE_IDENTITY = "DISCLOSE_IDENTITY"
    DISCLOSE_CONFIDENTIAL = "DISCLOSE_CONFIDENTIAL"
    MODIFY_PARTY = "MODIFY_PARTY"
    MODIFY_OPPORTUNITY = "MODIFY_OPPORTUNITY"
    MODIFY_EVALUATION = "MODIFY_EVALUATION"
    NEGOTIATE = "NEGOTIATE"
    CHANGE_COMMISSION = "CHANGE_COMMISSION"
    APPROVE_AGREEMENT = "APPROVE_AGREEMENT"
    FINAL_DECISION = "FINAL_DECISION"
    BLOCK_ACTION = "BLOCK_ACTION"
    ESCALATE_TO_HUMAN = "ESCALATE_TO_HUMAN"


class AutonomyLevel(IntEnum):
    READ = 0
    PREPARE_ANALYZE = 1
    CONTROLLED_ACTION = 2
    HUMAN_APPROVAL_REQUIRED = 3


AUTONOMY_LEVEL_DESCRIPTIONS = MappingProxyType(
    {
        AutonomyLevel.READ: "Read",
        AutonomyLevel.PREPARE_ANALYZE: "Prepare / Analyze",
        AutonomyLevel.CONTROLLED_ACTION: "Controlled Action",
        AutonomyLevel.HUMAN_APPROVAL_REQUIRED: "Human Approval Required",
    }
)

HUMAN_APPROVAL_REQUIREMENTS = frozenset(
    {
        Permission.DISCLOSE_IDENTITY,
        Permission.DISCLOSE_CONFIDENTIAL,
        Permission.SEND_MESSAGE,
        Permission.NEGOTIATE,
        Permission.CHANGE_COMMISSION,
        Permission.APPROVE_AGREEMENT,
        Permission.FINAL_DECISION,
    }
)


@dataclass(frozen=True, slots=True)
class AgentDefinition:
    """Immutable identity and authorization metadata for one Agent."""

    agent_id: str
    name: str
    role: str
    mission: str
    status: str
    version: str
    autonomy_level: AutonomyLevel
    email_identity: str
    permissions: frozenset[Permission]
    restricted_actions: frozenset[Permission]
    human_approval_requirements: frozenset[Permission]


def _define_agent(
    *,
    agent_id: str,
    name: str,
    role: str,
    mission: str,
    email_identity: str,
    permissions: frozenset[Permission],
) -> AgentDefinition:
    return AgentDefinition(
        agent_id=agent_id,
        name=name,
        role=role,
        mission=mission,
        status="ACTIVE",
        version="0.1",
        autonomy_level=AutonomyLevel.PREPARE_ANALYZE,
        email_identity=email_identity,
        permissions=permissions,
        restricted_actions=frozenset(Permission) - permissions,
        human_approval_requirements=HUMAN_APPROVAL_REQUIREMENTS,
    )


AGENT_DEFINITIONS = (
    _define_agent(
        agent_id="AG-01",
        name="WASITx Intelligence",
        role="Intelligence & Qualification",
        mission=(
            "Understand requests, extract requirements, identify missing "
            "information, qualify opportunities and prepare structured "
            "opportunity information."
        ),
        email_identity="intelligence@wasitx.com",
        permissions=frozenset(
            {
                Permission.READ_DATA,
                Permission.READ_HISTORY,
                Permission.ANALYZE,
                Permission.ESCALATE_TO_HUMAN,
            }
        ),
    ),
    _define_agent(
        agent_id="AG-02",
        name="WASITx Search",
        role="Search & Opportunity Discovery",
        mission=(
            "Search internal WASITx data and, in future authorized stages, "
            "external sources to identify suppliers, buyers and opportunities. "
            "This foundation performs no external search."
        ),
        email_identity="search@wasitx.com",
        permissions=frozenset(
            {
                Permission.READ_DATA,
                Permission.READ_HISTORY,
                Permission.ANALYZE,
                Permission.SEARCH_INTERNAL,
                Permission.ESCALATE_TO_HUMAN,
            }
        ),
    ),
    _define_agent(
        agent_id="AG-03",
        name="WASITx Verification",
        role="Verification & Due Diligence",
        mission=(
            "Verify parties, products, claims, documents and conflicting "
            "information."
        ),
        email_identity="verification@wasitx.com",
        permissions=frozenset(
            {
                Permission.READ_DATA,
                Permission.READ_HISTORY,
                Permission.ANALYZE,
                Permission.ESCALATE_TO_HUMAN,
            }
        ),
    ),
    _define_agent(
        agent_id="AG-04",
        name="WASITx Commercial",
        role="Commercial Evaluation",
        mission=(
            "Evaluate commercial value, fit, risk, confidence, price, MOQ, "
            "availability, terms and probability of success."
        ),
        email_identity="commercial@wasitx.com",
        permissions=frozenset(
            {
                Permission.READ_DATA,
                Permission.READ_HISTORY,
                Permission.ANALYZE,
                Permission.ESCALATE_TO_HUMAN,
            }
        ),
    ),
    _define_agent(
        agent_id="AG-05",
        name="WASITx Relations",
        role="Commercial Relations & Communication",
        mission=(
            "Prepare and, in future authorized stages, manage commercial "
            "communications and follow-ups. This foundation sends no real "
            "communications."
        ),
        email_identity="relations@wasitx.com",
        permissions=frozenset(
            {
                Permission.READ_DATA,
                Permission.READ_HISTORY,
                Permission.ANALYZE,
                Permission.PREPARE_MESSAGE,
                Permission.ESCALATE_TO_HUMAN,
            }
        ),
    ),
    _define_agent(
        agent_id="AG-06",
        name="WASITx Guardian",
        role="Governance, Security & Human Control",
        mission=(
            "Protect confidentiality, authorization boundaries, Human Gate "
            "requirements, commercial protection and Agent permissions. "
            "Guardian is a governance component, not a commercial employee."
        ),
        email_identity="guardian@wasitx.com",
        permissions=frozenset(
            {
                Permission.READ_DATA,
                Permission.READ_HISTORY,
                Permission.ANALYZE,
                Permission.BLOCK_ACTION,
                Permission.ESCALATE_TO_HUMAN,
            }
        ),
    ),
)


class AgentRegistry:
    """Read-only registry and default-deny authorization checks."""

    def __init__(self) -> None:
        self._agents = MappingProxyType(
            {agent.agent_id: agent for agent in AGENT_DEFINITIONS}
        )

    def get_agent(self, agent_id: str) -> AgentDefinition | None:
        if not isinstance(agent_id, str):
            return None
        return self._agents.get(agent_id)

    def list_agents(self) -> list[AgentDefinition]:
        return list(self._agents.values())

    def can(self, agent_id: str, permission: str | Permission) -> bool:
        agent = self.get_agent(agent_id)
        if agent is None:
            return False
        try:
            resolved_permission = Permission(permission)
        except (TypeError, ValueError):
            return False
        return resolved_permission in agent.permissions


_DEFAULT_REGISTRY = AgentRegistry()


def get_agent(agent_id: str) -> AgentDefinition | None:
    """Return an immutable Agent definition, or None when it is unknown."""
    return _DEFAULT_REGISTRY.get_agent(agent_id)


def list_agents() -> list[AgentDefinition]:
    """Return all six Agents in stable ID order."""
    return _DEFAULT_REGISTRY.list_agents()


def can(agent_id: str, permission: str | Permission) -> bool:
    """Return whether an Agent has an explicitly assigned permission."""
    return _DEFAULT_REGISTRY.can(agent_id, permission)


@dataclass(frozen=True, slots=True)
class ActivityRecord:
    """Immutable, in-memory shape for future Agent activity attribution."""

    activity_id: str
    agent_id: str
    action: str
    timestamp: str
    opportunity_id: str | None
    party_id: str | None
    reason: str
    authorization: str
    result: str


def create_activity_record(
    agent_id: str,
    action: str,
    *,
    authorization: str,
    result: str,
    opportunity_id: str | None = None,
    party_id: str | None = None,
    reason: str = "",
) -> ActivityRecord:
    """Create an activity record without persisting or executing an action."""
    if get_agent(agent_id) is None:
        raise ValueError(f"Unknown Agent ID: {agent_id!r}.")
    if not isinstance(action, str) or not action.strip():
        raise ValueError("action must be a non-empty string.")
    if not isinstance(authorization, str) or not authorization.strip():
        raise ValueError("authorization must be a non-empty string.")
    if not isinstance(result, str) or not result.strip():
        raise ValueError("result must be a non-empty string.")
    if not isinstance(reason, str):
        raise ValueError("reason must be a string.")
    if opportunity_id is not None and not isinstance(opportunity_id, str):
        raise ValueError("opportunity_id must be a string or None.")
    if party_id is not None and not isinstance(party_id, str):
        raise ValueError("party_id must be a string or None.")

    timestamp = (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )
    return ActivityRecord(
        activity_id=f"ACT-{uuid4().hex.upper()}",
        agent_id=agent_id,
        action=action.strip(),
        timestamp=timestamp,
        opportunity_id=opportunity_id,
        party_id=party_id,
        reason=reason,
        authorization=authorization.strip(),
        result=result.strip(),
    )
