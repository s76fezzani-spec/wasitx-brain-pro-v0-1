"""Read-only application-level retrieval services for WASITx data."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from data_store import DataStore


_SEARCH_FILTERS = frozenset(
    {
        "party_id",
        "opportunity_id",
        "legal_name",
        "country",
        "party_type",
        "website",
        "product",
        "category",
        "market",
        "export_capability",
        "status",
        "destination",
        "source_market",
        "quantity",
        "title",
        "type",
    }
)
_FILTER_KEY_ALIASES = {
    "party_id": {"party_id", "record_id"},
    "opportunity_id": {"opportunity_id", "record_id", "id"},
    "legal_name": {"legal_name"},
    "country": {"country"},
    "party_type": {"party_type"},
    "website": {"website"},
    "product": {"product", "products"},
    "category": {"category", "categories"},
    "market": {
        "market",
        "markets",
        "export_market",
        "export_markets",
        "destination",
        "source_market",
    },
    "export_capability": {"export_capability", "export_capable"},
    "status": {"status"},
    "destination": {"destination"},
    "source_market": {"source_market"},
    "quantity": {"quantity"},
    "title": {"title"},
    "type": {"type"},
}


class DataAccessService:
    """Retrieve current entity records and their persisted history."""

    def __init__(self, data_store: DataStore) -> None:
        if not isinstance(data_store, DataStore):
            raise ValueError("data_store must be a DataStore instance.")
        self._data_store = data_store

    @property
    def data_store(self) -> DataStore:
        """Return the DataStore used by this read-only access service."""
        return self._data_store

    def get_party(
        self,
        party_id: str,
        *,
        include_history: bool = False,
    ) -> dict[str, Any] | None:
        return self._get_entity(
            "party",
            party_id,
            include_history=include_history,
        )

    def find_parties(
        self,
        *,
        status: str | None = None,
        party_id: str | None = None,
        include_history: bool = False,
    ) -> list[dict[str, Any]]:
        return self._find_entities(
            "party",
            status=status,
            party_id=party_id,
            include_history=include_history,
        )

    def get_opportunity(
        self,
        opportunity_id: str,
        *,
        include_history: bool = False,
    ) -> dict[str, Any] | None:
        return self._get_entity(
            "opportunity",
            opportunity_id,
            include_history=include_history,
        )

    def find_opportunities(
        self,
        *,
        status: str | None = None,
        opportunity_id: str | None = None,
        include_history: bool = False,
    ) -> list[dict[str, Any]]:
        return self._find_entities(
            "opportunity",
            status=status,
            opportunity_id=opportunity_id,
            include_history=include_history,
        )

    def get_verification_context(
        self,
        party_id: str,
        *,
        opportunity_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Read one party and its append-only verification claims and events."""
        party = self.get_party(party_id)
        if party is None:
            return None
        claims = self._data_store.query_records(entity_type="verification_claims")
        events = self._data_store.query_records(entity_type="verification_events")
        matching_claims = [
            record
            for record in claims
            if record["data"].get("party_id") == party_id
            and (
                opportunity_id is None
                or record["data"].get("opportunity_id") is None
                or record["data"].get("opportunity_id") == opportunity_id
            )
        ]
        matching_events = [
            record
            for record in events
            if record["data"].get("party_id") == party_id
            and (
                opportunity_id is None
                or record["data"].get("opportunity_id") is None
                or record["data"].get("opportunity_id") == opportunity_id
            )
        ]
        return deepcopy(
            {
                "party": party,
                "claims": matching_claims,
                "events": matching_events,
            }
        )

    def search_internal(
        self,
        query: str,
        *,
        entity_type: str = "all",
        filters: Mapping[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Search current local Party and Opportunity records without writes."""
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string.")
        if not isinstance(entity_type, str) or entity_type not in {
            "all",
            "party",
            "opportunity",
        }:
            raise ValueError("entity_type must be all, party, or opportunity.")
        if filters is None:
            filters = {}
        if not isinstance(filters, Mapping):
            raise ValueError("filters must be a mapping.")
        unsupported = set(filters) - _SEARCH_FILTERS
        if unsupported:
            raise ValueError(
                "Unsupported search filters: "
                f"{', '.join(sorted(str(key) for key in unsupported))}."
            )

        entity_types = {
            "all": {"parties", "opportunities"},
            "party": {"parties"},
            "opportunity": {"opportunities"},
        }[entity_type]
        query_text = query.strip().casefold()
        results: list[dict[str, Any]] = []
        for record in self._data_store.query_records():
            stored_type = record["entity_type"]
            if stored_type not in entity_types:
                continue
            flattened = _flatten_record(record)
            matched_fields = {
                field
                for field, values in flattened.items()
                if any(query_text in _searchable_text(value) for value in values)
            }
            if not matched_fields:
                continue
            filter_fields = _match_filters(stored_type, record, filters)
            if filter_fields is None:
                continue
            matched_fields.update(filter_fields)
            results.append(
                {
                    "entity_type": (
                        "party" if stored_type == "parties" else "opportunity"
                    ),
                    "record_id": record["record_id"],
                    "matched_fields": sorted(matched_fields),
                    "source": record["source"],
                    "status": record["status"],
                    "created_at": record["created_at"],
                    "updated_at": record["updated_at"],
                }
            )
        return deepcopy(results)

    def get_evaluation(
        self,
        evaluation_id: str,
        *,
        include_history: bool = False,
    ) -> dict[str, Any] | None:
        return self._get_entity(
            "evaluation",
            evaluation_id,
            include_history=include_history,
        )

    def find_evaluations(
        self,
        *,
        status: str | None = None,
        party_id: str | None = None,
        opportunity_id: str | None = None,
        include_history: bool = False,
    ) -> list[dict[str, Any]]:
        return self._find_entities(
            "evaluation",
            status=status,
            party_id=party_id,
            opportunity_id=opportunity_id,
            include_history=include_history,
        )

    def get_party_evaluations(
        self,
        party_id: str,
        *,
        include_history: bool = False,
    ) -> list[dict[str, Any]]:
        return self.find_evaluations(
            party_id=party_id,
            include_history=include_history,
        )

    def get_opportunity_evaluations(
        self,
        opportunity_id: str,
        *,
        include_history: bool = False,
    ) -> list[dict[str, Any]]:
        return self.find_evaluations(
            opportunity_id=opportunity_id,
            include_history=include_history,
        )

    def find_communications(
        self,
        *,
        party_id: str | None = None,
        opportunity_id: str | None = None,
        include_history: bool = False,
    ) -> list[dict[str, Any]]:
        """Read persisted communication drafts/events without modifying them."""
        if party_id is None and opportunity_id is None:
            raise ValueError("party_id or opportunity_id is required.")
        return self._find_entities(
            "communication",
            party_id=party_id,
            opportunity_id=opportunity_id,
            include_history=include_history,
        )

    def get_party_history(self, party_id: str) -> list[dict[str, Any]]:
        return self._get_history("party", party_id)

    def get_opportunity_history(
        self,
        opportunity_id: str,
    ) -> list[dict[str, Any]]:
        return self._get_history("opportunity", opportunity_id)

    def get_evaluation_history(self, evaluation_id: str) -> list[dict[str, Any]]:
        return self._get_history("evaluation", evaluation_id)

    def _get_entity(
        self,
        entity_type: str,
        record_id: str,
        *,
        include_history: bool,
    ) -> dict[str, Any] | None:
        records = self._data_store.query_records(
            entity_type=entity_type,
            include_history=include_history,
        )
        for record in records:
            if record["record_id"] == record_id:
                return deepcopy(record)
        return None

    def _find_entities(
        self,
        entity_type: str,
        *,
        status: str | None = None,
        party_id: str | None = None,
        opportunity_id: str | None = None,
        include_history: bool = False,
    ) -> list[dict[str, Any]]:
        records = self._data_store.query_records(
            entity_type=entity_type,
            status=status,
            party_id=party_id,
            opportunity_id=opportunity_id,
            include_history=include_history,
        )
        return deepcopy(records)

    def _get_history(
        self,
        entity_type: str,
        record_id: str,
    ) -> list[dict[str, Any]]:
        record = self._get_entity(
            entity_type,
            record_id,
            include_history=True,
        )
        if record is None:
            return []
        history = record.get("history", [])
        if not isinstance(history, list):
            raise ValueError(
                f"Persisted history for {record_id!r} must be a list."
            )
        return deepcopy(history)


def _flatten_record(record: Mapping[str, Any]) -> dict[str, list[Any]]:
    fields: dict[str, list[Any]] = {}
    for key in ("record_id", "status"):
        value = record.get(key)
        if value is not None:
            fields[key] = [value]
    _flatten_value(record.get("data", {}), "data", fields)
    return fields


def _flatten_value(
    value: Any,
    path: str,
    fields: dict[str, list[Any]],
) -> None:
    if isinstance(value, Mapping):
        for key, nested in value.items():
            _flatten_value(nested, f"{path}.{key}", fields)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for nested in value:
            _flatten_value(nested, f"{path}[]", fields)
    elif value is not None and isinstance(value, (str, int, float, bool)):
        fields.setdefault(path, []).append(value)


def _searchable_text(value: Any) -> str:
    if isinstance(value, bool):
        return str(value).casefold()
    if isinstance(value, (str, int, float)):
        return str(value).casefold()
    return ""


def _match_filters(
    stored_type: str,
    record: Mapping[str, Any],
    filters: Mapping[str, Any],
) -> set[str] | None:
    flattened = _flatten_record(record)
    matched_fields: set[str] = set()
    for filter_name, expected in filters.items():
        normalized_name = str(filter_name).strip().casefold()
        if normalized_name not in _FILTER_KEY_ALIASES:
            return None
        if normalized_name == "party_id" and stored_type != "parties":
            return None
        if normalized_name == "opportunity_id" and stored_type != "opportunities":
            return None
        keys = _FILTER_KEY_ALIASES[normalized_name]
        matched = {
            path
            for path, values in flattened.items()
            if path.rsplit(".", 1)[-1].removesuffix("[]").casefold() in keys
            and any(_filter_values_equal(value, expected) for value in values)
        }
        if not matched:
            return None
        matched_fields.update(matched)
    return matched_fields


def _filter_values_equal(value: Any, expected: Any) -> bool:
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_filter_values_equal(item, expected) for item in value)
    if isinstance(expected, str) and isinstance(value, str):
        return value.strip().casefold() == expected.strip().casefold()
    return type(value) is type(expected) and value == expected
