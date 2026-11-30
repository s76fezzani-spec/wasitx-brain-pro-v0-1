"""Internal opportunity review and supplier matching pipeline."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from data_store import DataStore
from evaluation_engine import EvaluationEngine
from matching_engine import MatchingEngine
from opportunity_review import OpportunityReviewEngine
from party_registry import PartyRegistry


_CONFLICTING_STATUS = "CONFLICTING"
_PENDING_DUPLICATE_REVIEW = "PENDING_HUMAN_REVIEW"


class OpportunityPipeline:
    """Gate qualified opportunities before matching against local parties."""

    def __init__(
        self,
        party_registry: PartyRegistry,
        review_engine: OpportunityReviewEngine | None = None,
        matching_engine: MatchingEngine | None = None,
        evaluation_engine: EvaluationEngine | None = None,
        data_store: DataStore | None = None,
    ) -> None:
        if data_store is not None and not isinstance(data_store, DataStore):
            raise ValueError("data_store must be a DataStore instance or None.")
        self._party_registry = party_registry
        self._review_engine = review_engine or OpportunityReviewEngine()
        self._matching_engine = matching_engine or MatchingEngine()
        self._evaluation_engine = evaluation_engine or EvaluationEngine()
        self._data_store = data_store

    def run(
        self,
        opportunity: Mapping[str, Any],
        assessments: list[Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Review, match, and commercially evaluate a local supplier registry."""
        if not isinstance(opportunity, Mapping):
            raise ValueError("opportunity must be a mapping.")
        if assessments is not None and not isinstance(assessments, list):
            raise ValueError("assessments must be a list or None.")
        opportunity_id = opportunity.get("id")
        if not isinstance(opportunity_id, str) or not opportunity_id.strip():
            raise ValueError("opportunity must contain a non-empty id.")
        status = opportunity.get("status")
        if not isinstance(status, str) or not status.strip():
            raise ValueError("opportunity must contain a status.")
        known = opportunity.get("known", {})
        missing = opportunity.get("missing", [])
        conflicts = opportunity.get(
            "conflicting_fields",
            opportunity.get("conflicts", []),
        )
        if not isinstance(known, dict):
            raise ValueError("opportunity known must be a dictionary.")
        if not isinstance(missing, list):
            raise ValueError("opportunity missing must be a list.")
        if not isinstance(conflicts, list):
            raise ValueError("opportunity conflicts must be a list.")

        review = self._review_engine.review(
            opportunity_id=opportunity_id,
            status=status,
            known=known,
            missing=missing,
            conflicts=conflicts,
        )
        if status != "QUALIFIED":
            reasons = [
                f"Opportunity status is {status}; QUALIFIED is required.",
                *review["reasons"],
            ]
            return self._result(opportunity_id, "HOLD", False, [], reasons)
        if not review["search_permitted"]:
            return self._result(
                opportunity_id,
                "HOLD",
                False,
                [],
                list(review["reasons"]),
            )

        supplier_records = self._party_registry.list_parties()
        pending_review_ids = self._pending_duplicate_party_ids()
        suppliers = self._prepare_suppliers(supplier_records, pending_review_ids)
        matching_input = {
            "id": opportunity_id,
            "known": known,
        }
        matches: list[Mapping[str, Any]] = []
        matches.extend(self._matching_engine.match(matching_input, suppliers))
        evaluated = self._evaluation_engine.evaluate(matches, assessments or [])
        candidates = [self._public_candidate(result) for result in evaluated]
        result = self._result(
            opportunity_id,
            "MATCHED",
            True,
            candidates,
            list(review["reasons"]),
        )
        result["evaluation_status"] = "EVALUATED"
        return result

    def persist_evaluation(
        self,
        opportunity_id: str,
        candidate: Mapping[str, Any],
        input_context: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Persist one explicitly selected evaluation as a derived record."""
        if self._data_store is None:
            raise RuntimeError(
                "A shared DataStore is required to persist evaluations."
            )
        if not isinstance(candidate, Mapping):
            raise ValueError("candidate must be a mapping.")
        if not isinstance(input_context, Mapping):
            raise ValueError("input_context must be a mapping.")

        opportunity_id = _required_text(opportunity_id, "opportunity_id")
        party_id = _required_text(candidate.get("party_id"), "party_id")
        opportunity_record = self._data_store.get_record(opportunity_id)
        party_record = self._data_store.get_record(party_id)
        if opportunity_record["entity_type"] != "opportunities":
            raise ValueError(
                f"Record {opportunity_id!r} is not an opportunity."
            )
        if party_record["entity_type"] != "parties":
            raise ValueError(f"Record {party_id!r} is not a party.")

        score_fields = (
            "fit_score",
            "confidence",
            "commercial_value",
            "risk_score",
            "overall_score",
        )
        missing_scores = [field for field in score_fields if field not in candidate]
        if missing_scores:
            raise ValueError(
                "candidate is missing evaluation scores: "
                f"{', '.join(missing_scores)}."
            )
        required_scores = {
            field: candidate[field] for field in score_fields
        }
        rules = getattr(self._evaluation_engine, "_rules", None)
        if not isinstance(rules, Mapping):
            raise ValueError(
                "Evaluation rules are unavailable for a reproducible record."
            )

        evaluated_at = datetime.now(timezone.utc).isoformat(
            timespec="microseconds"
        ).replace("+00:00", "Z")
        evaluation_id = f"EVAL-{uuid4().hex.upper()}"
        evaluation = {
            "evaluation_id": evaluation_id,
            "entity_type": "evaluation",
            "opportunity_id": opportunity_id,
            "party_id": party_id,
            "status": "OFFICIAL",
            "derived": True,
            **required_scores,
            "evaluated_at": evaluated_at,
            "rules_version": rules.get("version"),
            "rules_snapshot": dict(rules),
            "input_context": dict(input_context),
        }
        return self._data_store.create_record(
            record_id=evaluation_id,
            entity_type="evaluation",
            data=evaluation,
            status="OFFICIAL",
            source="OpportunityPipeline.persist_evaluation",
        )

    @staticmethod
    def _public_candidate(result: Mapping[str, Any]) -> dict[str, Any]:
        """Expose evaluation fields without leaking registry contact details."""
        return {
            "party_id": result["supplier_id"],
            "supplier_id": result["supplier_id"],
            "supplier_name": result["supplier_name"],
            "fit_score": result["fit_score"],
            "confidence": result["confidence"],
            "commercial_value": result["commercial_value_score"],
            "risk_score": result["risk_score"],
            "overall_score": result["overall_score"],
            "risk_level": result["risk_level"],
            "commercial_data_confidence": result["commercial_data_confidence"],
            "recommendation": result["recommendation"],
            "reasons": result["reasons"],
            "criterion_assessments": result["criterion_assessments"],
            "unassessed_criteria": result["unassessed_criteria"],
        }

    def _pending_duplicate_party_ids(self) -> set[str]:
        warnings = self._party_registry.get_duplicate_warnings()
        pending: set[str] = set()
        for warning in warnings:
            if not isinstance(warning, Mapping):
                continue
            if warning.get("status") != _PENDING_DUPLICATE_REVIEW:
                continue
            for key in ("party_id", "possible_duplicate_party_id"):
                party_id = warning.get(key)
                if isinstance(party_id, str):
                    pending.add(party_id)
        return pending

    @staticmethod
    def _prepare_suppliers(
        parties: list[dict[str, Any]],
        pending_review_ids: set[str],
    ) -> list[dict[str, Any]]:
        if not isinstance(parties, list):
            raise ValueError("PartyRegistry.list_parties() must return a list.")

        suppliers: list[dict[str, Any]] = []
        seen_party_ids: set[str] = set()
        field_mapping = {
            "products": "product",
            "country": "country",
            "moq": "moq",
            "export_capable": "export_capable",
            "export_markets": "target_markets",
            "availability": "availability",
            "commercial_terms": "commercial_terms",
        }
        for party in parties:
            if not isinstance(party, Mapping):
                raise ValueError("Party registry returned a non-mapping party.")
            if party.get("party_type") != "SUPPLIER":
                continue
            party_id = party.get("party_id")
            if not isinstance(party_id, str) or not party_id.strip():
                raise ValueError("Registered supplier is missing party_id.")
            if party_id in seen_party_ids or party_id in pending_review_ids:
                continue
            seen_party_ids.add(party_id)

            verification_status = party.get("verification_status", {})
            if not isinstance(verification_status, Mapping):
                verification_status = {}
            supplier: dict[str, Any] = {
                "id": party_id,
                "name": party.get("legal_name", party_id),
                "verified_fields": [],
            }
            for registry_field, matching_field in field_mapping.items():
                value = party.get(registry_field)
                if value is None:
                    continue
                if verification_status.get(registry_field) == _CONFLICTING_STATUS:
                    continue
                if registry_field == "products":
                    product = value[0] if isinstance(value, list) and value else value
                    if isinstance(product, str):
                        supplier[matching_field] = product
                else:
                    supplier[matching_field] = value
                if verification_status.get(registry_field) == "VERIFIED":
                    supplier["verified_fields"].append(matching_field)

            if verification_status.get("country") != _CONFLICTING_STATUS:
                supplier["country"] = party.get("country")
                if verification_status.get("country") == "VERIFIED":
                    supplier["verified_fields"].append("country")
            suppliers.append(supplier)
        return suppliers

    @staticmethod
    def _result(
        opportunity_id: str,
        pipeline_status: str,
        search_permitted: bool,
        candidates: list[dict[str, Any]],
        reasons: list[str],
    ) -> dict[str, Any]:
        return {
            "opportunity_id": opportunity_id,
            "pipeline_status": pipeline_status,
            "search_permitted": search_permitted,
            "candidates": candidates,
            "number_of_candidates": len(candidates),
            "reasons": reasons,
        }


def _required_text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string.")
    return value.strip()