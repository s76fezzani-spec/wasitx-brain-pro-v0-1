"""Initial rule-based review before commercial search."""

from __future__ import annotations

from typing import Any


class OpportunityReviewEngine:
    """Hold incomplete or conflicting opportunities; otherwise permit search."""

    def review(
        self,
        opportunity_id: str,
        status: str,
        known: dict[str, Any],
        missing: list[Any],
        conflicts: list[Any],
    ) -> dict[str, Any]:
        """Review qualification state and return a search decision."""
        if not isinstance(opportunity_id, str) or not opportunity_id.strip():
            raise ValueError("opportunity_id is required.")
        if not isinstance(status, str) or not status.strip():
            raise ValueError("status is required.")
        if not isinstance(known, dict):
            raise ValueError("known must be a dictionary.")
        if not isinstance(missing, list):
            raise ValueError("missing must be a list.")
        if not isinstance(conflicts, list):
            raise ValueError("conflicts must be a list.")

        if status == "INCOMPLETE" or missing:
            reasons = ["Critical information is missing."]
            if missing:
                reasons.extend(str(item) for item in missing)
            return {
                "opportunity_id": opportunity_id,
                "decision": "HOLD",
                "search_permitted": False,
                "priority": "LOW",
                "reasons": reasons,
            }

        if conflicts:
            return {
                "opportunity_id": opportunity_id,
                "decision": "HOLD",
                "search_permitted": False,
                "priority": "LOW",
                "reasons": [
                    "Conflicting information requires verification.",
                    *(str(conflict) for conflict in conflicts),
                ],
            }

        if status not in {"QUALIFIED", "OPPORTUNITY REVIEW"}:
            return {
                "opportunity_id": opportunity_id,
                "decision": "HOLD",
                "search_permitted": False,
                "priority": "LOW",
                "reasons": [
                    "Opportunity must be qualified before commercial search."
                ],
            }

        return {
            "opportunity_id": opportunity_id,
            "decision": "PROCEED",
            "search_permitted": True,
            "priority": self._calculate_priority(known),
            "reasons": [
                "Opportunity is qualified.",
                "No critical missing information detected.",
                "No unresolved conflicts detected.",
            ],
        }

    @staticmethod
    def _calculate_priority(known: dict[str, Any]) -> str:
        """Calculate an initial search priority from the requested quantity."""
        quantity = known.get("quantity")
        if isinstance(quantity, dict):
            value = quantity.get("value")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                if value >= 100000:
                    return "HIGH"
                if value >= 10000:
                    return "MEDIUM"
        return "NORMAL"
