"""Local-first, in-memory registry for WASITx parties."""

from __future__ import annotations

import re
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from data_store import DataStore


_PARTY_TYPES = {"SUPPLIER", "BUYER"}
_VERIFICATION_STATUSES = {
    "VERIFIED",
    "REPORTED",
    "UNVERIFIED",
    "CONFLICTING",
    "SUPERSEDED",
}
_INFORMATION_FIELDS = {
    "products",
    "export_markets",
    "moq",
    "supply_capacity",
    "export_capable",
    "availability",
    "commercial_terms",
    "interaction_history",
    "risks",
    "incidents",
    "historical_trust",
}


class ConfirmedDuplicateError(ValueError):
    """Raised when identity data confirms that a party is already registered."""

    def __init__(self, existing_party_id: str, matching_rule: str) -> None:
        self.existing_party_id = existing_party_id
        self.matching_rule = matching_rule
        super().__init__(
            f"Party matches existing record {existing_party_id} "
            f"by {matching_rule}."
        )


class PartyRegistry:
    """Register parties and optionally persist them through a local DataStore.

    Without a supplied DataStore, the registry retains its original
    in-memory-only behavior. A supplied DataStore is the durable source of
    truth and is used to reconstruct registry state on startup.
    """

    def __init__(self, data_store: DataStore | None = None) -> None:
        if data_store is not None and not isinstance(data_store, DataStore):
            raise ValueError("data_store must be a DataStore instance or None.")
        self._data_store = data_store
        self._parties: dict[str, dict[str, Any]] = {}
        self._duplicate_warnings: list[dict[str, Any]] = []
        self._refresh_from_store()

    def register_party(
        self,
        *,
        party_type: str,
        legal_name: str,
        country: str,
        source: str,
        registration_number: str | None = None,
        website: str | None = None,
        contact_email: str | None = None,
        information: dict[str, Any] | None = None,
        verified_fields: set[str] | list[str] | tuple[str, ...] = (),
    ) -> dict[str, Any]:
        """Register a party or warn when available data suggests a duplicate."""
        self._refresh_from_store()
        party_type_normalized = _required_text(party_type, "party_type").upper()
        if party_type_normalized not in _PARTY_TYPES:
            raise ValueError("party_type must be SUPPLIER or BUYER.")
        legal_name = _required_text(legal_name, "legal_name")
        country = _required_text(country, "country")
        source = _required_text(source, "source")
        registration_number = _optional_text(
            registration_number, "registration_number"
        )
        website = _optional_text(website, "website")
        contact_email = _optional_text(contact_email, "contact_email")
        if information is None:
            information = {}
        if not isinstance(information, dict):
            raise ValueError("information must be a dictionary.")
        unknown_fields = set(information) - _INFORMATION_FIELDS
        if unknown_fields:
            raise ValueError(
                f"Unsupported information fields: {', '.join(sorted(unknown_fields))}."
            )
        if not isinstance(verified_fields, (set, list, tuple)) or any(
            not isinstance(field, str) for field in verified_fields
        ):
            raise ValueError("verified_fields must be a collection of field names.")
        verified = set(verified_fields)
        unprovided_verified = verified - (
            set(information) | {"legal_name", "country", "registration_number", "website", "contact_email"}
        )
        if unprovided_verified:
            raise ValueError(
                "verified_fields references values not supplied: "
                f"{', '.join(sorted(unprovided_verified))}."
            )

        identity = {
            "party_type": party_type_normalized,
            "legal_name": legal_name,
            "country": country,
            "registration_number": registration_number,
            "website": website,
            "contact_email": contact_email,
        }
        duplicate = self._find_confirmed_duplicate(identity)
        if duplicate is not None:
            existing_party_id, matching_rule = duplicate
            raise ConfirmedDuplicateError(existing_party_id, matching_rule)

        now = _timestamp()
        party_id = f"PTY-{uuid4().hex.upper()}"
        claims: dict[str, list[dict[str, Any]]] = {}
        values = {**identity, **information}
        for field, value in values.items():
            if value is not None:
                claims[field] = [
                    self._claim(
                        value=value,
                        source=source,
                        verification_status=(
                            "VERIFIED" if field in verified else "REPORTED"
                        ),
                        recorded_at=now,
                    )
                ]

        party: dict[str, Any] = {
            "party_id": party_id,
            **identity,
            **deepcopy(information),
            "verification_status": {
                field: claims[field][-1]["verification_status"]
                for field in claims
            },
            "claims": claims,
            "last_verified": {
                field: now for field in verified if field in claims
            },
            "created_at": now,
            "updated_at": now,
        }
        warnings = self._find_possible_duplicates(identity, party_id)
        if self._data_store is not None:
            self._data_store.create_record(
                record_id=party_id,
                entity_type="parties",
                data=party,
                status="REGISTERED",
                source=source,
            )
        self._parties[party_id] = party
        self._duplicate_warnings.extend(warnings)
        return {
            "party": deepcopy(party),
            "duplicate_warnings": deepcopy(warnings),
            "requires_human_review": bool(warnings),
        }

    def update_information(
        self,
        party_id: str,
        *,
        field: str,
        value: Any,
        source: str,
        verification_status: str = "REPORTED",
    ) -> dict[str, Any]:
        """Append a sourced assertion while retaining prior assertions."""
        self._refresh_from_store()
        party = deepcopy(self._get_party(party_id))
        if field not in _INFORMATION_FIELDS | {
            "legal_name",
            "country",
            "registration_number",
            "website",
            "contact_email",
        }:
            raise ValueError(f"Unsupported party information field: {field}.")
        source = _required_text(source, "source")
        status = _required_text(
            verification_status, "verification_status"
        ).upper()
        if status not in _VERIFICATION_STATUSES:
            raise ValueError("Invalid verification_status.")
        if value is None:
            raise ValueError("value cannot be None.")

        now = _timestamp()
        claims = party["claims"].setdefault(field, [])
        claims.append(
            self._claim(
                value=value,
                source=source,
                verification_status=status,
                recorded_at=now,
            )
        )
        party[field] = deepcopy(value)
        party["verification_status"][field] = status
        if status == "VERIFIED":
            party["last_verified"][field] = now
        party["updated_at"] = now
        if self._data_store is not None:
            self._data_store.update_record(
                party_id,
                data=party,
                source=source,
            )
        self._parties[party_id] = party
        return deepcopy(party)

    def get_party(self, party_id: str) -> dict[str, Any]:
        """Return a party record without exposing mutable registry state."""
        self._refresh_from_store()
        return deepcopy(self._get_party(party_id))

    def list_parties(self) -> list[dict[str, Any]]:
        """Return all parties in registration order."""
        self._refresh_from_store()
        return [deepcopy(party) for party in self._parties.values()]

    def get_duplicate_warnings(self) -> list[dict[str, Any]]:
        """Return potential duplicate warnings that need human review."""
        self._refresh_from_store()
        return deepcopy(self._duplicate_warnings)

    def close(self) -> None:
        """Close the configured persistence layer, if present."""
        if self._data_store is not None:
            self._data_store.close()

    def _refresh_from_store(self) -> None:
        if self._data_store is None:
            return

        records = self._data_store.list_records(entity_type="parties")
        parties: dict[str, dict[str, Any]] = {}
        warnings: list[dict[str, Any]] = []
        for record in records:
            party_id = record["record_id"]
            party = record["data"]
            if not isinstance(party, dict) or party.get("party_id") != party_id:
                raise ValueError(
                    f"Persisted party record {party_id!r} is malformed."
                )
            warnings.extend(self._find_possible_duplicates(party, party_id, parties))
            parties[party_id] = party
        self._parties = parties
        self._duplicate_warnings = warnings

    def _find_confirmed_duplicate(
        self,
        identity: dict[str, Any],
    ) -> tuple[str, str] | None:
        for party_id, party in self._parties.items():
            if party["party_type"] != identity["party_type"]:
                continue
            existing_registration = _normalize_registration(
                party.get("registration_number")
            )
            incoming_registration = _normalize_registration(
                identity.get("registration_number")
            )
            if (
                existing_registration
                and incoming_registration
                and existing_registration == incoming_registration
                and _normalize_text(party["country"])
                == _normalize_text(identity["country"])
            ):
                return party_id, "legal registration number and country"

            existing_website = _normalize_website(party.get("website"))
            incoming_website = _normalize_website(identity.get("website"))
            if (
                existing_website
                and incoming_website
                and _normalize_text(party["legal_name"])
                == _normalize_text(identity["legal_name"])
                and _normalize_text(party["country"])
                == _normalize_text(identity["country"])
                and existing_website == incoming_website
            ):
                return party_id, "legal name, country, and website"
        return None

    def _find_possible_duplicates(
        self,
        identity: dict[str, Any],
        new_party_id: str,
        parties: dict[str, dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        warnings = []
        existing_parties = self._parties if parties is None else parties
        for existing_id, party in existing_parties.items():
            if existing_id == new_party_id:
                continue
            if party["party_type"] != identity["party_type"]:
                continue
            indicators: list[str] = []
            same_name = _normalize_text(party["legal_name"]) == _normalize_text(
                identity["legal_name"]
            )
            same_country = _normalize_text(party["country"]) == _normalize_text(
                identity["country"]
            )
            if same_name:
                indicators.append("same legal name")
            if same_name and same_country:
                indicators.append("same legal name and country; website unavailable or different")

            existing_email = _normalize_text(party.get("contact_email"))
            incoming_email = _normalize_text(identity.get("contact_email"))
            if existing_email and incoming_email and existing_email == incoming_email:
                indicators.append("same contact email (supporting signal only)")

            existing_website = _normalize_website(party.get("website"))
            incoming_website = _normalize_website(identity.get("website"))
            if existing_website and incoming_website and existing_website == incoming_website:
                indicators.append("same website")

            if indicators:
                warnings.append(
                    {
                        "party_id": new_party_id,
                        "possible_duplicate_party_id": existing_id,
                        "indicators": indicators,
                        "status": "PENDING_HUMAN_REVIEW",
                        "action": "REVIEW_POSSIBLE_DUPLICATE",
                        "created_at": _timestamp(),
                    }
                )
        return warnings

    def _get_party(self, party_id: str) -> dict[str, Any]:
        try:
            return self._parties[party_id]
        except KeyError:
            raise KeyError(f"Unknown party: {party_id}") from None

    @staticmethod
    def _claim(
        *,
        value: Any,
        source: str,
        verification_status: str,
        recorded_at: str,
    ) -> dict[str, Any]:
        return {
            "value": deepcopy(value),
            "source": source,
            "verification_status": verification_status,
            "recorded_at": recorded_at,
            "last_verified": recorded_at if verification_status == "VERIFIED" else None,
        }


def _required_text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string.")
    return value.strip()


def _optional_text(value: Any, field: str) -> str | None:
    if value is None:
        return None
    return _required_text(value, field)


def _normalize_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return "".join(character for character in value.casefold() if character.isalnum())


def _normalize_registration(value: Any) -> str:
    return _normalize_text(value)


def _normalize_website(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    parsed = urlsplit(value.strip() if "://" in value else f"https://{value.strip()}")
    host = parsed.hostname or ""
    return host.casefold().removeprefix("www.")


def _timestamp() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")
