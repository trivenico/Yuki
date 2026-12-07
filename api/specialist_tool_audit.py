"""Authenticated specialist audit, incident, and schedule operations API."""
from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import uuid
from urllib.parse import parse_qs

from automation.specialist_tool_audit import SpecialistToolAuditStore
from core.proactive_alerts import ProactiveAlertStore
from automation.notification_checkpoint_archive import NotificationReconciliationCheckpointArchiver
from automation.recovery_rehearsal_evidence import RecoveryRehearsalEvidenceVerifier
from automation.recovery_rehearsal_producer import RecoveryRehearsalEvidenceProducer
from automation.recovery_archive_retention import RecoveryArchiveRetentionMonitor

_PREFIX = "/v1/specialist-tool-audit"
_AGENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")


class AuthenticatedSpecialistToolAuditAPI:
    """Expose bounded audit evidence and manage incident detection schedules."""

    def __init__(self, app, auth_service, audit_store: SpecialistToolAuditStore,
                 proactive_alert_store: ProactiveAlertStore | None = None, *,
                 reconciliation_checkpoint_signing_key: bytes | None = None,
                 reconciliation_checkpoint_key_id: str | None = None,
                 checkpoint_archiver: NotificationReconciliationCheckpointArchiver | None = None,
                 recovery_rehearsal_verifier: RecoveryRehearsalEvidenceVerifier | None = None,
                 recovery_rehearsal_producer: RecoveryRehearsalEvidenceProducer | None = None,
                 recovery_archive_retention_monitor: RecoveryArchiveRetentionMonitor | None = None):
        if not isinstance(audit_store, SpecialistToolAuditStore):
            raise TypeError("specialist_tool_audit_store_invalid")
        if proactive_alert_store is not None and not isinstance(proactive_alert_store, ProactiveAlertStore):
            raise TypeError("proactive_alert_store_invalid")
        self.app, self.auth, self.audit_store = app, auth_service, audit_store
        if reconciliation_checkpoint_signing_key is not None and (
            not isinstance(reconciliation_checkpoint_signing_key, bytes)
            or len(reconciliation_checkpoint_signing_key) < 32
        ):
            raise ValueError("reconciliation_checkpoint_signing_key_invalid")
        if (reconciliation_checkpoint_signing_key is None) != (reconciliation_checkpoint_key_id is None):
            raise ValueError("reconciliation_checkpoint_key_configuration_incomplete")
        if checkpoint_archiver is not None and not isinstance(checkpoint_archiver, NotificationReconciliationCheckpointArchiver):
            raise TypeError("checkpoint_archiver_invalid")
        if checkpoint_archiver is not None and proactive_alert_store is not checkpoint_archiver.store:
            raise ValueError("checkpoint_archiver_store_mismatch")
        if checkpoint_archiver is not None and (
            checkpoint_archiver.signing_key != reconciliation_checkpoint_signing_key
            or checkpoint_archiver.key_id != reconciliation_checkpoint_key_id
        ):
            raise ValueError("checkpoint_archiver_signing_configuration_mismatch")
        if recovery_rehearsal_verifier is not None and not isinstance(recovery_rehearsal_verifier, RecoveryRehearsalEvidenceVerifier):
            raise TypeError('recovery_rehearsal_verifier_invalid')
        self.recovery_rehearsal_verifier = recovery_rehearsal_verifier
        if recovery_rehearsal_producer is not None and not isinstance(recovery_rehearsal_producer, RecoveryRehearsalEvidenceProducer):
            raise TypeError('recovery_rehearsal_producer_invalid')
        if recovery_archive_retention_monitor is not None and not isinstance(recovery_archive_retention_monitor, RecoveryArchiveRetentionMonitor):
            raise TypeError("recovery_archive_retention_monitor_invalid")
        self.recovery_archive_retention_monitor = recovery_archive_retention_monitor
        self.recovery_rehearsal_producer = recovery_rehearsal_producer
        self.checkpoint_archiver = checkpoint_archiver
        self.proactive_alert_store = proactive_alert_store
        self.reconciliation_checkpoint_signing_key = reconciliation_checkpoint_signing_key
        self.reconciliation_checkpoint_key_id = reconciliation_checkpoint_key_id

    def __getattr__(self, name):
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope.get("type") != "http" or not (
            path == _PREFIX or path.startswith(_PREFIX + "/")
        ):
            await self.app(scope, receive, send)
            return
        try:
            user = await self._user(scope)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            if not self._has(user, "agents:read") and not self._has(user, "agents:manage"):
                return await self._respond(send, 403, {"error": "forbidden"})
            method = scope.get("method", "GET").upper()
            if path == _PREFIX + "/notification-reconciliation/expired":
                if method != "GET":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                if not self._has(user, "agents:manage"):
                    return await self._respond(send, 403, {"error": "forbidden"})
                query = parse_qs(scope.get("query_string", b"").decode("ascii", "strict"))
                if set(query) - {"limit"} or any(len(values) != 1 for values in query.values()):
                    return await self._respond(send, 400, {"error": "invalid_query"})
                limit = int(query.get("limit", ["100"])[0])
                if self.proactive_alert_store is None:
                    return await self._respond(send, 503, {"error": "notification_reconciliation_unavailable"})
                items = await asyncio.to_thread(
                    self.proactive_alert_store.list_expired_notification_claims, limit=limit,
                )
                return await self._respond(send, 200, {"expired_claims": items})
            reconciliation_match = re.fullmatch(
                re.escape(_PREFIX) + r"/notification-reconciliation/([a-f0-9]{64})", path,
            )
            if reconciliation_match:
                if method != "POST":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                if not self._has(user, "agents:manage"):
                    return await self._respond(send, 403, {"error": "forbidden"})
                if scope.get("query_string", b""):
                    return await self._respond(send, 400, {"error": "invalid_query"})
                actor_id = getattr(user, "user_id", None) or getattr(user, "id", None)
                if not isinstance(actor_id, str) or not actor_id.strip():
                    return await self._respond(send, 403, {"error": "operator_identity_required"})
                body = bytearray()
                while True:
                    message = await receive()
                    if message.get("type") != "http.request":
                        continue
                    body.extend(message.get("body", b""))
                    if len(body) > 8192:
                        return await self._respond(send, 413, {"error": "request_too_large"})
                    if not message.get("more_body", False):
                        break
                payload = json.loads(body.decode("utf-8"))
                if not isinstance(payload, dict) or set(payload) != {"decision", "evidence_ref"}:
                    return await self._respond(send, 400, {"error": "invalid_payload"})
                if not isinstance(payload["decision"], str) or not isinstance(payload["evidence_ref"], str):
                    return await self._respond(send, 400, {"error": "invalid_payload"})
                if self.proactive_alert_store is None:
                    return await self._respond(send, 503, {"error": "notification_reconciliation_unavailable"})
                result = await asyncio.to_thread(
                    self.proactive_alert_store.reconcile_expired_notification,
                    notification_id=reconciliation_match.group(1), actor_id=actor_id,
                    decision=payload["decision"], evidence_ref=payload["evidence_ref"],
                )
                return await self._respond(send, 200, {"reconciliation": result})
            if path == _PREFIX + "/recovery-archives/retention":
                if not self._has(user, "agents:manage"):
                    return await self._respond(send, 403, {"error": "forbidden"})
                if self.recovery_archive_retention_monitor is None:
                    return await self._respond(send, 503, {"error": "recovery_archive_retention_monitor_unavailable"})
                if method == "GET":
                    query = parse_qs(scope.get("query_string", b"").decode("ascii", "strict"))
                    if set(query) - {"limit"} or any(len(values) != 1 for values in query.values()):
                        return await self._respond(send, 400, {"error": "invalid_query"})
                    try:
                        limit = int(query.get("limit", ["100"])[0])
                        alerts = await asyncio.to_thread(self.recovery_archive_retention_monitor.list_alerts, limit=limit)
                    except ValueError:
                        return await self._respond(send, 400, {"error": "invalid_limit"})
                    return await self._respond(send, 200, {"alerts": alerts})
                if method == "POST":
                    if scope.get("query_string", b""):
                        return await self._respond(send, 400, {"error": "invalid_query"})
                    body = bytearray()
                    while True:
                        message = await receive()
                        if message.get("type") != "http.request":
                            continue
                        body.extend(message.get("body", b""))
                        if len(body) > 262144:
                            return await self._respond(send, 413, {"error": "request_too_large"})
                        if not message.get("more_body", False):
                            break
                    try:
                        payload = json.loads(body.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        return await self._respond(send, 400, {"error": "invalid_json"})
                    if not isinstance(payload, dict) or set(payload) != {"receipts"}:
                        return await self._respond(send, 400, {"error": "invalid_payload"})
                    try:
                        result = await asyncio.to_thread(self.recovery_archive_retention_monitor.scan, payload["receipts"])
                    except ValueError as exc:
                        return await self._respond(send, 400, {"error": str(exc)})
                    return await self._respond(send, 200, {"retention_scan": result})
                return await self._respond(send, 405, {"error": "method_not_allowed"})
            if path == _PREFIX + "/notification-reconciliation/checkpoint":
                if method != "POST":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                if not self._has(user, "agents:manage"):
                    return await self._respond(send, 403, {"error": "forbidden"})
                if scope.get("query_string", b""):
                    return await self._respond(send, 400, {"error": "invalid_query"})
                if self.proactive_alert_store is None or self.reconciliation_checkpoint_signing_key is None:
                    return await self._respond(send, 503, {"error": "checkpoint_signing_unavailable"})
                checkpoint = await asyncio.to_thread(
                    self.proactive_alert_store.create_notification_reconciliation_checkpoint,
                    signing_key=self.reconciliation_checkpoint_signing_key,
                    key_id=self.reconciliation_checkpoint_key_id,
                )
                return await self._respond(send, 200, {"checkpoint": checkpoint})
            if path == _PREFIX + "/notification-reconciliation/checkpoint/restore/assess":
                if method != "POST":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                if not self._has(user, "agents:manage"):
                    return await self._respond(send, 403, {"error": "forbidden"})
                if scope.get("query_string", b""):
                    return await self._respond(send, 400, {"error": "invalid_query"})
                if self.checkpoint_archiver is None:
                    return await self._respond(send, 503, {"error": "checkpoint_archive_unavailable"})
                body = bytearray()
                while True:
                    message = await receive()
                    if message.get("type") != "http.request":
                        continue
                    body.extend(message.get("body", b""))
                    if len(body) > 262144:
                        return await self._respond(send, 413, {"error": "request_too_large"})
                    if not message.get("more_body", False):
                        break
                payload = json.loads(body.decode("utf-8"))
                if not isinstance(payload, dict) or set(payload) != {"receipts"}:
                    return await self._respond(send, 400, {"error": "invalid_payload"})
                assessment = await asyncio.to_thread(
                    self.checkpoint_archiver.assess_recovery_candidates, payload["receipts"],
                )
                return await self._respond(send, 200, {"recovery_assessment": assessment})
            if path == _PREFIX + "/notification-reconciliation/checkpoint/restore/reviews":
                if method == "GET":
                    if not self._has(user, "agents:manage"):
                        return await self._respond(send, 403, {"error": "forbidden"})
                    query = parse_qs(scope.get("query_string", b"").decode("ascii", "strict"))
                    if set(query) - {"limit"} or any(len(values) != 1 for values in query.values()):
                        return await self._respond(send, 400, {"error": "invalid_query"})
                    limit = int(query.get("limit", ["50"])[0])
                    if self.proactive_alert_store is None:
                        return await self._respond(send, 503, {"error": "recovery_reviews_unavailable"})
                    reviews = await asyncio.to_thread(
                        self.proactive_alert_store.list_checkpoint_recovery_reviews, limit=limit,
                    )
                    return await self._respond(send, 200, {"reviews": reviews})
                if method == "POST":
                    if not self._has(user, "agents:manage"):
                        return await self._respond(send, 403, {"error": "forbidden"})
                    if scope.get("query_string", b""):
                        return await self._respond(send, 400, {"error": "invalid_query"})
                    if self.checkpoint_archiver is None or self.proactive_alert_store is None:
                        return await self._respond(send, 503, {"error": "recovery_reviews_unavailable"})
                    actor_id = getattr(user, "user_id", None) or getattr(user, "id", None)
                    if not isinstance(actor_id, str) or not actor_id.strip():
                        return await self._respond(send, 403, {"error": "operator_identity_required"})
                    body = bytearray()
                    while True:
                        message = await receive()
                        if message.get("type") != "http.request":
                            continue
                        body.extend(message.get("body", b""))
                        if len(body) > 262144:
                            return await self._respond(send, 413, {"error": "request_too_large"})
                        if not message.get("more_body", False):
                            break
                    payload = json.loads(body.decode("utf-8"))
                    if not isinstance(payload, dict) or set(payload) != {"receipts", "decision", "evidence_ref"}:
                        return await self._respond(send, 400, {"error": "invalid_payload"})
                    assessment = await asyncio.to_thread(
                        self.checkpoint_archiver.assess_recovery_candidates, payload["receipts"],
                    )
                    review = await asyncio.to_thread(
                        self.proactive_alert_store.record_checkpoint_recovery_review,
                        actor_id=actor_id, decision=payload["decision"],
                        evidence_ref=payload["evidence_ref"], assessment=assessment,
                    )
                    return await self._respond(send, 201, {"recovery_review": review})
                return await self._respond(send, 405, {"error": "method_not_allowed"})
            if path == _PREFIX + "/notification-reconciliation/checkpoint/restore/rehearsals":
                if method != "POST":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                if not self._has(user, "agents:manage"):
                    return await self._respond(send, 403, {"error": "forbidden"})
                if scope.get("query_string", b""):
                    return await self._respond(send, 400, {"error": "invalid_query"})
                if self.proactive_alert_store is None or self.recovery_rehearsal_producer is None:
                    return await self._respond(send, 503, {"error": "recovery_rehearsal_producer_unavailable"})
                actor_id = getattr(user, "user_id", None) or getattr(user, "id", None)
                if not isinstance(actor_id, str) or not actor_id.strip():
                    return await self._respond(send, 403, {"error": "operator_identity_required"})
                body = bytearray()
                while True:
                    message = await receive()
                    if message.get("type") != "http.request":
                        continue
                    body.extend(message.get("body", b""))
                    if len(body) > 8192:
                        return await self._respond(send, 413, {"error": "request_too_large"})
                    if not message.get("more_body", False):
                        break
                try:
                    payload = json.loads(body.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    return await self._respond(send, 400, {"error": "invalid_json"})
                if not isinstance(payload, dict) or set(payload) != {"review_id"}:
                    return await self._respond(send, 400, {"error": "invalid_payload"})
                review = await asyncio.to_thread(
                    self.proactive_alert_store.get_checkpoint_recovery_review,
                    review_id=payload["review_id"],
                )
                if review is None:
                    return await self._respond(send, 404, {"error": "recovery_review_not_found"})
                if review["decision"] != "approved_for_manual_recovery":
                    return await self._respond(send, 409, {"error": "recovery_review_not_approved"})
                try:
                    evidence = await asyncio.to_thread(
                        self.recovery_rehearsal_producer.produce, review=review,
                    )
                except ValueError as exc:
                    return await self._respond(send, 409, {"error": str(exc)})
                except Exception:
                    return await self._respond(send, 503, {"error": "recovery_rehearsal_execution_unavailable"})
                return await self._respond(send, 201, {
                    "rehearsal_evidence": evidence,
                    "next_step": "Submit rehearsal_evidence.receipt with the review_id to the recovery gates endpoint.",
                    "warning": "This executes backup verification and an isolated rehearsal only; it does not restore production or replay notifications.",
                })
            if path == _PREFIX + "/notification-reconciliation/checkpoint/restore/gates":
                if method == "GET":
                    if not self._has(user, "agents:manage"):
                        return await self._respond(send, 403, {"error": "forbidden"})
                    query = parse_qs(scope.get("query_string", b"").decode("ascii", "strict"))
                    if set(query) - {"limit"} or any(len(values) != 1 for values in query.values()):
                        return await self._respond(send, 400, {"error": "invalid_query"})
                    try:
                        limit = int(query.get("limit", ["50"])[0])
                        gates = await asyncio.to_thread(
                            self.proactive_alert_store.list_checkpoint_recovery_gates, limit=limit,
                        ) if self.proactive_alert_store is not None else None
                    except (TypeError, ValueError):
                        return await self._respond(send, 400, {"error": "invalid_limit"})
                    if gates is None:
                        return await self._respond(send, 503, {"error": "recovery_gates_unavailable"})
                    return await self._respond(send, 200, {"recovery_gates": gates})
                if method == "POST":
                    if not self._has(user, "agents:manage"):
                        return await self._respond(send, 403, {"error": "forbidden"})
                    if scope.get("query_string", b""):
                        return await self._respond(send, 400, {"error": "invalid_query"})
                    if self.proactive_alert_store is None:
                        return await self._respond(send, 503, {"error": "recovery_gates_unavailable"})
                    approver_id = getattr(user, "user_id", None) or getattr(user, "id", None)
                    if not isinstance(approver_id, str) or not approver_id.strip():
                        return await self._respond(send, 403, {"error": "operator_identity_required"})
                    body = bytearray()
                    while True:
                        message = await receive()
                        if message.get("type") != "http.request":
                            continue
                        body.extend(message.get("body", b""))
                        if len(body) > 16384:
                            return await self._respond(send, 413, {"error": "request_too_large"})
                        if not message.get("more_body", False):
                            break
                    payload = json.loads(body.decode("utf-8"))
                    expected = {"review_id", "evidence_receipt"}
                    if not isinstance(payload, dict) or set(payload) != expected:
                        return await self._respond(send, 400, {"error": "invalid_payload"})
                    if self.recovery_rehearsal_verifier is None:
                        return await self._respond(send, 503, {"error": "rehearsal_evidence_verifier_unavailable"})
                    try:
                        review = await asyncio.to_thread(
                            self.proactive_alert_store.get_checkpoint_recovery_review,
                            review_id=payload["review_id"],
                        )
                        if review is None:
                            return await self._respond(send, 404, {"error": "recovery_review_not_found"})
                        verified_evidence = await asyncio.to_thread(
                            self.recovery_rehearsal_verifier.verify,
                            receipt=payload["evidence_receipt"], review=review,
                        )
                        gate = await asyncio.to_thread(
                            self.proactive_alert_store.authorize_checkpoint_recovery_gate,
                            review_id=payload["review_id"], approver_id=approver_id,
                            verified_evidence=verified_evidence,
                        )
                    except ValueError as exc:
                        return await self._respond(send, 400, {"error": str(exc)})
                    except sqlite3.IntegrityError:
                        return await self._respond(send, 409, {"error": "recovery_gate_or_rehearsal_run_already_recorded"})
                    except Exception:
                        return await self._respond(send, 503, {"error": "rehearsal_evidence_verification_unavailable"})
                    return await self._respond(send, 201, {
                        "recovery_gate": gate,
                        "warning": "This records manual recovery authorization only; no restore or replay was performed.",
                    })
                return await self._respond(send, 405, {"error": "method_not_allowed"})
            if path == _PREFIX + "/notification-reconciliation/checkpoint/restore/verify":
                if method != "POST":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                if not self._has(user, "agents:manage"):
                    return await self._respond(send, 403, {"error": "forbidden"})
                if scope.get("query_string", b""):
                    return await self._respond(send, 400, {"error": "invalid_query"})
                if self.checkpoint_archiver is None:
                    return await self._respond(send, 503, {"error": "checkpoint_archive_unavailable"})
                body = bytearray()
                while True:
                    message = await receive()
                    if message.get("type") != "http.request":
                        continue
                    body.extend(message.get("body", b""))
                    if len(body) > 8192:
                        return await self._respond(send, 413, {"error": "request_too_large"})
                    if not message.get("more_body", False):
                        break
                receipt = json.loads(body.decode("utf-8"))
                if not isinstance(receipt, dict):
                    return await self._respond(send, 400, {"error": "invalid_archive_receipt"})
                result = await asyncio.to_thread(
                    self.checkpoint_archiver.verify_archived_checkpoint, receipt,
                )
                return await self._respond(send, 200, {"verification": result})
            if path == _PREFIX + "/notification-reconciliation/checkpoint/archive":
                if method != "POST":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                if not self._has(user, "agents:manage"):
                    return await self._respond(send, 403, {"error": "forbidden"})
                if scope.get("query_string", b""):
                    return await self._respond(send, 400, {"error": "invalid_query"})
                if self.checkpoint_archiver is None:
                    return await self._respond(send, 503, {"error": "checkpoint_archive_unavailable"})
                receipt = await asyncio.to_thread(self.checkpoint_archiver.archive_checkpoint)
                return await self._respond(send, 201, {"archive_receipt": receipt})
            if path == _PREFIX + "/notification-reconciliation/integrity":
                if method != "GET":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                if not self._has(user, "agents:manage"):
                    return await self._respond(send, 403, {"error": "forbidden"})
                if scope.get("query_string", b""):
                    return await self._respond(send, 400, {"error": "invalid_query"})
                if self.proactive_alert_store is None:
                    return await self._respond(send, 503, {"error": "notification_reconciliation_unavailable"})
                integrity = await asyncio.to_thread(
                    self.proactive_alert_store.verify_notification_reconciliation_chain,
                )
                return await self._respond(send, 200, {"integrity": integrity})
            if path == _PREFIX + "/notification-operations":
                if method != "GET":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                if not self._has(user, "agents:manage"):
                    return await self._respond(send, 403, {"error": "forbidden"})
                if scope.get("query_string", b""):
                    return await self._respond(send, 400, {"error": "invalid_query"})
                if self.proactive_alert_store is None:
                    return await self._respond(send, 503, {"error": "notification_operations_unavailable"})
                metrics = await asyncio.to_thread(self.proactive_alert_store.notification_operations)
                return await self._respond(send, 200, {"notification_operations": metrics})
            if path == _PREFIX + "/incidents/evaluate":
                if method != "POST":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                if not self._has(user, "agents:manage"):
                    return await self._respond(send, 403, {"error": "forbidden"})
                result = await asyncio.to_thread(
                    self.audit_store.evaluate_reliability_incidents,
                )
                return await self._respond(send, 200, {"evaluation": result})
            if path == _PREFIX + "/incidents/transitions":
                if method != "GET":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                query = parse_qs(scope.get("query_string", b"").decode("ascii", "strict"))
                if set(query) - {"after_event_id", "limit"}:
                    return await self._respond(send, 400, {"error": "invalid_query"})
                limit = int(query.get("limit", ["100"])[0])
                after_event_id = query.get("after_event_id", [None])[0]
                events = await asyncio.to_thread(
                    self.audit_store.list_incident_transitions,
                    after_event_id=after_event_id, limit=limit,
                )
                return await self._respond(send, 200, {"transitions": list(events)})
            if path == _PREFIX + "/incidents/schedule":
                query = parse_qs(scope.get("query_string", b"").decode("ascii", "strict"))
                if method == "GET":
                    if query:
                        return await self._respond(send, 400, {"error": "invalid_query"})
                    schedule = await asyncio.to_thread(
                        self.audit_store.get_incident_scan_schedule,
                    )
                    return await self._respond(send, 200, {"schedule": schedule})
                if method == "PUT":
                    if not self._has(user, "agents:manage"):
                        return await self._respond(send, 403, {"error": "forbidden"})
                    if set(query) != {"enabled", "interval_seconds"}:
                        return await self._respond(send, 400, {"error": "invalid_query"})
                    enabled_value = query["enabled"][0]
                    if enabled_value not in ("true", "false"):
                        return await self._respond(send, 400, {"error": "invalid_query"})
                    interval = int(query["interval_seconds"][0])
                    schedule = await asyncio.to_thread(
                        self.audit_store.configure_incident_scan_schedule,
                        enabled=enabled_value == "true", interval_seconds=interval,
                    )
                    return await self._respond(send, 200, {"schedule": schedule})
                return await self._respond(send, 405, {"error": "method_not_allowed"})
            if method != "GET":
                return await self._respond(send, 405, {"error": "method_not_allowed"})
            if path == _PREFIX + "/incidents":
                query = parse_qs(scope.get("query_string", b"").decode("ascii", "strict"))
                if set(query) - {"status", "limit"}:
                    return await self._respond(send, 400, {"error": "invalid_query"})
                status = query.get("status", ["open"])[0]
                limit = int(query.get("limit", ["100"])[0])
                incidents = await asyncio.to_thread(
                    self.audit_store.list_reliability_incidents,
                    status=status, limit=limit,
                )
                return await self._respond(send, 200, {"incidents": list(incidents)})
            if path == _PREFIX:
                query = parse_qs(scope.get("query_string", b"").decode("ascii", "strict"))
                if set(query) - {"after_sequence", "limit", "agent_id", "correlation_id"}:
                    return await self._respond(send, 400, {"error": "invalid_query"})
                after = int(query.get("after_sequence", ["0"])[0])
                limit = int(query.get("limit", ["100"])[0])
                agent_id = query.get("agent_id", [None])[0]
                correlation_id = query.get("correlation_id", [None])[0]
                events = await asyncio.to_thread(
                    self.audit_store.list_events, after_sequence=after, limit=limit,
                    agent_id=agent_id, correlation_id=correlation_id,
                )
                status = await asyncio.to_thread(self.audit_store.get_status)
                return await self._respond(send, 200, {
                    "events": list(events), "capacity": status,
                })
            if path == _PREFIX + "/metrics":
                query = parse_qs(scope.get("query_string", b"").decode("ascii", "strict"))
                if set(query) - {"window_seconds"}:
                    return await self._respond(send, 400, {"error": "invalid_query"})
                window_seconds = int(query.get("window_seconds", ["86400"])[0])
                metrics = await asyncio.to_thread(
                    self.audit_store.get_reliability_metrics,
                    window_seconds=window_seconds,
                )
                return await self._respond(send, 200, {"metrics": metrics})
            if path == _PREFIX + "/trends":
                query = parse_qs(scope.get("query_string", b"").decode("ascii", "strict"))
                if set(query) - {"days"}:
                    return await self._respond(send, 400, {"error": "invalid_query"})
                days = int(query.get("days", ["7"])[0])
                trends = await asyncio.to_thread(
                    self.audit_store.get_reliability_trends, days=days,
                )
                return await self._respond(send, 200, {"trends": trends})
            if path == _PREFIX + "/status":
                status = await asyncio.to_thread(self.audit_store.get_status)
                return await self._respond(send, 200, {"capacity": status})
            if path == _PREFIX + "/integrity":
                result = await asyncio.to_thread(self.audit_store.verify_integrity)
                return await self._respond(send, 200 if result["valid"] else 409, {
                    "integrity": result,
                })
            match = re.fullmatch(re.escape(_PREFIX) + r"/correlations/([0-9a-f-]{36})", path)
            if match:
                correlation_id = match.group(1)
                try:
                    if str(uuid.UUID(correlation_id)) != correlation_id:
                        raise ValueError("invalid")
                except ValueError:
                    return await self._respond(send, 400, {"error": "invalid_correlation_id"})
                query = parse_qs(scope.get("query_string", b"").decode("ascii", "strict"))
                if set(query) - {"after_sequence", "limit"}:
                    return await self._respond(send, 400, {"error": "invalid_query"})
                after = int(query.get("after_sequence", ["0"])[0])
                limit = int(query.get("limit", ["200"])[0])
                events = await asyncio.to_thread(
                    self.audit_store.list_events, after_sequence=after, limit=limit,
                    correlation_id=correlation_id,
                )
                return await self._respond(send, 200, {
                    "correlation_id": correlation_id, "events": list(events),
                })
            return await self._respond(send, 404, {"error": "not_found"})
        except (ValueError, TypeError, UnicodeDecodeError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 500, {"error": "internal_error"})

    @staticmethod
    def _has(user, permission):
        return permission in getattr(user, "permissions", frozenset())

    async def _user(self, scope):
        headers = {key.lower(): value for key, value in scope.get("headers", [])
                   if isinstance(key, bytes) and isinstance(value, bytes)}
        raw = headers.get(b"authorization", b"").decode("latin-1")
        scheme, separator, token = raw.partition(" ")
        if not separator or scheme.lower() != "bearer" or not token or len(token) > 256:
            return None
        return await asyncio.to_thread(self.auth.resolve_session, token)

    @staticmethod
    async def _respond(send, status, payload):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store"),
            (b"x-content-type-options", b"nosniff"),
        ]})
        await send({"type": "http.response.body", "body": body})
