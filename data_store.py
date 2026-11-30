"""Local SQLite persistence for versioned WASITx records."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from agent_foundation import ActivityRecord


class DataStore:
    """Persist records and immutable snapshots in a local SQLite database."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        if db_path is None:
            db_path = Path(__file__).resolve().parent / "data" / "wasitx_brain.db"
        self.db_path = Path(db_path).expanduser().resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(self.db_path, timeout=5)
        self._connection.row_factory = sqlite3.Row
        self._closed = False
        self._initialize_schema()

    def create_record(
        self,
        record_id: str,
        entity_type: str,
        data: Mapping[str, Any],
        status: str,
        source: str,
    ) -> dict[str, Any]:
        """Create a record and its initial version-history snapshot."""
        record_id = _required_text(record_id, "record_id")
        entity_type = _required_text(entity_type, "entity_type").lower()
        status = _required_text(status, "status")
        source = _required_text(source, "source")
        data_json = _serialize_data(data)
        now = _timestamp()

        with self._transaction() as connection:
            try:
                connection.execute(
                    """
                    INSERT INTO records (
                        record_id, entity_type, data_json, status, source,
                        created_at, updated_at, version
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 1)
                    """,
                    (
                        record_id,
                        entity_type,
                        data_json,
                        status,
                        source,
                        now,
                        now,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                if self.record_exists(record_id):
                    raise ValueError(
                        f"Record ID {record_id!r} already exists."
                    ) from exc
                raise

            self._insert_history(
                connection,
                record_id=record_id,
                entity_type=entity_type,
                data_json=data_json,
                status=status,
                source=source,
                created_at=now,
                updated_at=now,
                version=1,
            )

        return self.get_record(record_id)

    def get_record(self, record_id: str) -> dict[str, Any]:
        """Return a record with all saved version snapshots, or raise KeyError."""
        record_id = _required_text(record_id, "record_id")
        self._ensure_open()
        row = self._connection.execute(
            "SELECT * FROM records WHERE record_id = ?",
            (record_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"Record {record_id!r} does not exist.")
        return self._record_with_history(row)

    def update_record(
        self,
        record_id: str,
        *,
        data: Mapping[str, Any] | None = None,
        status: str | None = None,
        source: str | None = None,
    ) -> dict[str, Any]:
        """Apply a shallow data patch and append a complete historical version."""
        record_id = _required_text(record_id, "record_id")
        if data is not None and not isinstance(data, Mapping):
            raise ValueError("data must be a mapping or None.")
        if status is not None:
            status = _required_text(status, "status")
        if source is not None:
            source = _required_text(source, "source")

        with self._transaction() as connection:
            row = connection.execute(
                "SELECT * FROM records WHERE record_id = ?",
                (record_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Record {record_id!r} does not exist.")

            current_data = json.loads(row["data_json"])
            updated_data = {**current_data, **(dict(data) if data is not None else {})}
            data_json = _serialize_data(updated_data)
            updated_status = status if status is not None else row["status"]
            updated_source = source if source is not None else row["source"]
            version = row["version"] + 1
            updated_at = _timestamp_after(row["updated_at"])

            connection.execute(
                """
                UPDATE records
                SET data_json = ?, status = ?, source = ?,
                    updated_at = ?, version = ?
                WHERE record_id = ?
                """,
                (
                    data_json,
                    updated_status,
                    updated_source,
                    updated_at,
                    version,
                    record_id,
                ),
            )
            self._insert_history(
                connection,
                record_id=record_id,
                entity_type=row["entity_type"],
                data_json=data_json,
                status=updated_status,
                source=updated_source,
                created_at=row["created_at"],
                updated_at=updated_at,
                version=version,
            )

        return self.get_record(record_id)

    def compare_and_update_record(
        self,
        record_id: str,
        expected_version: int,
        expected_status: str,
        data: Mapping[str, Any],
        status: str,
        source: str = "DataStore compare-and-update",
    ) -> dict[str, Any] | None:
        """Atomically update a record only when its version and status match.

        Returns the updated snapshot on success and ``None`` when the expected
        version or status is stale. A stale attempt writes no history entry.
        """
        record_id = _required_text(record_id, "record_id")
        if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 1:
            raise ValueError("expected_version must be a positive integer.")
        expected_status = _required_text(expected_status, "expected_status")
        status = _required_text(status, "status")
        source = _required_text(source, "source")
        if not isinstance(data, Mapping):
            raise ValueError("data must be a mapping.")

        with self._transaction() as connection:
            row = connection.execute(
                "SELECT * FROM records WHERE record_id = ?", (record_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Record {record_id!r} does not exist.")
            if row["version"] != expected_version or row["status"] != expected_status:
                return None
            current_data = json.loads(row["data_json"])
            data_json = _serialize_data({**current_data, **dict(data)})
            updated_at = _timestamp_after(row["updated_at"])
            next_version = row["version"] + 1
            cursor = connection.execute(
                """UPDATE records SET data_json = ?, status = ?, source = ?,
                   updated_at = ?, version = ?
                   WHERE record_id = ? AND version = ? AND status = ?""",
                (data_json, status, source, updated_at, next_version,
                 record_id, expected_version, expected_status),
            )
            if cursor.rowcount != 1:
                return None
            self._insert_history(
                connection,
                record_id=record_id,
                entity_type=row["entity_type"],
                data_json=data_json,
                status=status,
                source=source,
                created_at=row["created_at"],
                updated_at=updated_at,
                version=next_version,
            )
        return self.get_record(record_id)

    def record_exists(self, record_id: str) -> bool:
        """Return whether a record ID exists in this store."""
        record_id = _required_text(record_id, "record_id")
        self._ensure_open()
        row = self._connection.execute(
            "SELECT 1 FROM records WHERE record_id = ?",
            (record_id,),
        ).fetchone()
        return row is not None

    def list_records(
        self,
        entity_type: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        """List records in stable creation order, optionally filtered."""
        self._ensure_open()
        clauses: list[str] = []
        parameters: list[str] = []
        if entity_type is not None:
            clauses.append("entity_type = ?")
            parameters.append(_required_text(entity_type, "entity_type").lower())
        if status is not None:
            clauses.append("status = ?")
            parameters.append(_required_text(status, "status"))
        where_clause = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._connection.execute(
            f"""
            SELECT * FROM records
            {where_clause}
            ORDER BY created_at, record_id
            """,
            parameters,
        ).fetchall()
        return [self._record_with_history(row) for row in rows]

    def query_records(
        self,
        entity_type: str | None = None,
        status: str | None = None,
        party_id: str | None = None,
        opportunity_id: str | None = None,
        include_history: bool = False,
    ) -> list[dict[str, Any]]:
        """Read current records matching filters, optionally including history.

        Results follow ``created_at`` then ``record_id`` ordering. The returned
        record fields always describe the current version. When requested,
        ``history`` contains separate version snapshots and is never merged
        into the current ``data``.
        """
        if not isinstance(include_history, bool):
            raise ValueError("include_history must be a boolean.")
        if party_id is not None:
            party_id = _required_text(party_id, "party_id")
        if opportunity_id is not None:
            opportunity_id = _required_text(opportunity_id, "opportunity_id")

        normalized_entity_type = _normalize_entity_type(entity_type)
        records = self.list_records(entity_type=normalized_entity_type, status=status)
        results: list[dict[str, Any]] = []
        for record in records:
            data = record["data"]
            if party_id is not None and not _record_references_id(
                record,
                party_id,
                {
                    "party_id",
                    "supplier_id",
                    "client_id",
                    "supplier_ids",
                    "party_ids",
                },
            ):
                continue
            if opportunity_id is not None and not _record_references_id(
                record,
                opportunity_id,
                {"opportunity_id", "opportunity_ids", "id"},
            ):
                continue
            result = deepcopy(record)
            if not include_history:
                result.pop("history", None)
            results.append(result)
        return results

    def create_activity(self, activity: ActivityRecord) -> ActivityRecord:
        """Append one immutable Agent activity record."""
        if not isinstance(activity, ActivityRecord):
            raise ValueError("activity must be an ActivityRecord instance.")
        activity_data = asdict(activity)
        activity_json = _serialize_data(activity_data)

        with self._transaction() as connection:
            try:
                connection.execute(
                    """
                    INSERT INTO activities (
                        activity_id, agent_id, action, timestamp,
                        opportunity_id, party_id, reason, authorization,
                        result, activity_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        activity.activity_id,
                        activity.agent_id,
                        activity.action,
                        activity.timestamp,
                        activity.opportunity_id,
                        activity.party_id,
                        activity.reason,
                        activity.authorization,
                        activity.result,
                        activity_json,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                row = connection.execute(
                    "SELECT 1 FROM activities WHERE activity_id = ?",
                    (activity.activity_id,),
                ).fetchone()
                if row is not None:
                    raise ValueError(
                        f"Activity ID {activity.activity_id!r} already exists."
                    ) from exc
                raise

        persisted_activity = self.get_activity(activity.activity_id)
        if persisted_activity is None:
            raise RuntimeError(
                f"Persisted activity {activity.activity_id!r} could not be read."
            )
        return persisted_activity

    def get_activity(self, activity_id: str) -> ActivityRecord | None:
        """Return an activity by ID, or None when it is not present."""
        activity_id = _required_text(activity_id, "activity_id")
        self._ensure_open()
        row = self._connection.execute(
            "SELECT activity_json FROM activities WHERE activity_id = ?",
            (activity_id,),
        ).fetchone()
        if row is None:
            return None
        return _activity_from_json(row["activity_json"])

    def list_activities(
        self,
        *,
        agent_id: str | None = None,
        opportunity_id: str | None = None,
    ) -> list[ActivityRecord]:
        """List activities in timestamp and ID order with optional filters."""
        self._ensure_open()
        clauses: list[str] = []
        parameters: list[str] = []
        if agent_id is not None:
            clauses.append("agent_id = ?")
            parameters.append(_required_text(agent_id, "agent_id"))
        if opportunity_id is not None:
            clauses.append("opportunity_id = ?")
            parameters.append(_required_text(opportunity_id, "opportunity_id"))
        where_clause = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._connection.execute(
            f"""
            SELECT activity_json FROM activities
            {where_clause}
            ORDER BY timestamp, activity_id
            """,
            parameters,
        ).fetchall()
        return [_activity_from_json(row["activity_json"]) for row in rows]

    def close(self) -> None:
        """Close the database connection; reopen with a new DataStore instance."""
        if not self._closed:
            self._connection.close()
            self._closed = True

    def __enter__(self) -> DataStore:
        self._ensure_open()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _initialize_schema(self) -> None:
        self._connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS records (
                record_id TEXT PRIMARY KEY,
                entity_type TEXT NOT NULL,
                data_json TEXT NOT NULL,
                status TEXT NOT NULL,
                source TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                version INTEGER NOT NULL CHECK (version >= 1)
            );

            CREATE INDEX IF NOT EXISTS records_entity_type_idx
                ON records (entity_type, created_at, record_id);
            CREATE INDEX IF NOT EXISTS records_status_idx
                ON records (status, created_at, record_id);

            CREATE TABLE IF NOT EXISTS record_history (
                record_id TEXT NOT NULL,
                version INTEGER NOT NULL CHECK (version >= 1),
                entity_type TEXT NOT NULL,
                data_json TEXT NOT NULL,
                status TEXT NOT NULL,
                source TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (record_id, version),
                FOREIGN KEY (record_id) REFERENCES records (record_id)
            );

            CREATE TABLE IF NOT EXISTS activities (
                activity_id TEXT PRIMARY KEY,
                agent_id TEXT NOT NULL,
                action TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                opportunity_id TEXT,
                party_id TEXT,
                reason TEXT NOT NULL,
                authorization TEXT NOT NULL,
                result TEXT NOT NULL,
                activity_json TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS activities_agent_order_idx
                ON activities (agent_id, timestamp, activity_id);
            CREATE INDEX IF NOT EXISTS activities_opportunity_order_idx
                ON activities (opportunity_id, timestamp, activity_id);
            """
        )

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        self._ensure_open()
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            yield self._connection
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise

    @staticmethod
    def _insert_history(
        connection: sqlite3.Connection,
        *,
        record_id: str,
        entity_type: str,
        data_json: str,
        status: str,
        source: str,
        created_at: str,
        updated_at: str,
        version: int,
    ) -> None:
        connection.execute(
            """
            INSERT INTO record_history (
                record_id, version, entity_type, data_json, status, source,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record_id,
                version,
                entity_type,
                data_json,
                status,
                source,
                created_at,
                updated_at,
            ),
        )

    def _record_with_history(self, row: sqlite3.Row) -> dict[str, Any]:
        history_rows = self._connection.execute(
            """
            SELECT * FROM record_history
            WHERE record_id = ?
            ORDER BY version
            """,
            (row["record_id"],),
        ).fetchall()
        return {
            "record_id": row["record_id"],
            "entity_type": row["entity_type"],
            "data": json.loads(row["data_json"]),
            "status": row["status"],
            "source": row["source"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "version": row["version"],
            "history": [
                {
                    "record_id": history["record_id"],
                    "entity_type": history["entity_type"],
                    "data": json.loads(history["data_json"]),
                    "status": history["status"],
                    "source": history["source"],
                    "created_at": history["created_at"],
                    "updated_at": history["updated_at"],
                    "version": history["version"],
                }
                for history in history_rows
            ],
        }

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("DataStore is closed.")


def _required_text(value: str, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string.")
    return value.strip()


def _serialize_data(data: Mapping[str, Any]) -> str:
    if not isinstance(data, Mapping):
        raise ValueError("data must be a mapping.")
    try:
        return json.dumps(
            dict(data),
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("data must contain JSON-serializable values.") from exc


def _activity_from_json(activity_json: str) -> ActivityRecord:
    activity_data = json.loads(activity_json)
    if not isinstance(activity_data, dict):
        raise ValueError("Persisted activity data must be a JSON object.")
    return ActivityRecord(**activity_data)


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace(
        "+00:00",
        "Z",
    )


def _timestamp_after(previous: str) -> str:
    now = _timestamp()
    if now > previous:
        return now
    previous_datetime = datetime.fromisoformat(previous.replace("Z", "+00:00"))
    return (previous_datetime + timedelta(microseconds=1)).isoformat(
        timespec="microseconds"
    ).replace("+00:00", "Z")


def _normalize_entity_type(entity_type: str | None) -> str | None:
    if entity_type is None:
        return None
    normalized = _required_text(entity_type, "entity_type").lower()
    aliases = {
        "party": "parties",
        "parties": "parties",
        "opportunity": "opportunities",
        "opportunities": "opportunities",
    }
    return aliases.get(normalized, normalized)


def _record_references_id(
    record: Mapping[str, Any],
    requested_id: str,
    reference_keys: set[str],
) -> bool:
    if record.get("record_id") == requested_id:
        return True

    def contains_reference(value: Any) -> bool:
        if isinstance(value, Mapping):
            return any(
                (
                    key in reference_keys
                    and (
                        child == requested_id
                        or (
                            isinstance(child, list)
                            and requested_id in child
                        )
                    )
                )
                or contains_reference(child)
                for key, child in value.items()
            )
        if isinstance(value, list):
            return any(contains_reference(child) for child in value)
        return False

    return contains_reference(record.get("data", {}))
