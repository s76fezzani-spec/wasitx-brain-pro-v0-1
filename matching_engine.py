"""Internal supplier matching for WASITx Brain v0.1."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any


_MATCH_THRESHOLD = 80
_PARTIAL_MATCH_THRESHOLD = 50
_UNKNOWN_FIT_SCORE = 0.5


class MatchingEngine:
    """Compare a qualified opportunity with locally supplied supplier records.

    Each applicable criterion has equal weight. Known matches score 1, known
    mismatches score 0, and missing supplier data scores neutrally (0.5).
    Confidence is calculated separately as the proportion of applicable
    supplier fields explicitly listed in ``verified_fields``.
    """

    def match(
        self,
        opportunity: Mapping[str, Any],
        suppliers: Iterable[Mapping[str, Any]],
    ) -> list[dict[str, Any]]:
        """Return suppliers ranked by fit score and then confidence."""
        if not isinstance(opportunity, Mapping):
            raise ValueError("opportunity must be a mapping.")
        opportunity_id = opportunity.get("id")
        if not isinstance(opportunity_id, str) or not opportunity_id.strip():
            raise ValueError("opportunity must contain a non-empty id.")
        known = opportunity.get("known")
        if not isinstance(known, Mapping):
            raise ValueError("opportunity must contain known information.")
        if not isinstance(suppliers, Iterable) or isinstance(
            suppliers, (str, bytes, Mapping)
        ):
            raise ValueError("suppliers must be an iterable of supplier mappings.")

        criteria = self._build_criteria(known)
        results = [
            self._score_supplier(opportunity_id, supplier, criteria)
            for supplier in suppliers
        ]
        results.sort(
            key=lambda result: (
                result["fit_score"],
                result["confidence"],
                result["supplier_id"],
            ),
            reverse=True,
        )
        return results

    @staticmethod
    def _build_criteria(known: Mapping[str, Any]) -> dict[str, Any]:
        criteria: dict[str, Any] = {}
        product = known.get("product")
        if product is not None:
            criteria["product"] = product

        source_market = known.get("source_market")
        if source_market is not None:
            criteria["country"] = source_market

        quantity = known.get("quantity")
        if isinstance(quantity, Mapping) and quantity.get("value") is not None:
            criteria["moq"] = quantity["value"]

        destination = known.get("destination")
        if destination is not None:
            criteria["export_capable"] = destination
            criteria["target_markets"] = destination

        if product is not None:
            criteria["availability"] = product

        commercial_terms = known.get("commercial_terms")
        if isinstance(commercial_terms, Mapping) and commercial_terms:
            criteria["commercial_terms"] = commercial_terms
        return criteria

    def _score_supplier(
        self,
        opportunity_id: str,
        supplier: Mapping[str, Any],
        criteria: Mapping[str, Any],
    ) -> dict[str, Any]:
        if not isinstance(supplier, Mapping):
            raise ValueError("Each supplier must be a mapping.")
        supplier_id = supplier.get("id")
        if not isinstance(supplier_id, str) or not supplier_id.strip():
            raise ValueError("Each supplier must contain a non-empty id.")

        verified_fields = supplier.get("verified_fields", [])
        if not isinstance(verified_fields, (list, tuple, set)) or any(
            not isinstance(field, str) for field in verified_fields
        ):
            raise ValueError("verified_fields must be a collection of field names.")
        verified = set(verified_fields)

        criterion_scores: dict[str, float | None] = {
            field: self._compare(field, expected, supplier)
            for field, expected in criteria.items()
        }
        denominator = len(criterion_scores)
        fit_score = (
            round(
                sum(
                    _UNKNOWN_FIT_SCORE if score is None else score
                    for score in criterion_scores.values()
                )
                * 100
                / denominator
            )
            if denominator
            else 0
        )
        confidence = (
            round(
                sum(field in verified for field in criteria)
                * 100
                / denominator
            )
            if denominator
            else 0
        )

        if fit_score >= _MATCH_THRESHOLD:
            status = "MATCH"
        elif fit_score >= _PARTIAL_MATCH_THRESHOLD:
            status = "PARTIAL MATCH"
        else:
            status = "NOT SUITABLE"

        matched = [
            field for field, score in criterion_scores.items() if score == 1
        ]
        mismatched = [
            field for field, score in criterion_scores.items() if score == 0
        ]
        unknown = [
            field for field, score in criterion_scores.items() if score is None
        ]

        reasons = [
            f"Matched criteria: {', '.join(matched)}." if matched
            else "No criteria were confirmed as matching."
        ]
        if mismatched:
            reasons.append(f"Mismatched criteria: {', '.join(mismatched)}.")
        if unknown:
            reasons.append(
                "Supplier data is missing for: "
                f"{', '.join(unknown)}; these criteria are unassessed."
            )
        unverified = [
            field
            for field in criteria
            if field in supplier and field not in verified
        ]
        if unverified:
            reasons.append(
                "Reported but unverified supplier data was used for: "
                f"{', '.join(unverified)}."
            )
        if not criteria:
            reasons.append("No comparable opportunity criteria were provided.")

        return {
            "opportunity_id": opportunity_id,
            "supplier_id": supplier_id,
            "supplier_name": supplier.get("name", supplier_id),
            "fit_score": fit_score,
            "confidence": confidence,
            "status": status,
            "reasons": reasons,
            "matched_criteria": matched,
            "mismatched_criteria": mismatched,
            "unassessed_criteria": unknown,
        }

    @staticmethod
    def _compare(
        field: str,
        expected: Any,
        supplier: Mapping[str, Any],
    ) -> float | None:
        if field not in supplier or supplier[field] is None:
            return None
        actual = supplier[field]

        if field == "product":
            if not isinstance(expected, str) or not isinstance(actual, str):
                return None
            return float(expected.strip().casefold() == actual.strip().casefold())

        if field == "country":
            if not isinstance(expected, str) or not isinstance(actual, str):
                return None
            expected_value = expected.strip().casefold()
            actual_value = actual.strip().casefold()
            if expected_value == "europe":
                return float(actual_value in _EUROPEAN_COUNTRIES)
            return float(expected_value == actual_value)

        if field == "moq":
            if not _is_number(expected) or not _is_number(actual):
                return None
            return float(expected >= actual)

        if field == "export_capable":
            if not isinstance(actual, bool):
                return None
            return float(actual)

        if field == "target_markets":
            if not isinstance(expected, str) or not isinstance(
                actual, (list, tuple, set)
            ):
                return None
            return float(
                any(
                    isinstance(market, str)
                    and market.strip().casefold() == expected.strip().casefold()
                    for market in actual
                )
            )

        if field == "availability":
            if not isinstance(actual, bool):
                return None
            return float(actual)

        if field == "commercial_terms":
            if not isinstance(expected, Mapping) or not isinstance(actual, Mapping):
                return None
            if not all(key in actual for key in expected):
                return None
            return float(all(actual[key] == value for key, value in expected.items()))

        return None


_EUROPEAN_COUNTRIES = frozenset(
    {
        "albania", "andorra", "austria", "belarus", "belgium",
        "bosnia and herzegovina", "bulgaria", "croatia", "cyprus",
        "czechia", "denmark", "estonia", "finland", "france",
        "germany", "greece", "hungary", "iceland", "ireland",
        "italy", "kosovo", "latvia", "liechtenstein", "lithuania",
        "luxembourg", "malta", "moldova", "monaco", "montenegro",
        "netherlands", "north macedonia", "norway", "poland",
        "portugal", "romania", "russia", "san marino", "serbia",
        "slovakia", "slovenia", "spain", "sweden", "switzerland",
        "ukraine", "united kingdom", "vatican city",
    }
)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)
