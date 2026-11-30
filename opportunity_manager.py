"""
WASITx Brain - Opportunity Manager v0.1

Manages the lifecycle and state transitions of WASITx opportunities.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from typing import Any

from data_store import DataStore


VALID_STATUSES = [
    "NEW",
    "UNDERSTANDING",
    "INCOMPLETE",
    "QUALIFIED",
    "OPPORTUNITY REVIEW",
    "SEARCHING",
    "MATCHING",
    "VERIFYING",
    "EVALUATED",
    "CONTACTING",
    "AGREEMENT PENDING",
    "AGREEMENT CONFIRMED",
    "DISCLOSURE APPROVAL",
    "INTRODUCED",
    "OFFER / NEGOTIATION",
    "DEAL AGREED",
    "COMMISSION DUE",
    "COMPLETED",
    "LOST / FAILED",
    "LEARNING",
]


ALLOWED_TRANSITIONS = {
    "NEW": {"UNDERSTANDING", "LOST / FAILED"},
    "UNDERSTANDING": {"INCOMPLETE", "QUALIFIED", "LOST / FAILED"},
    "INCOMPLETE": {"UNDERSTANDING", "QUALIFIED", "LOST / FAILED"},
    "QUALIFIED": {"OPPORTUNITY REVIEW", "LOST / FAILED"},
    "OPPORTUNITY REVIEW": {"SEARCHING", "LOST / FAILED"},
    "SEARCHING": {"MATCHING", "LOST / FAILED"},
    "MATCHING": {"VERIFYING", "SEARCHING", "LOST / FAILED"},
    "VERIFYING": {"EVALUATED", "MATCHING", "LOST / FAILED"},
    "EVALUATED": {"CONTACTING", "SEARCHING", "LOST / FAILED"},
    "CONTACTING": {"AGREEMENT PENDING", "LOST / FAILED"},
    "AGREEMENT PENDING": {"AGREEMENT CONFIRMED", "LOST / FAILED"},
    "AGREEMENT CONFIRMED": {"DISCLOSURE APPROVAL"},
    "DISCLOSURE APPROVAL": {"INTRODUCED", "AGREEMENT CONFIRMED"},
    "INTRODUCED": {"OFFER / NEGOTIATION", "LOST / FAILED"},
    "OFFER / NEGOTIATION": {"DEAL AGREED", "LOST / FAILED"},
    "DEAL AGREED": {"COMMISSION DUE"},
    "COMMISSION DUE": {"COMPLETED", "LOST / FAILED"},
    "COMPLETED": {"LEARNING"},
    "LOST / FAILED": {"LEARNING"},
    "LEARNING": set(),
}


class OpportunityManager:
    """Create and manage WASITx opportunity lifecycle.

    Supplying a DataStore enables durable persistence. Without one, behavior
    remains in-memory as before.
    """

    def __init__(self, data_store: DataStore | None = None) -> None:
        if data_store is not None and not isinstance(data_store, DataStore):
            raise ValueError("data_store must be a DataStore instance or None.")
        self._data_store = data_store
        self.opportunities: dict[str, dict[str, Any]] = {}
        self._refresh_from_store()

    def create_opportunity(
        self,
        opportunity_id: str,
        opportunity_type: str,
        title: str,
    ) -> dict[str, Any]:
        """Create a new opportunity in NEW status."""
        self._refresh_from_store()

        if not opportunity_id.strip():
            raise ValueError("opportunity_id is required.")

        if not opportunity_type.strip():
            raise ValueError("opportunity_type is required.")

        if not title.strip():
            raise ValueError("title is required.")

        if opportunity_id in self.opportunities:
            raise ValueError(
                f"Opportunity '{opportunity_id}' already exists."
            )

        now = datetime.now().isoformat(timespec="seconds")

        opportunity = {
            "id": opportunity_id.strip(),
            "type": opportunity_type.strip(),
            "title": title.strip(),
            "status": "NEW",
            "created_at": now,
            "updated_at": now,
            "history": [
                {
                    "from": None,
                    "to": "NEW",
                    "timestamp": now,
                    "reason": "Opportunity created.",
                }
            ],
        }

        if self._data_store is not None:
            self._data_store.create_record(
                record_id=opportunity["id"],
                entity_type="opportunities",
                data=opportunity,
                status=opportunity["status"],
                source="Opportunity Manager",
            )
        self.opportunities[opportunity["id"]] = opportunity

        return opportunity

    def get_opportunity(self, opportunity_id: str) -> dict[str, Any]:
        """Return an existing opportunity."""
        self._refresh_from_store()

        if opportunity_id not in self.opportunities:
            raise KeyError(
                f"Opportunity '{opportunity_id}' does not exist."
            )

        return self.opportunities[opportunity_id]

    def transition(
        self,
        opportunity_id: str,
        new_status: str,
        reason: str,
    ) -> dict[str, Any]:
        """Move an opportunity to an allowed next status."""

        opportunity = self.get_opportunity(opportunity_id)

        if new_status not in VALID_STATUSES:
            raise ValueError(
                f"Invalid opportunity status: '{new_status}'."
            )

        current_status = opportunity["status"]

        allowed = ALLOWED_TRANSITIONS.get(current_status, set())

        if new_status not in allowed:
            raise ValueError(
                f"Invalid transition: {current_status} -> {new_status}."
            )

        if not reason.strip():
            raise ValueError("A reason is required for every transition.")

        now = datetime.now().isoformat(timespec="seconds")
        updated_opportunity = deepcopy(opportunity)
        updated_opportunity["status"] = new_status
        updated_opportunity["updated_at"] = now
        updated_opportunity["history"].append(
            {
                "from": current_status,
                "to": new_status,
                "timestamp": now,
                "reason": reason.strip(),
            }
        )

        if self._data_store is not None:
            self._data_store.update_record(
                opportunity["id"],
                data=updated_opportunity,
                status=new_status,
                source="Opportunity Manager",
            )
        opportunity.clear()
        opportunity.update(updated_opportunity)
        return opportunity

    def get_history(self, opportunity_id: str) -> list[dict[str, Any]]:
        """Return the complete status history."""

        opportunity = self.get_opportunity(opportunity_id)

        return deepcopy(opportunity["history"])

    def close(self) -> None:
        """Close the configured persistence layer, if present."""
        if self._data_store is not None:
            self._data_store.close()

    def _refresh_from_store(self) -> None:
        if self._data_store is None:
            return

        records = self._data_store.list_records(entity_type="opportunities")
        opportunities: dict[str, dict[str, Any]] = {}
        for record in records:
            opportunity_id = record["record_id"]
            opportunity = record["data"]
            if (
                not isinstance(opportunity, dict)
                or opportunity.get("id") != opportunity_id
                or opportunity.get("status") != record["status"]
            ):
                raise ValueError(
                    f"Persisted opportunity record {opportunity_id!r} is malformed."
                )
            opportunities[opportunity_id] = opportunity
        self.opportunities = opportunities