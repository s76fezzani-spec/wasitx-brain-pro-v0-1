"""
WASITx Brain - Human Gate / Disclosure Control v0.1

Controls disclosure of confidential counterparty information.
The Brain cannot disclose protected information automatically.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from threading import Lock
from typing import Any
from uuid import uuid4

from guardian_runtime import GuardianDecision, GuardianDecisionType


class HumanGate:
    """Human approval gate for confidential information disclosure."""

    def __init__(self) -> None:
        self.audit_log: list[dict[str, Any]] = []
        self._pending_requests: dict[str, dict[str, Any]] = {}
        self._lock = Lock()

    def request_approval(
        self,
        *,
        guardian_decision: GuardianDecision,
        agent_id: str,
        action: str,
        opportunity_id: str | None = None,
        party_id: str | None = None,
        reason: str = "",
    ) -> dict[str, Any]:
        """Create a pending human request only for a Guardian ESCALATE."""
        if (
            not isinstance(guardian_decision, GuardianDecision)
            or guardian_decision.decision is not GuardianDecisionType.ESCALATE
        ):
            raise ValueError("Human approval requires a Guardian ESCALATE.")
        if not isinstance(agent_id, str) or not agent_id.strip():
            raise ValueError("agent_id is required.")
        if not isinstance(action, str) or not action.strip():
            raise ValueError("action is required.")
        if (
            guardian_decision.agent_id != agent_id.strip()
            or guardian_decision.action != action.strip()
        ):
            raise ValueError("Human Gate context must match the Guardian decision.")
        if opportunity_id is not None and not isinstance(opportunity_id, str):
            raise ValueError("opportunity_id must be a string or None.")
        if party_id is not None and not isinstance(party_id, str):
            raise ValueError("party_id must be a string or None.")
        if not isinstance(reason, str):
            raise ValueError("reason must be a string.")

        request = {
            "request_id": f"HGATE-{uuid4().hex.upper()}",
            "guardian_decision": guardian_decision.decision.value,
            "guardian_decision_id": guardian_decision.decision_id,
            "agent_id": agent_id.strip(),
            "action": action.strip(),
            "opportunity_id": opportunity_id,
            "party_id": party_id,
            "reason": reason,
            "status": "PENDING",
            "human_decision": None,
            "timestamp": datetime.now().isoformat(timespec="seconds"),
        }
        with self._lock:
            self._pending_requests[request["request_id"]] = request
            self.audit_log.append(deepcopy(request))
        return deepcopy(request)

    def decide_request(
        self,
        request_id: str,
        *,
        approved: bool,
        reason: str = "",
        actor_reference: str | None = None,
    ) -> dict[str, Any]:
        """Record a single human decision for an existing pending request."""
        if not isinstance(request_id, str) or not request_id.strip():
            raise ValueError("request_id is required.")
        if not isinstance(approved, bool):
            raise ValueError("approved must be a boolean.")
        if not isinstance(reason, str):
            raise ValueError("reason must be a string.")
        if actor_reference is not None and not isinstance(actor_reference, str):
            raise ValueError("actor_reference must be a string or None.")
        with self._lock:
            request = self._pending_requests.pop(request_id, None)
            if request is None:
                raise KeyError(f"Human Gate request {request_id!r} is not pending.")
            decision = {
                **request,
                "status": "APPROVED" if approved else "REJECTED",
                "human_decision": "APPROVED" if approved else "REJECTED",
                "decision_reason": reason,
                "actor_reference": actor_reference,
                "actor_identity_verified": False,
                "timestamp": datetime.now().isoformat(timespec="seconds"),
            }
            self.audit_log.append(deepcopy(decision))
        return deepcopy(decision)

    def restore_pending_request(self, request: dict[str, Any]) -> dict[str, Any]:
        """Restore a persisted pending request without executing or approving it."""
        if not isinstance(request, dict):
            raise ValueError("request must be a dictionary.")
        request_id = request.get("request_id")
        if not isinstance(request_id, str) or not request_id.strip():
            raise ValueError("request_id is required.")
        if request.get("status") != "PENDING":
            raise ValueError("Only a PENDING request may be restored.")
        for field in ("agent_id", "action", "guardian_decision_id"):
            value = request.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field} is required.")
        if request.get("guardian_decision") != GuardianDecisionType.ESCALATE.value:
            raise ValueError("Restored Human Gate request must reference Guardian ESCALATE.")
        safe_request = deepcopy(request)
        safe_request.setdefault("human_decision", None)
        with self._lock:
            existing = self._pending_requests.get(request_id)
            if existing is not None:
                if existing != safe_request:
                    raise ValueError("Conflicting Human Gate request already exists.")
                return deepcopy(existing)
            self._pending_requests[request_id] = safe_request
            if not any(item.get("request_id") == request_id for item in self.audit_log):
                self.audit_log.append(deepcopy(safe_request))
        return deepcopy(safe_request)

    def request_disclosure(
        self,
        opportunity_id: str,
        requesting_party: str,
        target_party: str,
        information: str,
        agreement_confirmed: bool,
        necessary_for_connection: bool,
        human_approved: bool = False,
    ) -> dict[str, Any]:
        """
        Evaluate a request to disclose protected information.

        Disclosure requires:
        1. A confirmed agreement.
        2. Necessity for the intended connection.
        3. Explicit human approval.
        """

        if not opportunity_id.strip():
            raise ValueError("opportunity_id is required.")

        if not requesting_party.strip():
            raise ValueError("requesting_party is required.")

        if not target_party.strip():
            raise ValueError("target_party is required.")

        if not information.strip():
            raise ValueError("information is required.")

        reasons: list[str] = []

        if not agreement_confirmed:
            reasons.append("Agreement is not confirmed.")

        if not necessary_for_connection:
            reasons.append("Disclosure is not confirmed as necessary.")

        if not human_approved:
            reasons.append("Human approval is required.")

        approved = len(reasons) == 0

        result = {
            "opportunity_id": opportunity_id,
            "requesting_party": requesting_party,
            "target_party": target_party,
            "information": information,
            "approved": approved,
            "status": "APPROVED" if approved else "BLOCKED",
            "reasons": reasons,
            "timestamp": datetime.now().isoformat(timespec="seconds"),
        }

        self.audit_log.append(
            {
                **result,
                "action": "DISCLOSURE_APPROVED"
                if approved
                else "DISCLOSURE_BLOCKED",
            }
        )

        return result

    def get_audit_log(self) -> list[dict[str, Any]]:
        """Return the disclosure audit history."""

        return list(self.audit_log)
