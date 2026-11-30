"""AG-01 Intelligence coordination over the existing qualification logic."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from agent_foundation import Permission, get_agent
from core_engine import analyze_request
from guardian_runtime import GuardianDecisionType, GuardianRuntime
from opportunity_review import OpportunityReviewEngine


class IntelligenceAgent:
    """Authorize and coordinate deterministic request analysis for AG-01."""

    agent_id = "AG-01"

    def __init__(
        self,
        guardian: GuardianRuntime,
        review_engine: OpportunityReviewEngine | None = None,
    ) -> None:
        if not isinstance(guardian, GuardianRuntime):
            raise ValueError("guardian must be a GuardianRuntime instance.")
        if review_engine is not None and not isinstance(
            review_engine,
            OpportunityReviewEngine,
        ):
            raise ValueError(
                "review_engine must be an OpportunityReviewEngine instance or None."
            )
        definition = get_agent(self.agent_id)
        if definition is None:
            raise RuntimeError("AG-01 is not registered in Agent Foundation.")
        self.definition = definition
        self._guardian = guardian
        self._review_engine = review_engine or OpportunityReviewEngine()

    def analyze(
        self,
        request_text: str,
        opportunity_id: str,
        prior_claims: Mapping[str, list[dict[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        """Analyze and review a request after Guardian allows AG-01 ANALYZE."""
        _validate_inputs(request_text, opportunity_id, prior_claims)
        safe_claims = (
            deepcopy(dict(prior_claims))
            if prior_claims is not None
            else None
        )

        decision = self._guardian.evaluate(
            self.agent_id,
            Permission.ANALYZE,
            {"opportunity_id": opportunity_id.strip()},
        )
        if decision.decision is not GuardianDecisionType.ALLOW:
            raise PermissionError(
                "Guardian did not allow AG-01 ANALYZE: "
                f"{decision.decision.value}. {decision.reason}"
            )

        analysis = analyze_request(
            request_text,
            opportunity_id,
            safe_claims,
        )
        review = self._review_engine.review(
            opportunity_id=analysis["opportunity"]["id"],
            status=analysis["opportunity"]["status"],
            known=analysis["known"],
            missing=analysis["missing"],
            conflicts=analysis["conflicting_fields"],
        )
        return {
            "analysis": analysis,
            "opportunity_review": review,
        }


def _validate_inputs(
    request_text: str,
    opportunity_id: str,
    prior_claims: Mapping[str, list[dict[str, Any]]] | None,
) -> None:
    """Apply core-engine input validation before recording a Guardian check."""
    if not isinstance(request_text, str) or not request_text.strip():
        raise ValueError("request_text must be a non-empty string.")
    if not isinstance(opportunity_id, str) or not opportunity_id.strip():
        raise ValueError("opportunity_id must be a non-empty string.")
    if prior_claims is not None and (
        not isinstance(prior_claims, Mapping)
        or any(
            not isinstance(field_claims, list)
            for field_claims in prior_claims.values()
        )
    ):
        raise ValueError("prior_claims must map field names to lists of claims.")
