"""Rule-based first-stage processing for WASITx opportunities."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from verification_engine import VerificationEngine


_RULES_PATH = Path(__file__).resolve().parent / "rules" / "core_rules.json"
_QUANTITY_PATTERN = re.compile(
    r"(?P<value>\d[\d,]*(?:\.\d+)?)\s*"
    r"(?P<unit>pieces?|pcs?|units?|heads?|head of cattle|"
    r"رأسًا|رأسا|رؤوس|راس|قطعة|قطع|وحدة|وحدات)(?=$|[^\w])",
    re.IGNORECASE,
)
_PRODUCT_PATTERN = re.compile(
    r"(?:\bproduct\s+|منتج\s+|\bbreed\s*[:=]\s*|السلالة\s*[:=]\s*)"
    r"(?P<value>[\w-]+)",
    re.IGNORECASE,
)
_AGE_PATTERN = re.compile(
    r"(?:\bage\s*(?:required)?\s*[:=]\s*|العمر(?:\s+المطلوب)?\s*[:=]\s*)"
    r"(?P<value>[^\n;,.]+)",
    re.IGNORECASE,
)
_DESTINATION_PATTERN = re.compile(
    r"(?:\b(?:destination(?:\s+market)?|to|for)\s*[:=]?\s*"
    r"|(?:إلى|لـ|لسوق|الوجهة\s*[:=]?\s*))"
    r"(?P<value>ليبيا|[\w-]+)",
    re.IGNORECASE,
)
_CLIENT_LOCATION_PATTERN = re.compile(
    r"(?:عميل|العميل|buyer|customer)\s+(?:من|in|from)\s+"
    r"(?P<value>ليبيا|[\w-]+)",
    re.IGNORECASE,
)
_SOURCE_MARKET_PATTERN = re.compile(
    r"(?:\bfrom\s+|من\s+)(?P<value>أوروبا|اوروبا|Europe)(?=$|[^\w])",
    re.IGNORECASE,
)
_MARKET_NAMES = {
    "libya": "Libya",
    "ليبيا": "Libya",
    "europe": "Europe",
    "أوروبا": "Europe",
    "اوروبا": "Europe",
}
_UNIT_NAMES = {
    "piece": "pieces",
    "pieces": "pieces",
    "pc": "pieces",
    "pcs": "pieces",
    "unit": "units",
    "units": "units",
    "head": "heads",
    "heads": "heads",
    "head of cattle": "heads",
    "رأسًا": "heads",
    "رأسا": "heads",
    "راس": "heads",
    "رؤوس": "heads",
    "قطعة": "pieces",
    "قطع": "pieces",
    "وحدة": "units",
    "وحدات": "units",
}


def _load_rules() -> dict[str, Any]:
    with _RULES_PATH.open(encoding="utf-8") as rules_file:
        rules = json.load(rules_file)
    if not isinstance(rules, dict):
        raise ValueError("Core rules must be a JSON object.")
    return rules


def _normalise_market(value: str) -> str:
    return _MARKET_NAMES.get(value, value.title())


def _extract_known_facts(request_text: str) -> dict[str, Any]:
    known: dict[str, Any] = {}

    quantity_match = _QUANTITY_PATTERN.search(request_text)
    if quantity_match:
        raw_value = quantity_match.group("value").replace(",", "")
        quantity_value = float(raw_value) if "." in raw_value else int(raw_value)
        known["quantity"] = {
            "value": quantity_value,
            "unit": _UNIT_NAMES[quantity_match.group("unit").lower()],
        }

    product_match = _PRODUCT_PATTERN.search(request_text)
    if product_match:
        known["product"] = product_match.group("value").strip(".,;:")

    age_match = _AGE_PATTERN.search(request_text)
    if age_match:
        known["age"] = age_match.group("value").strip()

    destination_match = _DESTINATION_PATTERN.search(request_text)
    if destination_match is None:
        destination_match = _CLIENT_LOCATION_PATTERN.search(request_text)
    if destination_match:
        known["destination"] = _normalise_market(
            destination_match.group("value").strip(".,;:")
        )

    source_match = _SOURCE_MARKET_PATTERN.search(request_text)
    if source_match:
        known["source_market"] = _normalise_market(
            source_match.group("value").strip(".,;:")
        )

    return known


def _has_field_value(request_text: str, patterns: list[str]) -> bool:
    normalized_text = request_text.casefold()
    for pattern in patterns:
        escaped_pattern = re.escape(pattern.casefold())
        if re.search(rf"{escaped_pattern}\s*[:=]\s*\S+", normalized_text):
            return True
    return False


def analyze_request(
    request_text: str,
    opportunity_id: str,
    prior_claims: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Extract reported facts and assess whether an opportunity is complete enough.

    This deterministic first stage does not verify claims or start commercial
    search. Each extracted fact is passed to VerificationEngine alongside any
    prior claims for that field. Opportunity IDs are supplied by the caller;
    ID management belongs to the future Opportunity Manager.
    """
    if not isinstance(request_text, str) or not request_text.strip():
        raise ValueError("request_text must be a non-empty string.")
    if not isinstance(opportunity_id, str) or not opportunity_id.strip():
        raise ValueError("opportunity_id must be a non-empty string.")
    if prior_claims is not None and (
        not isinstance(prior_claims, dict)
        or any(
            not isinstance(field_claims, list)
            for field_claims in prior_claims.values()
        )
    ):
        raise ValueError("prior_claims must map field names to lists of claims.")

    rules = _load_rules()
    critical_fields = rules.get("critical_request_fields")
    if not isinstance(critical_fields, list):
        raise ValueError("Core rules must define critical_request_fields as a list.")

    # Use a narrow domain profile when the request clearly concerns livestock.
    # Other request types retain the existing generic procurement rules.
    profiles = rules.get("request_profiles", {})
    livestock_profile = profiles.get("livestock", {}) if isinstance(profiles, dict) else {}
    detection_terms = livestock_profile.get("detection_terms", [])
    if isinstance(detection_terms, list) and any(
        isinstance(term, str) and term.casefold() in request_text.casefold()
        for term in detection_terms
    ):
        profile_fields = livestock_profile.get("critical_request_fields")
        if isinstance(profile_fields, list):
            critical_fields = profile_fields

    extracted_facts = _extract_known_facts(request_text)
    verification_engine = VerificationEngine()
    verification: dict[str, dict[str, Any]] = {}
    provenance: dict[str, dict[str, Any]] = {}
    known: dict[str, Any] = {}
    for field, value in extracted_facts.items():
        current_claim = verification_engine.create_claim(
            value=value,
            source="USER_INPUT",
            source_type="USER_INPUT",
        )
        claims = [current_claim, *(prior_claims or {}).get(field, [])]
        field_result = verification_engine.compare_claims(field, claims)
        verification[field] = field_result
        provenance[field] = {
            "status": field_result["status"],
            "source": "USER_INPUT",
            "source_type": "USER_INPUT",
            "confidence": current_claim["confidence"],
            "claims": field_result["claims"],
        }
        if field_result["status"] != "CONFLICTING":
            known[field] = field_result["active_value"]

    missing = [
        field["label"]
        for field in critical_fields
        if not _has_field_value(request_text, field["input_patterns"])
    ]
    conflicting_fields = [
        field for field, result in verification.items()
        if result["status"] == "CONFLICTING"
    ]
    incomplete = bool(missing or conflicting_fields)

    return {
        "opportunity": {
            "id": opportunity_id.strip(),
            "status": "INCOMPLETE" if incomplete else "QUALIFIED",
        },
        "known": known,
        "provenance": provenance,
        "verification": verification,
        "missing": missing,
        "conflicting_fields": conflicting_fields,
        "action": (
            "Resolve conflicting claims and ask for missing critical information."
            if conflicting_fields and missing
            else (
                "Request current confirmation for conflicting claims."
                if conflicting_fields
                else (
                    "Ask for missing critical information."
                    if missing
                    else "Proceed to opportunity review before any commercial search."
                )
            )
        ),
        "commercial_search": {
            "status": "NOT READY" if incomplete else "PENDING OPPORTUNITY REVIEW",
            "permitted": False,
        },
    }


if __name__ == "__main__":
    example_request = "عميل من ليبيا يحتاج 20,000 قطعة من منتج X من أوروبا."
    opportunity = analyze_request(example_request, "OP-0001")
    print("=== WASITx Brain Core Engine v0.1 ===")
    print(json.dumps(opportunity, ensure_ascii=False, indent=2))
