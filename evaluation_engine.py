"""Commercial evaluation that keeps fit, confidence, value, and risk separate."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any


_RULES_PATH = Path(__file__).resolve().parent / "rules" / "evaluation_rules.json"
_CLAIM_STATUSES = {"VERIFIED", "REPORTED", "UNVERIFIED", "CONFLICTING", "SUPERSEDED"}


class EvaluationEngine:
    """Rank matched suppliers using editable, normalized commercial assessments.

    ``overall_score`` is a weighted mean of available commercial criteria only.
    Fit and matching confidence are copied through independently, and risk is
    reported separately. Missing/conflicting scores do not count in the mean.
    """

    def __init__(self, rules: Mapping[str, Any] | None = None) -> None:
        self._rules = dict(rules) if rules is not None else self._load_rules()
        self._validate_rules(self._rules)

    def evaluate(
        self,
        candidates: list[Mapping[str, Any]],
        assessments: list[Mapping[str, Any]],
    ) -> list[dict[str, Any]]:
        """Evaluate candidates using supplied score assessments and provenance."""
        if not isinstance(candidates, list) or not isinstance(assessments, list):
            raise ValueError("candidates and assessments must be lists.")

        assessment_by_id: dict[str, Mapping[str, Any]] = {}
        for assessment in assessments:
            if not isinstance(assessment, Mapping):
                raise ValueError("Each assessment must be a mapping.")
            supplier_id = _required_text(assessment.get("supplier_id"), "supplier_id")
            if supplier_id in assessment_by_id:
                raise ValueError(f"Duplicate assessment for supplier {supplier_id}.")
            assessment_by_id[supplier_id] = assessment

        results = [
            self._evaluate_candidate(candidate, assessment_by_id)
            for candidate in candidates
        ]
        results.sort(
            key=lambda result: (
                result["overall_score"] is not None,
                result["overall_score"] if result["overall_score"] is not None else -1,
                result["confidence"] if result["confidence"] is not None else -1,
                -(result["risk_score"] if result["risk_score"] is not None else 101),
                result["supplier_id"],
            ),
            reverse=True,
        )
        return results

    def _evaluate_candidate(
        self,
        candidate: Mapping[str, Any],
        assessments: Mapping[str, Mapping[str, Any]],
    ) -> dict[str, Any]:
        if not isinstance(candidate, Mapping):
            raise ValueError("Each candidate must be a mapping.")
        supplier_id = _required_text(candidate.get("supplier_id"), "supplier_id")
        assessment = assessments.get(supplier_id, {})
        raw_scores = assessment.get("commercial_scores", {})
        if not isinstance(raw_scores, Mapping):
            raise ValueError("commercial_scores must be a mapping.")

        unknown_criteria = set(raw_scores) - set(self._rules["criteria_weights"])
        if unknown_criteria:
            raise ValueError(
                f"Unsupported commercial criteria: {', '.join(sorted(unknown_criteria))}."
            )

        criteria: dict[str, dict[str, Any]] = {}
        for criterion, raw_score in raw_scores.items():
            parsed = self._parse_score(criterion, raw_score)
            if parsed is not None:
                criteria[criterion] = parsed

        available_weight = sum(
            self._rules["criteria_weights"][criterion]
            for criterion in criteria
        )
        commercial_value = (
            round(
                sum(
                    score["score"] * self._rules["criteria_weights"][criterion]
                    for criterion, score in criteria.items()
                )
                / available_weight
            )
            if available_weight
            else None
        )
        commercial_data_confidence = (
            round(
                sum(
                    self._rules["criteria_weights"][criterion]
                    for criterion, score in criteria.items()
                    if score["verification_status"] == "VERIFIED"
                )
                * 100
                / available_weight
            )
            if available_weight
            else 0
        )

        risk_score = assessment.get("risk_score")
        if risk_score is not None:
            risk_score = round(_validated_score(risk_score, "risk_score"))
        risk_level = self._risk_level(risk_score)
        recommendation = self._recommendation(commercial_value)

        reasons = self._build_reasons(
            criteria,
            commercial_value,
            commercial_data_confidence,
            risk_score,
            assessment.get("risk_factors", []),
        )
        return {
            "supplier_id": supplier_id,
            "supplier_name": candidate.get("supplier_name", supplier_id),
            "fit_score": _optional_score(candidate.get("fit_score"), "fit_score"),
            "confidence": _optional_score(candidate.get("confidence"), "confidence"),
            "commercial_value_score": commercial_value,
            "overall_score": commercial_value,
            "commercial_data_confidence": commercial_data_confidence,
            "criterion_assessments": criteria,
            "unassessed_criteria": [
                criterion
                for criterion in self._rules["criteria_weights"]
                if criterion not in criteria
            ],
            "risk_score": risk_score,
            "risk_level": risk_level,
            "recommendation": recommendation,
            "reasons": reasons,
        }

    def _parse_score(
        self,
        criterion: str,
        raw_score: Any,
    ) -> dict[str, Any] | None:
        if isinstance(raw_score, Mapping):
            score = raw_score.get("score")
            status = raw_score.get("verification_status", "REPORTED")
            source = raw_score.get("source")
            evidence = raw_score.get("evidence")
        else:
            score = raw_score
            status = "REPORTED"
            source = None
            evidence = None
        score = _validated_score(score, criterion)
        if not isinstance(status, str) or status.upper() not in _CLAIM_STATUSES:
            raise ValueError(f"Invalid verification_status for {criterion}.")
        status = status.upper()
        if status in {"CONFLICTING", "SUPERSEDED"}:
            return None
        if source is not None and not isinstance(source, str):
            raise ValueError(f"source for {criterion} must be a string or None.")
        if evidence is not None and not isinstance(evidence, str):
            raise ValueError(f"evidence for {criterion} must be a string or None.")
        return {
            "score": round(score),
            "verification_status": status,
            "source": source,
            "evidence": evidence,
        }

    def _recommendation(self, overall_score: int | None) -> str:
        if overall_score is None:
            return "REVIEW"
        thresholds = self._rules["recommendation_thresholds"]
        if overall_score >= _validated_score(
            thresholds.get("strong_candidate"), "strong_candidate"
        ):
            return "STRONG CANDIDATE"
        if overall_score >= _validated_score(
            thresholds.get("candidate"), "candidate"
        ):
            return "CANDIDATE"
        return "REVIEW"

    def _risk_level(self, risk_score: int | None) -> str:
        if risk_score is None:
            return "UNKNOWN"
        thresholds = self._rules["risk_thresholds"]
        if risk_score <= _validated_score(thresholds.get("low_max"), "low_max"):
            return "LOW"
        if risk_score <= _validated_score(
            thresholds.get("medium_max"), "medium_max"
        ):
            return "MEDIUM"
        return "HIGH"

    def _build_reasons(
        self,
        criteria: Mapping[str, Mapping[str, Any]],
        overall_score: int | None,
        commercial_data_confidence: int,
        risk_score: int | None,
        risk_factors: Any,
    ) -> list[str]:
        reasons = [
            (
                f"Commercial value score is {overall_score}, calculated from "
                f"{len(criteria)} available criterion/criteria."
                if overall_score is not None
                else "No commercial criterion scores were available."
            ),
            (
                f"{commercial_data_confidence}% of scored commercial criteria "
                "are verified."
            ),
            "Price is one configurable criterion; the cheapest supplier is not selected automatically.",
        ]
        unverified = [
            criterion
            for criterion, score in criteria.items()
            if score["verification_status"] != "VERIFIED"
        ]
        if unverified:
            reasons.append(
                "Scores are not verified for: "
                f"{', '.join(unverified)}."
            )
        if risk_score is None:
            reasons.append("Risk was not assessed.")
        else:
            reasons.append(f"Risk score is {risk_score}/100 ({self._risk_level(risk_score)}).")
        if risk_factors:
            if not isinstance(risk_factors, list) or any(
                not isinstance(factor, str) for factor in risk_factors
            ):
                raise ValueError("risk_factors must be a list of strings.")
            reasons.extend(f"Risk factor: {factor}" for factor in risk_factors)
        return reasons

    @staticmethod
    def _load_rules() -> dict[str, Any]:
        with _RULES_PATH.open(encoding="utf-8") as rules_file:
            rules = json.load(rules_file)
        if not isinstance(rules, dict):
            raise ValueError("Evaluation rules must be a JSON object.")
        return rules

    @staticmethod
    def _validate_rules(rules: dict[str, Any]) -> None:
        weights = rules.get("criteria_weights")
        recommendations = rules.get("recommendation_thresholds")
        risks = rules.get("risk_thresholds")
        if not isinstance(weights, dict) or not weights:
            raise ValueError("criteria_weights must be a non-empty object.")
        for criterion, weight in weights.items():
            if not isinstance(criterion, str) or not criterion.strip():
                raise ValueError("Criterion names must be non-empty strings.")
            if not isinstance(weight, (int, float)) or isinstance(weight, bool) or weight <= 0:
                raise ValueError(f"Weight for {criterion} must be positive.")
        if not isinstance(recommendations, dict) or not isinstance(risks, dict):
            raise ValueError("Recommendation and risk thresholds are required.")
        strong = recommendations.get("strong_candidate")
        candidate = recommendations.get("candidate")
        low = risks.get("low_max")
        medium = risks.get("medium_max")
        strong_value = _validated_score(strong, "strong_candidate")
        candidate_value = _validated_score(candidate, "candidate")
        low_value = _validated_score(low, "low_max")
        medium_value = _validated_score(medium, "medium_max")
        if strong_value < candidate_value:
            raise ValueError("strong_candidate threshold must be >= candidate.")
        if low_value > medium_value:
            raise ValueError("low_max risk threshold must be <= medium_max.")


def _required_text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string.")
    return value.strip()


def _validated_score(value: Any, field: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not 0 <= value <= 100
    ):
        raise ValueError(f"{field} must be a number between 0 and 100.")
    return float(value)


def _optional_score(value: Any, field: str) -> int | None:
    if value is None:
        return None
    return round(_validated_score(value, field))
