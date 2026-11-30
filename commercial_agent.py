"""AG-04 commercial analysis over the existing WASITx evaluation architecture."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from agent_runtime import AgentRuntime, RuntimeAction
from data_access import DataAccessService
from data_store import DataStore
from evaluation_engine import EvaluationEngine
from guardian_runtime import GuardianRuntime
from human_gate_integration import (
    HumanGateIntegration,
    HumanGateStatus,
)
from matching_engine import MatchingEngine
from opportunity_pipeline import OpportunityPipeline
from orchestrator import (
    OrchestrationRequest,
    OrchestrationStatus,
    Orchestrator,
)
from party_registry import PartyRegistry


class CommercialAgent:
    """Read-only AG-04 analyst; evaluation persistence is always explicit."""

    agent_id = "AG-04"
    name = "WASITx Commercial"
    role = "Commercial Evaluation Agent"
    email_identity = "commercial@wasitx.com"
    autonomy_level = 1

    def __init__(self, data_store: DataStore) -> None:
        if not isinstance(data_store, DataStore):
            raise ValueError("data_store must be a DataStore instance.")
        self._data_store = data_store
        self._data_access = DataAccessService(data_store)
        self._runtime = AgentRuntime(self._data_access)
        self._orchestrator = Orchestrator(self._runtime)
        self._guardian = GuardianRuntime(data_store)
        self._human_gate = HumanGateIntegration(
            self._guardian,
            self._orchestrator,
            data_store,
        )
        self._matching_engine = MatchingEngine()
        self._evaluation_engine = EvaluationEngine()
        self._pipeline = OpportunityPipeline(
            PartyRegistry(data_store),
            evaluation_engine=self._evaluation_engine,
            data_store=data_store,
        )

    def evaluate(
        self,
        opportunity_id: str,
        party_id: str,
        *,
        assessment: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Read local evidence and return an unpersisted commercial analysis."""
        opportunity_id = _required_text(opportunity_id, "opportunity_id")
        party_id = _required_text(party_id, "party_id")
        if assessment is None:
            assessment_data: dict[str, Any] = {}
        elif isinstance(assessment, Mapping):
            assessment_data = deepcopy(dict(assessment))
        else:
            raise ValueError("assessment must be a mapping or None.")

        reads = (
            (
                "opportunity",
                RuntimeAction.GET_OPPORTUNITY,
                {"opportunity_id": opportunity_id},
            ),
            ("party", RuntimeAction.GET_PARTY, {"party_id": party_id}),
            (
                "verification",
                RuntimeAction.GET_VERIFICATION_CONTEXT,
                {"party_id": party_id, "opportunity_id": opportunity_id},
            ),
            (
                "party_history",
                RuntimeAction.GET_PARTY_HISTORY,
                {"party_id": party_id},
            ),
            (
                "previous_evaluations",
                RuntimeAction.GET_OPPORTUNITY_EVALUATIONS,
                {"opportunity_id": opportunity_id, "include_history": True},
            ),
        )
        contexts: dict[str, Any] = {}
        audit: list[dict[str, Any]] = []
        for name, action, input_data in reads:
            result = self._read(
                action,
                input_data,
                reason=(
                    "AG-04 commercial evaluation: read-only local evidence."
                ),
            )
            audit.append(result["audit"])
            if result["status"] != "COMPLETED":
                return _result(
                    status=result["status"],
                    opportunity_id=opportunity_id,
                    party_id=party_id,
                    reason=result["reason"],
                    read_audit=audit,
                    previous_evaluations=contexts.get(
                        "previous_evaluations", []
                    ),
                )
            contexts[name] = result["value"]

        opportunity_record = contexts["opportunity"]
        party_record = contexts["party"]
        verification_context = contexts["verification"]
        if opportunity_record is None or party_record is None:
            missing_entity = (
                "opportunity" if opportunity_record is None else "party"
            )
            return _result(
                status="NOT_FOUND",
                opportunity_id=opportunity_id,
                party_id=party_id,
                reason=f"The requested {missing_entity} was not found.",
                read_audit=audit,
                previous_evaluations=contexts["previous_evaluations"],
            )
        if not isinstance(opportunity_record, Mapping) or not isinstance(
            party_record, Mapping
        ):
            return _result(
                status="ERROR",
                opportunity_id=opportunity_id,
                party_id=party_id,
                reason="Data Access returned an invalid entity record.",
                read_audit=audit,
                previous_evaluations=contexts["previous_evaluations"],
            )

        opportunity_data = opportunity_record.get("data")
        party_data = party_record.get("data")
        if not isinstance(opportunity_data, Mapping) or not isinstance(
            party_data, Mapping
        ):
            return _result(
                status="ERROR",
                opportunity_id=opportunity_id,
                party_id=party_id,
                reason="Persisted entity data must be mappings.",
                read_audit=audit,
                previous_evaluations=contexts["previous_evaluations"],
            )
        if opportunity_record.get("status") not in {
            "QUALIFIED",
            "OPPORTUNITY REVIEW",
        }:
            return _result(
                status="HOLD",
                opportunity_id=opportunity_id,
                party_id=party_id,
                reason="Commercial evaluation requires a qualified opportunity.",
                read_audit=audit,
                previous_evaluations=contexts["previous_evaluations"],
            )
        if party_data.get("party_type") != "SUPPLIER":
            return _result(
                status="HOLD",
                opportunity_id=opportunity_id,
                party_id=party_id,
                reason="Commercial supplier evaluation requires a supplier party.",
                read_audit=audit,
                previous_evaluations=contexts["previous_evaluations"],
            )

        try:
            known = opportunity_data.get("known", {})
            if not isinstance(known, Mapping):
                raise ValueError("Opportunity known requirements must be a mapping.")
            supplier, evidence_statuses = _supplier_view(
                party_data,
                verification_context,
                party_id,
            )
            matching = None
            if known:
                match_results = self._matching_engine.match(
                    {"id": opportunity_id, "known": deepcopy(dict(known))},
                    [supplier],
                )
                matching = match_results[0]
            else:
                match_results = []
            candidate = {
                "supplier_id": party_id,
                "supplier_name": party_data.get("legal_name", party_id),
                "fit_score": matching["fit_score"] if matching else None,
                "confidence": matching["confidence"] if matching else None,
            }
            normalized_assessment = _normalize_assessment(
                party_id,
                assessment_data,
                evidence_statuses,
            )
            evaluated = self._evaluation_engine.evaluate(
                [candidate],
                [normalized_assessment],
            )[0]
        except (TypeError, ValueError, KeyError) as exc:
            return _result(
                status="ERROR",
                opportunity_id=opportunity_id,
                party_id=party_id,
                reason=f"Commercial evaluation failed: {type(exc).__name__}: {exc}",
                read_audit=audit,
                previous_evaluations=contexts["previous_evaluations"],
            )

        missing_information = _missing_information(
            party_data,
            verification_context,
            known,
        )
        unassessed_criteria = [
            criterion
            for criterion in evaluated["unassessed_criteria"]
            if criterion != "success_probability"
        ]
        risk_factors = _risk_factors(
            party_data,
            evidence_statuses,
            missing_information,
            normalized_assessment["risk_factors"],
        )
        criterion_assessments = deepcopy(evaluated["criterion_assessments"])
        recommendation = _recommendation(
            evaluated,
            self._evaluation_engine._rules,
            missing_information,
            evidence_statuses,
            criterion_assessments,
            unassessed_criteria,
        )
        positive_factors = [
            f"{criterion} scored {details['score']}/100."
            for criterion, details in criterion_assessments.items()
            if details["score"] >= 75
        ]
        negative_factors = [
            f"{criterion} scored {details['score']}/100."
            for criterion, details in criterion_assessments.items()
            if details["score"] < 50
        ]
        uncertainties = [
            f"{criterion} is {details['verification_status'].lower()}."
            for criterion, details in criterion_assessments.items()
            if details["verification_status"] != "VERIFIED"
        ]
        uncertainties.extend(missing_information)
        uncertainties.extend(
            f"No score assessment is available for {criterion}."
            for criterion in evaluated["unassessed_criteria"]
        )
        uncertainties.extend(
            f"{field} has {status.lower()} verification evidence."
            for field, status in sorted(evidence_statuses.items())
            if status in {"CONFLICTING", "UNVERIFIED", "REPORTED"}
        )
        reasons = deepcopy(evaluated["reasons"])
        reasons.extend(
            f"Commercial information missing: {item}"
            for item in missing_information
        )
        return {
            "status": "COMPLETED",
            "opportunity_id": opportunity_id,
            "party_id": party_id,
            "fit_score": evaluated["fit_score"],
            "confidence": evaluated["confidence"],
            "commercial_value": evaluated["commercial_value_score"],
            "commercial_data_confidence": evaluated[
                "commercial_data_confidence"
            ],
            "risk_score": evaluated["risk_score"],
            "risk_level": evaluated["risk_level"],
            "overall_score": evaluated["overall_score"],
            "criterion_assessments": criterion_assessments,
            "unassessed_criteria": deepcopy(unassessed_criteria),
            "recommendation": recommendation,
            "recommendation_is_final_decision": False,
            "human_final_decision": None,
            "success_probability": None,
            "success_probability_reason": (
                "Insufficient objective evidence; no probability model is "
                "defined in the existing evaluation architecture."
            ),
            "positive_factors": positive_factors,
            "negative_factors": negative_factors,
            "uncertainties": uncertainties,
            "missing_information": missing_information,
            "risk_factors": risk_factors,
            "reasons": reasons,
            "matching": deepcopy(matching),
            "verification_statuses": deepcopy(evidence_statuses),
            "confidence_basis": {
                "fit_and_confidence": deepcopy(
                    matching.get("reasons", []) if matching else []
                ),
                "commercial_data_confidence": (
                    "Calculated by the existing EvaluationEngine from "
                    "verified scored criteria."
                ),
                "recency": (
                    "Evidence timestamps are preserved in provenance; the "
                    "existing evaluation rules define no recency scoring."
                ),
            },
            "provenance": {
                "party_source": party_record.get("source"),
                "opportunity_source": opportunity_record.get("source"),
                "claim_sources": _claim_sources(verification_context),
                "claim_timestamps": _claim_timestamps(verification_context),
            },
            "previous_evaluations": deepcopy(contexts["previous_evaluations"]),
            "read_audit": deepcopy(audit),
            "persisted": False,
            "evaluation_record": None,
            "input_context": {
                "opportunity": deepcopy(dict(opportunity_data)),
                "party": deepcopy(dict(party_data)),
                "verification": deepcopy(verification_context),
                "assessment": deepcopy(assessment_data),
            },
        }

    def persist_evaluation(self, result: Mapping[str, Any]) -> dict[str, Any]:
        """Explicitly append a completed evaluation through OpportunityPipeline."""
        if not isinstance(result, Mapping):
            raise ValueError("result must be a mapping.")
        if result.get("status") != "COMPLETED":
            raise ValueError("Only a completed evaluation can be persisted.")
        if result.get("persisted") is True:
            raise ValueError("An evaluation result cannot be persisted twice.")
        opportunity_id = _required_text(
            result.get("opportunity_id"),
            "opportunity_id",
        )
        party_id = _required_text(result.get("party_id"), "party_id")
        evaluation_candidate = {
            "party_id": party_id,
            "fit_score": result.get("fit_score"),
            "confidence": result.get("confidence"),
            "commercial_value": result.get("commercial_value"),
            "risk_score": result.get("risk_score"),
            "overall_score": result.get("overall_score"),
        }
        input_context = {
            "agent_id": self.agent_id,
            "recommendation": result.get("recommendation"),
            "provenance": deepcopy(result.get("provenance", {})),
            "criterion_assessments": deepcopy(
                result.get("criterion_assessments", {})
            ),
            "input_context": deepcopy(result.get("input_context", {})),
            "success_probability": None,
        }
        return self._pipeline.persist_evaluation(
            opportunity_id,
            evaluation_candidate,
            input_context,
        )

    def _read(
        self,
        action: RuntimeAction,
        input_data: Mapping[str, Any],
        *,
        reason: str,
    ) -> dict[str, Any]:
        request = OrchestrationRequest(
            agent_id=self.agent_id,
            operation=action,
            input_data=deepcopy(dict(input_data)),
            reason=reason,
        )
        try:
            gate = self._human_gate.submit(request, reason=reason)
        except Exception as exc:
            return {
                "status": "ERROR",
                "value": None,
                "reason": f"Governed read failed: {type(exc).__name__}: {exc}",
                "audit": {"action": action.value, "error": str(exc)},
            }
        orchestration = gate.orchestration_result
        if gate.status is HumanGateStatus.PENDING:
            status = "PENDING"
            value = None
        elif gate.status is HumanGateStatus.FINAL_BLOCKED:
            status = "BLOCKED"
            value = None
        elif orchestration is None:
            status = "ERROR"
            value = None
        elif orchestration.status is OrchestrationStatus.COMPLETED:
            status = "COMPLETED"
            value = deepcopy(orchestration.result)
        elif orchestration.status in {
            OrchestrationStatus.FAILED,
            OrchestrationStatus.INVALID_REQUEST,
        }:
            status = "ERROR"
            value = None
        else:
            status = "BLOCKED"
            value = None
        return {
            "status": status,
            "value": value,
            "reason": gate.reason,
            "audit": {
                "action": action.value,
                "guardian_decision": gate.guardian_decision.decision.value,
                "human_gate_status": gate.status.value,
                "orchestration_status": (
                    orchestration.status.value if orchestration else None
                ),
                "runtime_authorization": (
                    orchestration.authorization if orchestration else None
                ),
            },
        }


def _supplier_view(
    party_data: Mapping[str, Any],
    verification_context: Any,
    party_id: str,
) -> tuple[dict[str, Any], dict[str, str]]:
    identity = {
        "product": "products",
        "country": "country",
        "moq": "moq",
        "export_capable": "export_capable",
        "target_markets": "export_markets",
        "availability": "availability",
        "commercial_terms": "commercial_terms",
    }
    statuses = party_data.get("verification_status", {})
    if not isinstance(statuses, Mapping):
        statuses = {}
    event_statuses: dict[str, str] = {}
    events = (
        verification_context.get("events", [])
        if isinstance(verification_context, Mapping)
        else []
    )
    if isinstance(events, list):
        for record in events:
            event = record.get("data") if isinstance(record, Mapping) else None
            if not isinstance(event, Mapping):
                continue
            field = event.get("field")
            status = event.get("status")
            if isinstance(field, str) and isinstance(status, str):
                event_statuses[field] = status.upper()

    verified_fields: list[str] = []
    supplier: dict[str, Any] = {
        "id": party_id,
        "name": party_data.get("legal_name", party_data.get("party_id")),
    }
    result_statuses: dict[str, str] = dict(event_statuses)
    for matching_field, source_field in identity.items():
        value = party_data.get(source_field)
        if matching_field == "product" and isinstance(value, list):
            value = value[0] if value else None
        event_status = event_statuses.get(source_field)
        status = event_status or statuses.get(source_field)
        if not isinstance(status, str):
            status = "REPORTED" if value is not None else "UNVERIFIED"
        status = status.upper()
        result_statuses[source_field] = status
        if status in {"CONFLICTING", "SUPERSEDED"} or value is None:
            continue
        supplier[matching_field] = deepcopy(value)
        if status == "VERIFIED":
            verified_fields.append(matching_field)
    supplier["verified_fields"] = verified_fields
    return supplier, result_statuses


def _normalize_assessment(
    party_id: str,
    assessment: Mapping[str, Any],
    evidence_statuses: Mapping[str, str],
) -> dict[str, Any]:
    if "supplier_id" in assessment and assessment["supplier_id"] != party_id:
        raise ValueError("assessment supplier_id does not match party_id.")
    scores = assessment.get("commercial_scores", {})
    if not isinstance(scores, Mapping):
        raise ValueError("commercial_scores must be a mapping.")
    normalized: dict[str, Any] = {}
    aliases = {
        "moq": "moq",
        "availability": "availability",
        "export_capability": "export_capable",
        "payment_terms": "commercial_terms",
        "lead_time": "lead_time",
        "product": "products",
    }
    for criterion, raw in scores.items():
        if not isinstance(criterion, str):
            raise ValueError("Commercial criterion names must be strings.")
        if criterion == "success_probability":
            raise ValueError(
                "success_probability cannot be scored without a documented "
                "objective probability model."
            )
        status = None
        if isinstance(raw, Mapping):
            status = raw.get("verification_status")
        evidence_field = aliases.get(criterion, criterion)
        evidence_status = evidence_statuses.get(evidence_field)
        if evidence_status in {"CONFLICTING", "SUPERSEDED"}:
            status = evidence_status
        if isinstance(raw, Mapping):
            score_data = deepcopy(dict(raw))
            if status is not None:
                score_data["verification_status"] = status
            normalized[criterion] = score_data
        else:
            normalized[criterion] = {
                "score": raw,
                "verification_status": status or "REPORTED",
            }
    risk_factors = assessment.get("risk_factors", [])
    risk_score = assessment.get("risk_score")
    if not isinstance(risk_factors, list) or any(
        not isinstance(item, str) for item in risk_factors
    ):
        raise ValueError("risk_factors must be a list of strings.")
    return {
        "supplier_id": party_id,
        "commercial_scores": normalized,
        "risk_score": risk_score,
        "risk_factors": deepcopy(risk_factors),
    }


def _missing_information(
    party_data: Mapping[str, Any],
    verification_context: Any,
    known: Mapping[str, Any],
) -> list[str]:
    fields = {
        "price": ("price",),
        "MOQ": ("moq",),
        "availability": ("availability",),
        "payment terms": ("payment_terms", "commercial_terms"),
        "lead time": ("lead_time",),
        "product specifications": ("product_specifications", "specifications"),
        "export capability": ("export_capable",),
        "documentation": ("documentation", "documents", "certificates"),
        "destination": ("destination",),
        "quantity": ("quantity",),
        "quality indicators": ("quality", "quality_indicators"),
        "supplier reliability": ("reliability", "historical_trust"),
        "supplier reputation": ("reputation",),
    }
    claims: list[Mapping[str, Any]] = []
    if isinstance(verification_context, Mapping):
        records = verification_context.get("claims", [])
        if isinstance(records, list):
            claims.extend(
                data
                for record in records
                if isinstance(record, Mapping)
                and isinstance((data := record.get("data")), Mapping)
            )
    missing: list[str] = []
    for label, names in fields.items():
        if label == "payment terms":
            terms = party_data.get("commercial_terms")
            present = party_data.get("payment_terms") is not None or (
                isinstance(terms, Mapping)
                and terms.get("payment_terms") is not None
            )
        else:
            present = any(party_data.get(name) is not None for name in names)
        if label == "destination":
            present = present or known.get("destination") is not None
        elif label == "quantity":
            present = present or known.get("quantity") is not None
        elif label == "product specifications":
            present = present or any(
                known.get(name) is not None
                for name in ("product_specifications", "specifications")
            )
        present = present or any(
            claim.get("field") in names and claim.get("value") is not None
            for claim in claims
        )
        if not present:
            missing.append(f"missing {label}")
    return missing


def _risk_factors(
    party_data: Mapping[str, Any],
    statuses: Mapping[str, str],
    missing: list[str],
    supplied_factors: list[str],
) -> list[str]:
    factors = list(supplied_factors)
    for value in (party_data.get("risks"), party_data.get("incidents")):
        if isinstance(value, str):
            factors.append(value)
        elif isinstance(value, list):
            factors.extend(str(item) for item in value)
    for field, status in sorted(statuses.items()):
        if status == "CONFLICTING":
            factors.append(f"Conflicting evidence for {field}.")
        elif status == "UNVERIFIED":
            factors.append(f"Unverified evidence for {field}.")
    factors.extend(missing)
    return list(dict.fromkeys(factors))


def _recommendation(
    evaluation: Mapping[str, Any],
    rules: Mapping[str, Any],
    missing_information: list[str],
    evidence_statuses: Mapping[str, str],
    criterion_assessments: Mapping[str, Mapping[str, Any]],
    unassessed_criteria: list[str],
) -> str:
    score = evaluation.get("overall_score")
    if score is None:
        return "REVIEW"
    risk_level = evaluation.get("risk_level")
    if risk_level == "HIGH":
        return "UNFAVORABLE"
    if missing_information:
        return "REVIEW"
    if unassessed_criteria:
        return "REVIEW"
    if evaluation.get("confidence") is None or any(
        status in {"CONFLICTING", "UNVERIFIED"}
        for status in evidence_statuses.values()
    ):
        return "REVIEW"
    if any(
        details.get("verification_status") in {"CONFLICTING", "UNVERIFIED"}
        for details in criterion_assessments.values()
    ):
        return "REVIEW"
    thresholds = rules["recommendation_thresholds"]
    if score < thresholds["candidate"]:
        return "UNFAVORABLE"
    if (
        score < thresholds["strong_candidate"]
        or evaluation.get("commercial_data_confidence") != 100
    ):
        return "CAUTION"
    return "FAVORABLE"


def _claim_sources(verification_context: Any) -> list[str]:
    sources: set[str] = set()
    if isinstance(verification_context, Mapping):
        claims = verification_context.get("claims", [])
        if isinstance(claims, list):
            for record in claims:
                data = record.get("data") if isinstance(record, Mapping) else None
                source = data.get("source") if isinstance(data, Mapping) else None
                if isinstance(source, str):
                    sources.add(source)
    return sorted(sources)


def _claim_timestamps(verification_context: Any) -> list[str]:
    timestamps: set[str] = set()
    if isinstance(verification_context, Mapping):
        claims = verification_context.get("claims", [])
        if isinstance(claims, list):
            for record in claims:
                data = record.get("data") if isinstance(record, Mapping) else None
                timestamp = (
                    data.get("recorded_at")
                    if isinstance(data, Mapping)
                    else None
                )
                if isinstance(timestamp, str):
                    timestamps.add(timestamp)
    return sorted(timestamps)


def _result(
    *,
    status: str,
    opportunity_id: str,
    party_id: str,
    reason: str,
    read_audit: list[dict[str, Any]],
    previous_evaluations: Any = None,
) -> dict[str, Any]:
    return {
        "status": status,
        "opportunity_id": opportunity_id,
        "party_id": party_id,
        "reason": reason,
        "read_audit": deepcopy(read_audit),
        "previous_evaluations": deepcopy(previous_evaluations or []),
        "persisted": False,
        "evaluation_record": None,
        "recommendation_is_final_decision": False,
        "human_final_decision": None,
    }


def _required_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string.")
    return value.strip()
