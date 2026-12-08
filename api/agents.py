"""Authenticated specialist-agent registry control plane.

Registry writes are administrator-only. Operator access is read-only. The
registry remains owned by SpecialistAgentCoordinator; this API is an adapter,
not a second source of truth.
"""
from __future__ import annotations

import asyncio
import json
import re

from automation.agent_coordinator import AgentPlanError, SpecialistAgent, SpecialistAgentCoordinator
from automation.agent_catalog import AgentManifestConflict, AgentManifestStore
from automation.agent_activation import AgentActivationConflict, AgentActivationRegistry
from automation.agent_health import AgentHealthStore
from automation.provider_health import ProviderHealthStore
from core.proactive_alerts import ProactiveAlertStore
from core.notification_preferences import NotificationPreferenceStore
from core.specialist_incident_subscriptions import SpecialistIncidentSubscriptionStore

_PREFIX = "/v1/agents"
_PROVIDER_HEALTH_PATH = "/v1/providers/health"
_PROVIDER_ALERTS_PATH = "/v1/providers/alerts"
_PROVIDER_NOTIFICATIONS_PATH = "/v1/providers/notifications"
_NOTIFICATION_PREFERENCES_PATH = "/v1/notifications/preferences"
_SPECIALIST_INCIDENT_SUBSCRIPTIONS_PATH = "/v1/agent-incident-subscriptions"
_AGENT_MANIFESTS_PATH = "/v1/agent-manifests"
_AGENT_ACTIVATIONS_PATH = "/v1/agent-activations"
_AGENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
_CAPABILITY = _AGENT_ID
_MAX_BODY = 8_000


class AuthenticatedAgentRegistryAPI:
    """ASGI registry API with explicit role/permission checks and bounded input."""

    def __init__(self, app, auth_service, coordinator: SpecialistAgentCoordinator,
                 health_store: AgentHealthStore | None = None,
                 provider_health_store: ProviderHealthStore | None = None,
                 proactive_alert_store: ProactiveAlertStore | None = None,
                 notification_preference_store: NotificationPreferenceStore | None = None,
                 agent_manifest_store: AgentManifestStore | None = None,
                 agent_activation_registry: AgentActivationRegistry | None = None,
                 specialist_incident_subscription_store: SpecialistIncidentSubscriptionStore | None = None):
        if not isinstance(coordinator, SpecialistAgentCoordinator):
            raise TypeError("coordinator must be a SpecialistAgentCoordinator")
        if health_store is not None and not isinstance(health_store, AgentHealthStore):
            raise TypeError("health_store must be an AgentHealthStore")
        if provider_health_store is not None and not isinstance(provider_health_store, ProviderHealthStore):
            raise TypeError("provider_health_store must be a ProviderHealthStore")
        if proactive_alert_store is not None and not isinstance(proactive_alert_store, ProactiveAlertStore):
            raise TypeError("proactive_alert_store must be a ProactiveAlertStore")
        if notification_preference_store is not None and not isinstance(notification_preference_store, NotificationPreferenceStore):
            raise TypeError("notification_preference_store must be a NotificationPreferenceStore")
        self.app, self.auth, self.coordinator = app, auth_service, coordinator
        self.health_store = health_store
        self.provider_health_store = provider_health_store
        self.proactive_alert_store = proactive_alert_store
        self.notification_preference_store = notification_preference_store
        if (specialist_incident_subscription_store is not None
                and not isinstance(specialist_incident_subscription_store, SpecialistIncidentSubscriptionStore)):
            raise TypeError("specialist_incident_subscription_store must be a SpecialistIncidentSubscriptionStore")
        self.specialist_incident_subscription_store = specialist_incident_subscription_store
        if agent_manifest_store is not None and not isinstance(agent_manifest_store, AgentManifestStore):
            raise TypeError("agent_manifest_store must be an AgentManifestStore")
        if agent_activation_registry is not None and not isinstance(agent_activation_registry, AgentActivationRegistry):
            raise TypeError("agent_activation_registry must be an AgentActivationRegistry")
        if (agent_manifest_store is not None and agent_activation_registry is not None
                and agent_activation_registry.catalog is not agent_manifest_store):
            raise ValueError("agent_activation_registry must use the configured agent_manifest_store")
        self.agent_activation_registry = agent_activation_registry
        self.agent_manifest_store = (
            agent_manifest_store
            if agent_manifest_store is not None
            else (agent_activation_registry.catalog if agent_activation_registry is not None else None)
        )
        if (self.specialist_incident_subscription_store is not None
                and self.agent_manifest_store is None):
            raise ValueError("incident subscriptions require the authoritative agent manifest store")

    def __getattr__(self, name):
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "/")
        if (
            path != _PREFIX
            and not path.startswith(_PREFIX + "/")
            and path not in {_PROVIDER_HEALTH_PATH, _PROVIDER_ALERTS_PATH, _PROVIDER_NOTIFICATIONS_PATH, _NOTIFICATION_PREFERENCES_PATH, _SPECIALIST_INCIDENT_SUBSCRIPTIONS_PATH, _AGENT_MANIFESTS_PATH, _AGENT_MANIFESTS_PATH + "/pending"}
            and not path.startswith(_AGENT_MANIFESTS_PATH + "/")
            and path != _AGENT_ACTIVATIONS_PATH
            and not path.startswith(_AGENT_ACTIVATIONS_PATH + "/")
            and not path.startswith(_PROVIDER_ALERTS_PATH + "/")
        ):
            await self.app(scope, receive, send)
            return
        try:
            user = await self._user(scope)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            method = scope.get("method", "GET").upper()
            activation_match = re.fullmatch(
                re.escape(_AGENT_ACTIVATIONS_PATH) + r"/([A-Za-z0-9][A-Za-z0-9_.-]{0,79})(?:/(rollback|audit))?",
                path,
            )
            if activation_match is not None:
                if self.agent_activation_registry is None:
                    return await self._respond(send, 503, {"error": "agent_activation_unavailable"})
                agent_id, operation = activation_match.groups()
                if method == "GET" and operation in (None, "audit"):
                    if not self._has(user, "agents:read"):
                        return await self._respond(send, 403, {"error": "forbidden"})
                    if operation == "audit":
                        events = await asyncio.to_thread(
                            self.agent_activation_registry.audit, agent_id=agent_id,
                        )
                        return await self._respond(send, 200, {"events": list(events)})
                    active = await asyncio.to_thread(
                        self.agent_activation_registry.get_active, agent_id=agent_id,
                    )
                    return await self._respond(send, 200, {"activation": active})
                if not self._has(user, "agents:manage"):
                    return await self._respond(send, 403, {"error": "forbidden"})
                if operation == "rollback" and method == "POST":
                    body = await self._body(receive)
                    if set(body) != {"version", "digest", "expected_active_version"}:
                        return await self._respond(send, 400, {"error": "invalid_body"})
                    result = await asyncio.to_thread(
                        self.agent_activation_registry.rollback,
                        actor_id=user.user_id, agent_id=agent_id,
                        target_version=body["version"], expected_digest=body["digest"],
                        expected_active_version=body["expected_active_version"],
                    )
                    return await self._respond(send, 200, {"activation": result})
                if operation is None and method == "POST":
                    body = await self._body(receive)
                    if set(body) != {"version", "digest"}:
                        return await self._respond(send, 400, {"error": "invalid_body"})
                    result = await asyncio.to_thread(
                        self.agent_activation_registry.activate,
                        actor_id=user.user_id, agent_id=agent_id,
                        version=body["version"], expected_digest=body["digest"],
                    )
                    return await self._respond(send, 200, {"activation": result})
                if operation is None and method == "DELETE":
                    body = await self._body(receive)
                    if set(body) != {"version", "digest"}:
                        return await self._respond(send, 400, {"error": "invalid_body"})
                    result = await asyncio.to_thread(
                        self.agent_activation_registry.deactivate,
                        actor_id=user.user_id, agent_id=agent_id,
                        expected_version=body["version"], expected_digest=body["digest"],
                    )
                    return await self._respond(send, 200, {"activation": result})
                return await self._respond(send, 405, {"error": "method_not_allowed"})
            if path == _AGENT_MANIFESTS_PATH + "/governance":
                if self.agent_manifest_store is None:
                    return await self._respond(send, 503, {"error": "agent_catalog_unavailable"})
                if method != "GET":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                if not self._has(user, "agents:manage"):
                    return await self._respond(send, 403, {"error": "forbidden"})
                records = await asyncio.to_thread(
                    self.agent_manifest_store.list, limit=200,
                )
                return await self._respond(send, 200, {"manifests": list(records)})
            if path == _AGENT_MANIFESTS_PATH or path == _AGENT_MANIFESTS_PATH + "/pending":
                if self.agent_manifest_store is None:
                    return await self._respond(send, 503, {"error": "agent_catalog_unavailable"})
                if path.endswith("/pending"):
                    if method != "GET":
                        return await self._respond(send, 405, {"error": "method_not_allowed"})
                    if not self._has(user, "agents:manage"):
                        return await self._respond(send, 403, {"error": "forbidden"})
                    records = await asyncio.to_thread(
                        self.agent_manifest_store.list, state="pending", limit=200,
                    )
                    return await self._respond(send, 200, {"manifests": list(records)})
                if method == "GET":
                    records = await asyncio.to_thread(
                        self.agent_manifest_store.list, state="approved", limit=200,
                    )
                    public_records = [{
                        "manifest": item["manifest"], "digest": item["digest"],
                        "state": item["state"], "submitted_at": item["submitted_at"],
                        "reviewed_at": item["reviewed_at"],
                    } for item in records]
                    return await self._respond(send, 200, {"manifests": public_records})
                if method == "POST":
                    body = await self._body(receive)
                    if set(body) != {"manifest"}:
                        return await self._respond(send, 400, {"error": "invalid_body"})
                    record = await asyncio.to_thread(
                        self.agent_manifest_store.submit,
                        owner_id=user.user_id, manifest=body["manifest"],
                    )
                    return await self._respond(send, 201, {"manifest": record})
                return await self._respond(send, 405, {"error": "method_not_allowed"})

            manifest_match = re.fullmatch(
                re.escape(_AGENT_MANIFESTS_PATH) + r"/([A-Za-z0-9][A-Za-z0-9_.-]{0,79})/([0-9]{1,5}(?:[.][0-9]{1,5}){2})(?:/(review|revoke|audit))?",
                path,
            )
            if manifest_match is not None:
                if self.agent_manifest_store is None:
                    return await self._respond(send, 503, {"error": "agent_catalog_unavailable"})
                agent_id, version, operation = manifest_match.groups()
                if operation is None or operation == "audit":
                    if method != "GET":
                        return await self._respond(send, 405, {"error": "method_not_allowed"})
                    record = await asyncio.to_thread(
                        self.agent_manifest_store.get, agent_id=agent_id, version=version,
                    )
                    if record is None:
                        return await self._respond(send, 404, {"error": "not_found"})
                    can_read = (
                        record["state"] == "approved"
                        or record["owner_id"] == user.user_id
                        or self._has(user, "agents:manage")
                    )
                    if not can_read:
                        return await self._respond(send, 404, {"error": "not_found"})
                    if operation is None and record["state"] == "approved" and record["owner_id"] != user.user_id and not self._has(user, "agents:manage"):
                        record = {key: value for key, value in record.items() if key != "owner_id"}
                    if operation == "audit":
                        events = await asyncio.to_thread(
                            self.agent_manifest_store.audit, agent_id=agent_id, version=version,
                        )
                        return await self._respond(send, 200, {"events": list(events)})
                    return await self._respond(send, 200, {"manifest": record})
                if method != "POST":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                if not self._has(user, "agents:manage"):
                    return await self._respond(send, 403, {"error": "forbidden"})
                body = await self._body(receive)
                if operation == "review":
                    if set(body) != {"digest", "approve"} or type(body["approve"]) is not bool:
                        return await self._respond(send, 400, {"error": "invalid_body"})
                    record = await asyncio.to_thread(
                        self.agent_manifest_store.review,
                        reviewer_id=user.user_id, agent_id=agent_id, version=version,
                        expected_digest=body["digest"], approve=body["approve"],
                    )
                else:
                    if set(body) != {"digest"}:
                        return await self._respond(send, 400, {"error": "invalid_body"})
                    record = await asyncio.to_thread(
                        self.agent_manifest_store.revoke,
                        reviewer_id=user.user_id, agent_id=agent_id, version=version,
                        expected_digest=body["digest"],
                    )
                return await self._respond(send, 200, {"manifest": record})

            if path == _SPECIALIST_INCIDENT_SUBSCRIPTIONS_PATH:
                if self.specialist_incident_subscription_store is None:
                    return await self._respond(send, 503, {"error": "specialist_incident_subscriptions_unavailable"})
                if self.agent_manifest_store is None:
                    return await self._respond(send, 503, {"error": "agent_catalog_unavailable"})
                # The authenticated submitter of an approved manifest is the
                # only principal permitted to subscribe to that specialist.
                if method == "GET":
                    subscriptions = await asyncio.to_thread(
                        self.specialist_incident_subscription_store.list_subscriptions,
                        owner_id=user.user_id,
                    )
                    return await self._respond(send, 200, {"subscriptions": subscriptions})
                if method == "PUT":
                    body = await self._body(receive)
                    if (not isinstance(body, dict) or set(body) != {"agent_id", "enabled"}
                            or type(body.get("enabled")) is not bool):
                        return await self._respond(send, 400, {"error": "invalid_subscription"})
                    agent_id = body["agent_id"]
                    if not isinstance(agent_id, str) or not _AGENT_ID.fullmatch(agent_id):
                        return await self._respond(send, 400, {"error": "invalid_subscription"})
                    can_observe = await asyncio.to_thread(
                        self.agent_manifest_store.owner_can_observe_agent,
                        owner_id=user.user_id, agent_id=agent_id,
                    )
                    if body["enabled"] and not can_observe:
                        # Do not reveal whether another owner has submitted it.
                        return await self._respond(send, 404, {"error": "not_found"})
                    if not body["enabled"] and not can_observe:
                        existing = await asyncio.to_thread(
                            self.specialist_incident_subscription_store.list_subscriptions,
                            owner_id=user.user_id,
                        )
                        if agent_id not in {item["agent_id"] for item in existing}:
                            return await self._respond(send, 404, {"error": "not_found"})
                    subscription = await asyncio.to_thread(
                        self.specialist_incident_subscription_store.set_subscription,
                        owner_id=user.user_id, agent_id=agent_id, enabled=body["enabled"],
                    )
                    return await self._respond(send, 200, {"subscription": subscription})
                return await self._respond(send, 405, {"error": "method_not_allowed"})
            if path == _NOTIFICATION_PREFERENCES_PATH:
                # Any authenticated owner may manage only their own notification choices.
                if self.notification_preference_store is None:
                    return await self._respond(send, 503, {"error": "notification_preferences_unavailable"})
                if method == "GET":
                    preferences = await asyncio.to_thread(
                        self.notification_preference_store.preferences, owner_id=user.user_id,
                    )
                    return await self._respond(send, 200, {"preferences": preferences})
                if method == "PUT":
                    body = await self._body(receive)
                    if not isinstance(body, dict) or set(body) != {"channel", "enabled"}:
                        return await self._respond(send, 400, {"error": "invalid_preference"})
                    try:
                        preference = await asyncio.to_thread(
                            self.notification_preference_store.set_enabled,
                            owner_id=user.user_id, channel=body["channel"], enabled=body["enabled"],
                        )
                    except LookupError:
                        return await self._respond(send, 409, {"error": "authorized_channel_not_found"})
                    except (TypeError, ValueError):
                        return await self._respond(send, 400, {"error": "invalid_preference"})
                    return await self._respond(send, 200, {"preference": preference})
                return await self._respond(send, 405, {"error": "method_not_allowed"})
            if path == _PROVIDER_NOTIFICATIONS_PATH:
                if method != "GET":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                if not self._has(user, "agents:read"):
                    return await self._respond(send, 403, {"error": "forbidden"})
                if self.proactive_alert_store is None:
                    return await self._respond(send, 503, {"error": "provider_notifications_unavailable"})
                history = await asyncio.to_thread(
                    self.proactive_alert_store.notification_history,
                    owner_id=user.user_id, limit=100,
                )
                return await self._respond(send, 200, {"notifications": history})
            if path == _PROVIDER_ALERTS_PATH:
                if method != "GET":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                if not self._has(user, "agents:read"):
                    return await self._respond(send, 403, {"error": "forbidden"})
                if self.proactive_alert_store is None or self.provider_health_store is None:
                    return await self._respond(send, 503, {"error": "provider_alerts_unavailable"})
                providers = await asyncio.to_thread(self.provider_health_store.snapshot)
                for item in providers:
                    provider_id = item["provider_id"]
                    conditions = []
                    if item["probe_fresh"] is not True:
                        conditions.append(("provider_probe_stale", "Provider probe is missing or stale."))
                    if item["circuit_state"] in {"open", "half_open"}:
                        conditions.append((
                            "provider_circuit_open",
                            "Provider circuit is " + item["circuit_state"] + ".",
                        ))
                    if item["consecutive_failures"] >= 3:
                        conditions.append((
                            "provider_failures",
                            "Provider has at least three consecutive failures.",
                        ))
                    for category, message in conditions:
                        await asyncio.to_thread(
                            self.proactive_alert_store.observe,
                            owner_id=user.user_id, category=category, subject=provider_id,
                            message=message, notifications_enabled=False,
                        )
                alerts = await asyncio.to_thread(
                    self.proactive_alert_store.recent, owner_id=user.user_id, limit=100,
                )
                return await self._respond(send, 200, {"alerts": alerts})
            ack_match = re.fullmatch(
                re.escape(_PROVIDER_ALERTS_PATH) + r"/([a-f0-9]{64})/acknowledge", path,
            )
            if ack_match is not None:
                if method != "POST":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                if not self._has(user, "agents:read"):
                    return await self._respond(send, 403, {"error": "forbidden"})
                if self.proactive_alert_store is None:
                    return await self._respond(send, 503, {"error": "provider_alerts_unavailable"})
                acknowledged = await asyncio.to_thread(
                    self.proactive_alert_store.acknowledge,
                    owner_id=user.user_id, actor_id=user.user_id,
                    fingerprint=ack_match.group(1),
                )
                if acknowledged is None:
                    return await self._respond(send, 404, {"error": "alert_not_found"})
                return await self._respond(send, 200, {"alert": acknowledged})
            if path == _PROVIDER_HEALTH_PATH:
                if method != "GET":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                if not self._has(user, "agents:read"):
                    return await self._respond(send, 403, {"error": "forbidden"})
                if self.provider_health_store is None:
                    return await self._respond(send, 503, {"error": "provider_health_unavailable"})
                providers = await asyncio.to_thread(self.provider_health_store.snapshot)
                safe = [{
                    "provider_id": item["provider_id"],
                    "circuit_state": item["circuit_state"],
                    "probe_fresh": item["probe_fresh"],
                    "available": item["available"],
                    "consecutive_failures": item["consecutive_failures"],
                    "outcome_count": item["outcome_count"],
                    "success_rate": item["success_rate"],
                    "median_latency_ms": item["median_latency_ms"],
                } for item in providers]
                return await self._respond(send, 200, {"providers": safe})
            if path == _PREFIX + "/health":
                if method != "GET":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                if self.health_store is None:
                    return await self._respond(send, 503, {"error": "health_unavailable"})
                agents = await asyncio.to_thread(self.coordinator.list_agents, actor_id=user.user_id)
                health = await asyncio.to_thread(self.health_store.snapshot)
                by_id = {item["agent_id"]: item for item in health}
                merged = []
                for agent in agents:
                    item = by_id.get(agent["agent_id"], {
                        "agent_id": agent["agent_id"], "status": "unknown",
                        "last_seen_at": None, "active_workers": 0, "last_error_code": None,
                    })
                    merged.append({**item, "enabled": agent["enabled"]})
                return await self._respond(send, 200, {"agents": merged})
            if path == _PREFIX:
                if method == "GET":
                    if not self._has(user, "agents:read"):
                        return await self._respond(send, 403, {"error": "forbidden"})
                    agents = await asyncio.to_thread(self.coordinator.list_agents, actor_id=user.user_id)
                    return await self._respond(send, 200, {"agents": list(agents)})
                if method == "POST":
                    if not self._has(user, "agents:manage"):
                        return await self._respond(send, 403, {"error": "forbidden"})
                    body = await self._body(receive)
                    if set(body) != {"agent_id", "name", "capabilities", "action", "enabled"}:
                        return await self._respond(send, 400, {"error": "invalid_body"})
                    agent = self._agent(body)
                    await asyncio.to_thread(
                        self.coordinator.register_agent, actor_id=user.user_id, agent=agent
                    )
                    return await self._respond(send, 201, {"agent": self._agent_json(agent)})
                return await self._respond(send, 405, {"error": "method_not_allowed"})

            match = re.fullmatch(re.escape(_PREFIX) + r"/([A-Za-z0-9][A-Za-z0-9_.-]{0,79})/enabled", path)
            if match is None:
                return await self._respond(send, 404, {"error": "not_found"})
            if method != "PATCH":
                return await self._respond(send, 405, {"error": "method_not_allowed"})
            if not self._has(user, "agents:manage"):
                return await self._respond(send, 403, {"error": "forbidden"})
            body = await self._body(receive)
            if set(body) != {"enabled"} or type(body["enabled"]) is not bool:
                return await self._respond(send, 400, {"error": "invalid_body"})
            updated = await asyncio.to_thread(
                self.coordinator.set_agent_enabled, actor_id=user.user_id,
                agent_id=match.group(1), enabled=body["enabled"],
            )
            return await self._respond(send, 200, {"agent": self._agent_json(updated)})
        except KeyError:
            return await self._respond(send, 404, {"error": "not_found"})
        except PermissionError:
            return await self._respond(send, 403, {"error": "forbidden"})
        except AgentActivationConflict:
            return await self._respond(send, 409, {"error": "activation_conflict"})
        except AgentManifestConflict:
            return await self._respond(send, 409, {"error": "manifest_conflict"})
        except AgentPlanError:
            return await self._respond(send, 409, {"error": "registry_conflict"})
        except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 500, {"error": "internal_error"})

    @staticmethod
    def _has(user, permission):
        return permission in getattr(user, "permissions", frozenset())

    async def _user(self, scope):
        authorization_values = [
            value for key, value in scope.get("headers", [])
            if isinstance(key, bytes) and key.lower() == b"authorization"
            and isinstance(value, bytes)
        ]
        # ASGI permits repeated header fields. Never let dictionary overwrite
        # order choose which bearer identity is authenticated.
        if len(authorization_values) != 1:
            return None
        raw = authorization_values[0].decode("latin-1")
        scheme, sep, token = raw.partition(" ")
        if not sep or scheme.lower() != "bearer" or not token or len(token) > 256:
            return None
        return await asyncio.to_thread(self.auth.resolve_session, token)

    @staticmethod
    def _agent(body):
        agent_id, name, action = body["agent_id"], body["name"], body["action"]
        capabilities = body["capabilities"]
        enabled = body["enabled"]
        if not isinstance(agent_id, str) or not _AGENT_ID.fullmatch(agent_id):
            raise ValueError("invalid agent_id")
        if not isinstance(name, str) or not name.strip() or len(name) > 100 or "\x00" in name:
            raise ValueError("invalid name")
        if not isinstance(action, str) or action != "emit":
            raise ValueError("only emit action is supported")
        if (not isinstance(capabilities, list) or not 1 <= len(capabilities) <= 32
                or any(not isinstance(item, str) or not _CAPABILITY.fullmatch(item) for item in capabilities)
                or len(set(capabilities)) != len(capabilities)):
            raise ValueError("invalid capabilities")
        if type(enabled) is not bool:
            raise ValueError("enabled must be boolean")
        return SpecialistAgent(
            agent_id=agent_id, name=name.strip(), capabilities=frozenset(capabilities),
            action=action, permissions=frozenset(), enabled=enabled,
        )

    @staticmethod
    def _agent_json(agent):
        return {
            "agent_id": agent.agent_id, "name": agent.name, "action": agent.action,
            "capabilities": sorted(agent.capabilities), "enabled": agent.enabled,
        }

    @staticmethod
    async def _body(receive):
        chunks, size = [], 0
        while True:
            message = await receive()
            if message.get("type") != "http.request":
                continue
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > _MAX_BODY:
                raise ValueError("request body too large")
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        raw = b"".join(chunks)
        if not raw:
            raise ValueError("request body required")
        value = json.loads(raw.decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("JSON object required")
        return value

    @staticmethod
    async def _respond(send, status, payload):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers = [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store"),
            (b"x-content-type-options", b"nosniff"),
        ]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})
