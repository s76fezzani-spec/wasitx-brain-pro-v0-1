"""Compare reported claims without silently resolving conflicts."""

from __future__ import annotations

from datetime import datetime
from typing import Any


class VerificationEngine:
    """Create traceable claims and identify conflicting reported values."""

    @staticmethod
    def create_claim(
        value: Any,
        source: str,
        source_type: str = "UNKNOWN",
        confidence: float | None = None,
    ) -> dict[str, Any]:
        """Create a claim with source and recording time."""
        if not isinstance(source, str) or not source.strip():
            raise ValueError("source must be a non-empty string.")
        if not isinstance(source_type, str) or not source_type.strip():
            raise ValueError("source_type must be a non-empty string.")
        if confidence is not None and (
            isinstance(confidence, bool)
            or not isinstance(confidence, (int, float))
            or not 0 <= confidence <= 1
        ):
            raise ValueError("confidence must be a number between 0 and 1 or None.")

        return {
            "value": value,
            "source": source.strip(),
            "source_type": source_type.strip(),
            "confidence": confidence,
            "status": "REPORTED",
            "recorded_at": datetime.now().isoformat(timespec="seconds"),
        }

    @staticmethod
    def compare_claims(
        field: str,
        claims: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Return REPORTED for a single distinct value or CONFLICTING otherwise."""
        if not isinstance(field, str) or not field.strip():
            raise ValueError("field must be a non-empty string.")
        if not isinstance(claims, list):
            raise ValueError("claims must be a list.")
        if any(not isinstance(claim, dict) or "value" not in claim for claim in claims):
            raise ValueError("Each claim must be an object containing a value.")

        unique_values: list[Any] = []
        for claim in claims:
            value = claim["value"]
            if not any(value == existing for existing in unique_values):
                unique_values.append(value)

        if len(unique_values) <= 1:
            return {
                "field": field.strip(),
                "status": "REPORTED",
                "active_value": unique_values[0] if unique_values else None,
                "claims": claims,
                "action": "VERIFY_IF_REQUIRED",
            }

        return {
            "field": field.strip(),
            "status": "CONFLICTING",
            "active_value": None,
            "claims": claims,
            "action": "REQUEST_CURRENT_CONFIRMATION",
            "message": (
                f"Conflicting information detected for '{field.strip()}'. "
                "The Brain will not silently choose one value."
            ),
            "detected_at": datetime.now().isoformat(timespec="seconds"),
        }


if __name__ == "__main__":
    engine = VerificationEngine()
    supplier_claim = engine.create_claim(
        value=10000,
        source="Supplier",
        source_type="DIRECT_RESPONSE",
    )
    website_claim = engine.create_claim(
        value=5000,
        source="Supplier Website",
        source_type="WEBSITE",
    )
    result = engine.compare_claims(
        field="MOQ",
        claims=[supplier_claim, website_claim],
    )
    print("=== WASITx Verification Engine v0.1 ===")
    print(result)
