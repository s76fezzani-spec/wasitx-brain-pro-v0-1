"""AG-05 deterministic, local communication-draft preparation."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from agent_foundation import (
    ActivityRecord,
    Permission,
    create_activity_record,
)
from agent_runtime import AgentRunStatus, AgentRuntime, RuntimeAction
from data_access import DataAccessService
from data_store import DataStore
from guardian_runtime import GuardianDecisionType, GuardianRuntime
from human_gate_integration import (
    HumanDecision,
    HumanGateIntegration,
    HumanGateStatus,
)
from orchestrator import OrchestrationRequest, OrchestrationStatus, Orchestrator


class CommunicationType(str, Enum):
    FIRST_CONTACT = "FIRST_CONTACT"
    INFORMATION_REQUEST = "INFORMATION_REQUEST"
    QUOTATION_REQUEST = "QUOTATION_REQUEST"
    FOLLOW_UP = "FOLLOW_UP"
    CLARIFICATION = "CLARIFICATION"
    REMINDER = "REMINDER"
    INTERNAL_NOTE = "INTERNAL_NOTE"
    ESCALATION = "ESCALATION"


class RelationsAgent:
    """Prepare drafts only; never send or disclose protected information."""

    agent_id = "AG-05"
    name = "WASITx Relations"
    role = "Commercial Relations & Communication"
    email_identity = "relations@wasitx.com"
    autonomy_level = 1

    def __init__(
        self,
        data_store: DataStore,
        *,
        human_gate_integration: HumanGateIntegration | None = None,
    ) -> None:
        if not isinstance(data_store, DataStore):
            raise ValueError("data_store must be a DataStore instance.")
        self._data_store = data_store
        self._data_access = DataAccessService(data_store)
        self._runtime = AgentRuntime(self._data_access)
        self._orchestrator = Orchestrator(self._runtime)
        self._guardian = GuardianRuntime(data_store)
        if human_gate_integration is not None and not isinstance(
            human_gate_integration, HumanGateIntegration
        ):
            raise ValueError("human_gate_integration must be a HumanGateIntegration or None.")
        self._human_gate = human_gate_integration or HumanGateIntegration(
            self._guardian, self._orchestrator, data_store
        )

    def prepare(
        self,
        communication_type: CommunicationType | str,
        direction: str,
        *,
        opportunity_id: str | None = None,
        party_id: str | None = None,
        language: str = "en",
        requested_information: list[str] | None = None,
        purpose: str | None = None,
        follow_up_context: Mapping[str, Any] | None = None,
        sensitive_information_requested: list[str] | None = None,
    ) -> dict[str, Any]:
        """Build a defensible draft after governed reads and permission checks."""
        try:
            kind = CommunicationType(communication_type)
        except (TypeError, ValueError) as exc:
            raise ValueError("Unsupported communication_type.") from exc
        direction = _required_text(direction, "direction").upper()
        if direction not in {"TO_SUPPLIER", "TO_BUYER", "INTERNAL"}:
            raise ValueError(
                "direction must be TO_SUPPLIER, TO_BUYER, or INTERNAL."
            )
        if opportunity_id is not None:
            opportunity_id = _required_text(opportunity_id, "opportunity_id")
        if party_id is not None:
            party_id = _required_text(party_id, "party_id")
        if not isinstance(language, str) or language.lower() not in {
            "en",
            "ar",
            "nl",
        }:
            raise ValueError("language must be en, ar, or nl.")
        language = language.lower()
        requested = _string_list(requested_information, "requested_information")
        sensitive_requested = _string_list(
            sensitive_information_requested,
            "sensitive_information_requested",
        )
        if follow_up_context is not None and not isinstance(
            follow_up_context,
            Mapping,
        ):
            raise ValueError("follow_up_context must be a mapping or None.")
        if purpose is not None and (
            not isinstance(purpose, str) or not purpose.strip()
        ):
            raise ValueError("purpose must be a non-empty string or None.")
        if direction == "INTERNAL" and kind not in {
            CommunicationType.INTERNAL_NOTE,
            CommunicationType.ESCALATION,
        }:
            raise ValueError("External communication types require an external direction.")
        if direction != "INTERNAL" and kind in {
            CommunicationType.INTERNAL_NOTE,
            CommunicationType.ESCALATION,
        }:
            raise ValueError("Internal communication types require INTERNAL direction.")
        if direction != "INTERNAL" and party_id is None:
            raise ValueError("party_id is required for external drafts.")

        context, audit, error = self._read_context(
            opportunity_id=opportunity_id,
            party_id=party_id,
        )
        if error is not None:
            self._log_activity(
                action="PREPARE_MESSAGE",
                result=error["status"],
                authorization=error.get("authorization") or "PENDING",
                opportunity_id=opportunity_id,
                party_id=party_id,
                reason=error["reason"],
            )
            return {
                "status": error["status"],
                "reason": error["reason"],
                "read_audit": audit,
                "message": None,
            }

        permission_result = self._authorize_preparation(
            opportunity_id=opportunity_id,
            party_id=party_id,
        )
        if permission_result["status"] != "ALLOWED":
            self._log_activity(
                action="PREPARE_MESSAGE",
                result=permission_result["status"],
                authorization=permission_result["authorization"],
                opportunity_id=opportunity_id,
                party_id=party_id,
                reason=permission_result["reason"],
            )
            return {
                "status": permission_result["status"],
                "reason": permission_result["reason"],
                "read_audit": audit,
                "message": None,
            }

        opportunity = context.get("opportunity")
        party = context.get("party")
        opportunity_data = (
            opportunity.get("data") if isinstance(opportunity, Mapping) else {}
        )
        party_data = party.get("data") if isinstance(party, Mapping) else {}
        if not isinstance(opportunity_data, Mapping):
            opportunity_data = {}
        if not isinstance(party_data, Mapping):
            party_data = {}
        if opportunity_id is not None and opportunity is None:
            return self._failed_draft(
                "NOT_FOUND",
                "Opportunity was not found.",
                opportunity_id,
                party_id,
                audit,
            )
        if party_id is not None and party is None:
            return self._failed_draft(
                "NOT_FOUND",
                "Party was not found.",
                opportunity_id,
                party_id,
                audit,
            )
        expected_party_type = (
            "SUPPLIER" if direction == "TO_SUPPLIER" else "BUYER"
        )
        if direction != "INTERNAL" and party_data.get("party_type") != expected_party_type:
            return self._failed_draft(
                "HOLD",
                f"Party is not the requested {expected_party_type.lower()} type.",
                opportunity_id,
                party_id,
                audit,
            )

        known = opportunity_data.get("known", {})
        if not isinstance(known, Mapping):
            known = {}
        verification = context.get("verification")
        evidence = _verification_evidence(verification)
        conflicts = evidence["conflicting_fields"]
        if conflicts and kind not in {
            CommunicationType.CLARIFICATION,
            CommunicationType.INTERNAL_NOTE,
            CommunicationType.ESCALATION,
        }:
            kind = CommunicationType.CLARIFICATION
        if kind is CommunicationType.FOLLOW_UP:
            if follow_up_context is None:
                return self._failed_draft(
                    "HOLD",
                    "Follow-up requires explicit prior-contact context; drafts are not evidence of sending.",
                    opportunity_id,
                    party_id,
                    audit,
                )
            follow_up_context = _safe_follow_up_context(follow_up_context)
        if not requested:
            requested = _default_requested_information(kind, direction)

        purpose_text = (
            purpose.strip()
            if isinstance(purpose, str)
            else _default_purpose(kind, language)
        )
        product = _known_text(known.get("product"))
        destination = _known_text(known.get("destination"))
        body, subject, included = _render_message(
            kind=kind,
            language=language,
            product=product,
            destination=destination,
            requested=requested,
            purpose=purpose_text,
            conflicts=conflicts,
            follow_up_context=follow_up_context,
        )
        message = {
            "message_id": f"MSG-{uuid4().hex.upper()}",
            "agent_id": self.agent_id,
            "communication_type": kind.value,
            "direction": direction,
            "opportunity_id": opportunity_id,
            "party_id": party_id,
            "language": language,
            "subject": subject,
            "body": body,
            "purpose": purpose_text,
            "requested_information": deepcopy(requested),
            "included_information": included,
            "excluded_information": _excluded_labels(
                party_data,
                context.get("evaluations", []),
                sensitive_requested,
            ),
            "confidential_information_detected": _contains_sensitive_data(
                party_data,
                context.get("evaluations", []),
                sensitive_requested,
            ),
            "approval_required": bool(sensitive_requested),
            "status": "DRAFT",
            "created_at": _utc_timestamp(),
            "source_context": {
                "opportunity_record_id": (
                    opportunity.get("record_id")
                    if isinstance(opportunity, Mapping)
                    else None
                ),
                "party_record_id": (
                    party.get("record_id") if isinstance(party, Mapping) else None
                ),
                "verification_record_ids": evidence["record_ids"],
                "evaluation_record_ids": _record_ids(
                    context.get("evaluations", [])
                ),
                "communication_record_ids": _record_ids(
                    context.get("communications", [])
                ),
                "party_history_versions": _history_versions(context.get("party_history")),
                "opportunity_history_versions": _history_versions(
                    context.get("opportunity_history")
                ),
            },
            "context_basis": {
                "verified_facts": evidence["verified_fields"],
                "reported_facts": evidence["reported_fields"],
                "conflicting_fields": conflicts,
                "missing_information": _missing_fields(known, requested),
                "follow_up_context_source": (
                    "caller-reported"
                    if follow_up_context is not None
                    else None
                ),
                "follow_up_context": deepcopy(follow_up_context),
            },
            "read_audit": deepcopy(audit),
            "guardian_decision": permission_result["guardian_decision"],
            "runtime_authorization": permission_result["authorization"],
            "external_sending_available": False,
        }
        if sensitive_requested:
            disclosure_request = OrchestrationRequest(
                agent_id=self.agent_id,
                operation=Permission.DISCLOSE_CONFIDENTIAL,
                input_data={
                    "opportunity_id": opportunity_id,
                    "party_id": party_id,
                    "requested_information": sensitive_requested,
                },
                reason="Requested protected disclosure requires Guardian review.",
            )
            try:
                gate_result = self._human_gate.submit(
                    disclosure_request,
                    reason="Sensitive information was explicitly requested for draft review.",
                )
            except Exception as exc:
                self._log_activity(
                    action="DISCLOSURE_REVIEW",
                    result="ERROR",
                    authorization="PENDING",
                    opportunity_id=opportunity_id,
                    party_id=party_id,
                    reason=f"{type(exc).__name__}: {exc}",
                )
                return {
                    "status": "ERROR",
                    "reason": f"Disclosure review failed: {type(exc).__name__}: {exc}",
                    "read_audit": audit,
                    "message": None,
                }
            message["status"] = (
                "PENDING_APPROVAL"
                if gate_result.status is HumanGateStatus.PENDING
                else "BLOCKED"
            )
            message["approval_required"] = True
            message["human_gate_request_id"] = gate_result.gate_request_id
            message["disclosure_review"] = {
                "status": gate_result.status.value,
                "guardian_decision": gate_result.guardian_decision.decision.value,
                "reason": gate_result.reason,
            }
            self._log_activity(
                action="DISCLOSURE_REVIEW",
                result=message["status"],
                authorization=gate_result.guardian_decision.authorization_status,
                opportunity_id=opportunity_id,
                party_id=party_id,
                reason=gate_result.reason,
            )
        else:
            self._log_activity(
                action="DRAFT_PREPARED",
                result="DRAFT",
                authorization=permission_result["authorization"],
                opportunity_id=opportunity_id,
                party_id=party_id,
                reason=f"Prepared {kind.value} draft; no message was sent.",
            )
        return {"status": message["status"], "reason": "Draft prepared; not sent.", "message": message}

    def decide_disclosure(
        self,
        gate_request_id: str,
        decision: HumanDecision,
        *,
        reason: str = "",
    ) -> dict[str, Any]:
        """Use the existing Human Gate; approval cannot grant AG-05 permission."""
        result = self._human_gate.decide(
            gate_request_id,
            decision,
            reason=reason,
        )
        if (
            result.status is HumanGateStatus.FINAL_ALLOWED
            and result.orchestration_result is not None
            and result.orchestration_result.status is OrchestrationStatus.COMPLETED
        ):
            status = "APPROVAL_RECORDED_NO_DISCLOSURE"
        else:
            status = "BLOCKED"
        return {
            "status": status,
            "human_gate_status": result.status.value,
            "guardian_decision": result.guardian_decision.decision.value,
            "runtime_authorization": (
                result.orchestration_result.authorization
                if result.orchestration_result is not None
                else None
            ),
            "reason": result.reason,
            "sent": False,
        }

    def persist_draft(self, message: Mapping[str, Any]) -> dict[str, Any]:
        """Explicitly append a local draft; SENT is never a valid persisted state."""
        if not isinstance(message, Mapping):
            raise ValueError("message must be a mapping.")
        if message.get("agent_id") != self.agent_id:
            raise ValueError("message agent_id must be AG-05.")
        if message.get("status") not in {"DRAFT", "PENDING_APPROVAL"}:
            raise ValueError("Only DRAFT or PENDING_APPROVAL may be persisted.")
        if message.get("external_sending_available") is not False:
            raise ValueError("External sending is unavailable in this stage.")
        message_id = _required_text(message.get("message_id"), "message_id")
        data = deepcopy(dict(message))
        return self._data_store.create_record(
            record_id=message_id,
            entity_type="communication",
            data=data,
            status=data["status"],
            source="AG-05 Relations",
        )

    def _read_context(
        self,
        *,
        opportunity_id: str | None,
        party_id: str | None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, str] | None]:
        context: dict[str, Any] = {}
        audit: list[dict[str, Any]] = []
        requests: list[tuple[str, RuntimeAction, dict[str, Any]]] = []
        if opportunity_id is not None:
            requests.extend(
                [
                    (
                        "opportunity",
                        RuntimeAction.GET_OPPORTUNITY,
                        {"opportunity_id": opportunity_id},
                    ),
                    (
                        "opportunity_history",
                        RuntimeAction.GET_OPPORTUNITY_HISTORY,
                        {"opportunity_id": opportunity_id},
                    ),
                    (
                        "opportunity_evaluations",
                        RuntimeAction.GET_OPPORTUNITY_EVALUATIONS,
                        {
                            "opportunity_id": opportunity_id,
                            "include_history": True,
                        },
                    ),
                ]
            )
        if party_id is not None:
            requests.extend(
                [
                    ("party", RuntimeAction.GET_PARTY, {"party_id": party_id}),
                    (
                        "verification",
                        RuntimeAction.GET_VERIFICATION_CONTEXT,
                        {
                            "party_id": party_id,
                            "opportunity_id": opportunity_id,
                        },
                    ),
                    (
                        "party_history",
                        RuntimeAction.GET_PARTY_HISTORY,
                        {"party_id": party_id},
                    ),
                    (
                        "party_evaluations",
                        RuntimeAction.GET_PARTY_EVALUATIONS,
                        {"party_id": party_id, "include_history": True},
                    ),
                ]
            )
        if opportunity_id is not None or party_id is not None:
            communication_input: dict[str, Any] = {"include_history": True}
            if opportunity_id is not None:
                communication_input["opportunity_id"] = opportunity_id
            if party_id is not None:
                communication_input["party_id"] = party_id
            requests.append(
                (
                    "communications",
                    RuntimeAction.FIND_COMMUNICATIONS,
                    communication_input,
                )
            )
        for name, action, input_data in requests:
            read = self._governed_read(action, input_data)
            audit.append(read["audit"])
            if read["status"] != "COMPLETED":
                return {}, audit, {
                    "status": read["status"],
                    "reason": read["reason"],
                    "authorization": read["audit"].get(
                        "runtime_authorization",
                        "PENDING",
                    ),
                }
            context[name] = read["value"]
        evaluations = []
        for key in ("party_evaluations", "opportunity_evaluations"):
            value = context.pop(key, [])
            if isinstance(value, list):
                evaluations.extend(value)
        unique_evaluations = {
            record["record_id"]: record
            for record in evaluations
            if isinstance(record, Mapping)
            and isinstance(record.get("record_id"), str)
        }
        context["evaluations"] = [
            unique_evaluations[key] for key in sorted(unique_evaluations)
        ]
        return context, audit, None

    def _governed_read(
        self,
        action: RuntimeAction,
        input_data: Mapping[str, Any],
    ) -> dict[str, Any]:
        request = OrchestrationRequest(
            agent_id=self.agent_id,
            operation=action,
            input_data=deepcopy(dict(input_data)),
            reason=f"AG-05 read-only communication context: {action.value}.",
        )
        try:
            gate = self._human_gate.submit(
                request,
                reason="Read local communication preparation context.",
            )
        except Exception as exc:
            return {
                "status": "ERROR",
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

    def _authorize_preparation(
        self,
        *,
        opportunity_id: str | None,
        party_id: str | None,
    ) -> dict[str, str]:
        input_data: dict[str, Any] = {}
        if opportunity_id is not None:
            input_data["opportunity_id"] = opportunity_id
        if party_id is not None:
            input_data["party_id"] = party_id
        guardian = self._guardian.evaluate(
            self.agent_id,
            Permission.PREPARE_MESSAGE,
            input_data,
        )
        if guardian.decision is not GuardianDecisionType.ALLOW:
            return {
                "status": guardian.decision.value,
                "authorization": guardian.authorization_status,
                "reason": guardian.reason,
                "guardian_decision": guardian.decision.value,
            }
        runtime = self._runtime.run(
            self.agent_id,
            Permission.PREPARE_MESSAGE,
            input_data,
            reason="Authorize local draft preparation; no sending occurs.",
        )
        activity = runtime.activity
        if (
            runtime.status is not AgentRunStatus.NOT_IMPLEMENTED
            or activity is None
            or activity.authorization != "ALLOWED:PREPARE_MESSAGE"
        ):
            return {
                "status": "BLOCKED",
                "authorization": (
                    activity.authorization if activity is not None else "DENIED"
                ),
                "reason": runtime.reason,
                "guardian_decision": guardian.decision.value,
            }
        return {
            "status": "ALLOWED",
            "authorization": activity.authorization,
            "reason": "Runtime authorized PREPARE_MESSAGE; no external action was performed.",
            "guardian_decision": guardian.decision.value,
        }

    def _failed_draft(
        self,
        status: str,
        reason: str,
        opportunity_id: str | None,
        party_id: str | None,
        audit: list[dict[str, Any]],
    ) -> dict[str, Any]:
        self._log_activity(
            action="PREPARE_MESSAGE",
            result=status,
            authorization="ALLOWED:PREPARE_MESSAGE",
            opportunity_id=opportunity_id,
            party_id=party_id,
            reason=reason,
        )
        return {
            "status": status,
            "reason": reason,
            "read_audit": deepcopy(audit),
            "message": None,
        }

    def _log_activity(
        self,
        *,
        action: str,
        result: str,
        authorization: str,
        opportunity_id: str | None,
        party_id: str | None,
        reason: str,
    ) -> ActivityRecord:
        activity = create_activity_record(
            agent_id=self.agent_id,
            action=action,
            authorization=authorization,
            result=result,
            opportunity_id=opportunity_id,
            party_id=party_id,
            reason=reason,
        )
        return self._data_store.create_activity(activity)


def _render_message(
    *,
    kind: CommunicationType,
    language: str,
    product: str | None,
    destination: str | None,
    requested: list[str],
    purpose: str,
    conflicts: list[str],
    follow_up_context: Mapping[str, Any] | None,
) -> tuple[str | None, str, list[str]]:
    included: list[str] = []
    product_label = product or _localized(language, "the requested product", "المنتج المطلوب", "het aangevraagde product")
    destination_text = (
        _localized(
            language,
            f" for delivery to {destination}",
            f" للتسليم إلى {destination}",
            f" voor levering aan {destination}",
        )
        if destination
        else ""
    )
    if product:
        included.append("product")
    if destination:
        included.append("destination")

    if kind is CommunicationType.INTERNAL_NOTE:
        subject = _localized(language, "Internal communication note", "ملاحظة تواصل داخلية", "Interne communicatienotitie")
        body = f"{purpose}\n{_localized(language, 'Internal draft only. No external message was sent.', 'مسودة داخلية فقط. لم تُرسل أي رسالة خارجية.', 'Alleen intern concept. Er is geen extern bericht verzonden.')}"
        return body, subject, included

    request_text = _localized(
        language,
        ", ".join(requested) if requested else "the relevant details",
        "، ".join(_arabic_label(item) for item in requested) if requested else "التفاصيل ذات الصلة",
        ", ".join(_dutch_label(item) for item in requested) if requested else "de relevante informatie",
    )
    greeting = _localized(language, "Dear Sir/Madam,", "السادة الكرام،", "Geachte heer/mevrouw,")
    signature = _localized(language, "WASITx\nSaleh", "WASITx\nصالح", "WASITx\nSaleh")
    if kind is CommunicationType.FIRST_CONTACT:
        first_line = f"{product_label}{destination_text}." if language != "ar" else f"{product_label}{destination_text}."
        ask = _localized(
            language,
            f"Please share your current {request_text}.",
            f"يرجى تزويدنا بمعلوماتكم الحالية حول {request_text}.",
            f"Gelieve uw actuele informatie over {request_text} te delen.",
        )
        body = f"{first_line}\n{ask}\n\n{signature}"
        subject = _localized(language, f"Inquiry: {product_label}", f"استفسار: {product_label}", f"Aanvraag: {product_label}")
        return body, subject, included
    if kind is CommunicationType.QUOTATION_REQUEST:
        lead = _localized(
            language,
            f"Please provide a quotation for {product_label}{destination_text}.",
            f"يرجى تقديم عرض سعر لـ{product_label}{destination_text}.",
            f"Graag ontvangen wij een offerte voor {product_label}{destination_text}.",
        )
        body = f"{greeting}\n{lead}\n{_localized(language, f'Please include: {request_text}.', f'يرجى تضمين: {request_text}.', f'Gelieve op te nemen: {request_text}.')}\n\n{signature}"
        return body, _localized(language, "Quotation request", "طلب عرض سعر", "Offerteaanvraag"), included
    if kind is CommunicationType.INFORMATION_REQUEST:
        lead = _localized(language, "To complete our review, please provide:", "لاستكمال مراجعتنا، يرجى تزويدنا بما يلي:", "Om onze beoordeling af te ronden, ontvangen wij graag:")
        body = f"{greeting}\n{lead}\n{request_text}.\n\n{signature}"
        return body, _localized(language, "Information request", "طلب معلومات", "Informatieverzoek"), included
    if kind is CommunicationType.CLARIFICATION:
        lead = _localized(
            language,
            f"We have received differing information regarding {', '.join(conflicts) or purpose}. Please confirm the current details for {product_label}.",
            f"وصلتنا معلومات مختلفة بشأن {'، '.join(conflicts) if conflicts else purpose}. يرجى تأكيد التفاصيل الحالية لـ{product_label}.",
            f"We hebben verschillende informatie ontvangen over {', '.join(conflicts) or purpose}. Kunt u de actuele gegevens voor {product_label} bevestigen?",
        )
        body = f"{greeting}\n{lead}\n\n{signature}"
        return body, _localized(language, "Clarification request", "طلب توضيح", "Verzoek om verduidelijking"), included
    if kind in {CommunicationType.FOLLOW_UP, CommunicationType.REMINDER}:
        explicit_context = ""
        if follow_up_context is not None:
            state = follow_up_context.get("outcome")
            if isinstance(state, str) and state.strip():
                explicit_context = state.strip().upper()
        lead = _localized(
            language,
            f"We are following up on our previous inquiry about {product_label}. When convenient, please share an update on: {request_text}.",
            f"نتابع استفسارنا السابق بشأن {product_label}. عند تيسّر ذلك، يرجى تزويدنا بتحديث حول: {request_text}.",
            f"Graag volgen wij onze eerdere aanvraag over {product_label} op. Wanneer het u schikt, ontvangen wij graag een update over: {request_text}.",
        )
        if kind is CommunicationType.REMINDER:
            lead = _localized(language, f"A kind reminder regarding our inquiry about {product_label}. Please share an update on: {request_text}.", f"تذكير لطيف بشأن استفسارنا حول {product_label}. يرجى تزويدنا بتحديث حول: {request_text}.", f"Een vriendelijke herinnering over onze aanvraag voor {product_label}. Graag ontvangen wij een update over: {request_text}.")
        if explicit_context == "PARTIAL_RESPONSE":
            lead += " " + _localized(language, "Thank you for the information received so far.", "نشكركم على المعلومات الواردة حتى الآن.", "Dank voor de tot nu toe ontvangen informatie.")
        body = f"{greeting}\n{lead}\n\n{signature}"
        subject = _localized(language, "Follow-up", "متابعة", "Opvolging")
        return body, subject, included
    if kind is CommunicationType.ESCALATION:
        body = f"{purpose}\n{_localized(language, 'Human review required. No external message was sent.', 'تتطلب مراجعة بشرية. لم تُرسل أي رسالة خارجية.', 'Menselijke beoordeling vereist. Er is geen extern bericht verzonden.')}"
        return body, _localized(language, "Internal escalation", "تصعيد داخلي", "Interne escalatie"), included
    raise ValueError("Unsupported communication type.")


def _default_requested_information(
    kind: CommunicationType,
    direction: str,
) -> list[str]:
    if direction == "TO_SUPPLIER":
        if kind is CommunicationType.QUOTATION_REQUEST:
            return ["price", "MOQ", "availability", "lead time", "payment terms"]
        if kind is CommunicationType.CLARIFICATION:
            return ["current confirmed information"]
        return ["price", "MOQ", "availability", "lead time", "payment terms", "product documentation"]
    if direction == "TO_BUYER":
        return ["product specifications", "quantity", "destination", "delivery requirements"]
    return []


def _default_purpose(
    kind: CommunicationType,
    language: str,
) -> str:
    english = {
        CommunicationType.FIRST_CONTACT: "Initial commercial inquiry",
        CommunicationType.INFORMATION_REQUEST: "Request missing commercial information",
        CommunicationType.QUOTATION_REQUEST: "Request a commercial quotation",
        CommunicationType.FOLLOW_UP: "Follow up on a prior inquiry",
        CommunicationType.CLARIFICATION: "Clarify differing information",
        CommunicationType.REMINDER: "Send a courteous reminder draft",
        CommunicationType.INTERNAL_NOTE: "Internal communication preparation",
        CommunicationType.ESCALATION: "Escalate for human review",
    }[kind]
    arabic = {
        CommunicationType.FIRST_CONTACT: "استفسار تجاري أولي",
        CommunicationType.INFORMATION_REQUEST: "طلب معلومات تجارية ناقصة",
        CommunicationType.QUOTATION_REQUEST: "طلب عرض تجاري",
        CommunicationType.FOLLOW_UP: "متابعة استفسار سابق",
        CommunicationType.CLARIFICATION: "توضيح معلومات مختلفة",
        CommunicationType.REMINDER: "إعداد تذكير مهني",
        CommunicationType.INTERNAL_NOTE: "تحضير تواصل داخلي",
        CommunicationType.ESCALATION: "تصعيد للمراجعة البشرية",
    }[kind]
    dutch = {
        CommunicationType.FIRST_CONTACT: "Eerste commerciële aanvraag",
        CommunicationType.INFORMATION_REQUEST: "Verzoek om ontbrekende commerciële informatie",
        CommunicationType.QUOTATION_REQUEST: "Verzoek om een commerciële offerte",
        CommunicationType.FOLLOW_UP: "Opvolging van een eerdere aanvraag",
        CommunicationType.CLARIFICATION: "Verduidelijking van afwijkende informatie",
        CommunicationType.REMINDER: "Voorbereiding van een beleefde herinnering",
        CommunicationType.INTERNAL_NOTE: "Interne communicatievoorbereiding",
        CommunicationType.ESCALATION: "Escalatie voor menselijke beoordeling",
    }[kind]
    return _localized(language, english, arabic, dutch)


def _verification_evidence(verification: Any) -> dict[str, Any]:
    fields: dict[str, str] = {}
    sources: set[str] = set()
    record_ids: set[str] = set()
    if isinstance(verification, Mapping):
        claims = verification.get("claims", [])
        if isinstance(claims, list):
            for record in claims:
                if not isinstance(record, Mapping):
                    continue
                data = record.get("data")
                if not isinstance(data, Mapping):
                    continue
                field = data.get("field")
                status = data.get("status", record.get("status"))
                source = data.get("source")
                if isinstance(field, str) and isinstance(status, str):
                    previous = fields.get(field)
                    if previous != "CONFLICTING":
                        fields[field] = (
                            "CONFLICTING"
                            if status.upper() == "CONFLICTING"
                            else status.upper()
                        )
                if isinstance(source, str):
                    sources.add(source)
                record_id = record.get("record_id")
                if isinstance(record_id, str):
                    record_ids.add(record_id)
        events = verification.get("events", [])
        if isinstance(events, list):
            for record in events:
                if not isinstance(record, Mapping):
                    continue
                data = record.get("data")
                if not isinstance(data, Mapping):
                    continue
                field = data.get("field")
                status = data.get("status")
                if isinstance(field, str) and isinstance(status, str):
                    if status.upper() == "CONFLICTING":
                        fields[field] = "CONFLICTING"
                record_id = record.get("record_id")
                if isinstance(record_id, str):
                    record_ids.add(record_id)
    party = verification.get("party") if isinstance(verification, Mapping) else None
    party_data = party.get("data") if isinstance(party, Mapping) else None
    embedded_claims = (
        party_data.get("claims") if isinstance(party_data, Mapping) else None
    )
    if isinstance(embedded_claims, Mapping):
        for field, field_claims in embedded_claims.items():
            if not isinstance(field, str) or not isinstance(field_claims, list):
                continue
            for claim in field_claims:
                if not isinstance(claim, Mapping):
                    continue
                status = claim.get("status", claim.get("verification_status"))
                if isinstance(status, str):
                    current = fields.get(field)
                    if status.upper() == "CONFLICTING" or current is None:
                        fields[field] = status.upper()
    return {
        "statuses": fields,
        "conflicting_fields": sorted(
            field for field, status in fields.items() if status == "CONFLICTING"
        ),
        "verified_fields": sorted(
            field for field, status in fields.items() if status == "VERIFIED"
        ),
        "reported_fields": sorted(
            field for field, status in fields.items() if status == "REPORTED"
        ),
        "sources": sorted(sources),
        "record_ids": sorted(record_ids),
    }


def _missing_fields(known: Mapping[str, Any], requested: list[str]) -> list[str]:
    known_names = {str(name).casefold() for name, value in known.items() if value is not None}
    missing: list[str] = []
    for item in requested:
        normalized = item.casefold()
        if normalized not in known_names:
            missing.append(item)
    return missing


def _contains_sensitive_data(
    party: Mapping[str, Any],
    evaluations: Any,
    requested: list[str],
) -> bool:
    sensitive_keys = {
        "contact_email",
        "contact_phone",
        "contact_details",
        "commission",
        "commission_rate",
        "internal_evaluation",
        "risk_assessment",
        "negotiation_limit",
        "client_identity",
        "supplier_identity",
    }
    if any(key in party and party.get(key) is not None for key in sensitive_keys):
        return True
    if evaluations:
        return True
    return bool(requested)


def _excluded_labels(
    party: Mapping[str, Any],
    evaluations: Any,
    requested: list[str],
) -> list[str]:
    labels = [
        "party identity and contact details",
        "client/supplier identity",
        "commission arrangements",
        "internal evaluation and risk assessment",
        "negotiation limits",
        "verification source identities",
    ]
    if requested:
        labels.append("explicitly requested sensitive information")
    if evaluations:
        labels.append("historical evaluation details")
    if any(
        key in party and party.get(key) is not None
        for key in {"contact_email", "contact_phone", "contact_details"}
    ):
        labels.append("stored direct contact details")
    return labels


def _record_ids(records: Any) -> list[str]:
    if not isinstance(records, list):
        return []
    return sorted(
        record["record_id"]
        for record in records
        if isinstance(record, Mapping)
        and isinstance(record.get("record_id"), str)
    )


def _history_versions(history: Any) -> list[int]:
    if not isinstance(history, list):
        return []
    return sorted(
        record["version"]
        for record in history
        if isinstance(record, Mapping)
        and isinstance(record.get("version"), int)
    )


def _known_text(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, Mapping):
        product = value.get("value")
        if isinstance(product, str) and product.strip():
            return product.strip()
    return None


def _string_list(value: list[str] | None, name: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item.strip() for item in value
    ):
        raise ValueError(f"{name} must be a list of non-empty strings.")
    return [item.strip() for item in value]


def _safe_follow_up_context(
    context: Mapping[str, Any],
) -> dict[str, str]:
    safe: dict[str, str] = {}
    for key in ("outcome", "reference"):
        value = context.get(key)
        if value is not None:
            safe[key] = _required_text(value, f"follow_up_context.{key}")
    if not safe.get("outcome"):
        raise ValueError("follow_up_context must contain a non-empty outcome.")
    return safe


def _localized(language: str, english: str, arabic: str, dutch: str) -> str:
    return {"en": english, "ar": arabic, "nl": dutch}[language]


def _arabic_label(value: str) -> str:
    labels = {
        "price": "السعر",
        "MOQ": "الحد الأدنى للطلب",
        "availability": "التوفر",
        "lead time": "مدة التوريد",
        "payment terms": "شروط الدفع",
        "product documentation": "وثائق المنتج",
        "current confirmed information": "المعلومات المؤكدة الحالية",
    }
    return labels.get(value, value)


def _dutch_label(value: str) -> str:
    labels = {
        "price": "prijs",
        "MOQ": "minimale bestelhoeveelheid",
        "availability": "beschikbaarheid",
        "lead time": "levertijd",
        "payment terms": "betalingsvoorwaarden",
        "product documentation": "productdocumentatie",
        "current confirmed information": "actuele bevestigde informatie",
    }
    return labels.get(value, value)


def _required_text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string.")
    return value.strip()


def _utc_timestamp() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )
