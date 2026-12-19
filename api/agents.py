"""Authenticated specialist-agent registry control plane.

Registry writes are administrator-only. Operator access is read-only. The
registry remains owned by SpecialistAgentCoordinator; this API is an adapter,
not a second source of truth.
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from automation.agent_coordinator import AgentPlanError, SpecialistAgent, SpecialistAgentCoordinator
from automation.agent_catalog import AgentManifestConflict, AgentManifestStore
from automation.agent_activation import AgentActivationConflict, AgentActivationRegistry
from automation.agent_deployment import AgentDeploymentConflict, AgentDeploymentSupervisor

_PREFIX = "/v1/agents"
_AGENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
_CAPABILITY = _AGENT_ID
_AGENT_MANIFESTS_PATH = "/v1/agent-manifests"
_AGENT_DEPLOYMENTS_PATH = "/v1/agent-deployments"
_MAX_BODY = 8_000


def _reject_json_constant(_value):
    raise ValueError("non_finite_json_value")


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


class AuthenticatedAgentRegistryAPI:
    """ASGI registry API with explicit role/permission checks and bounded input."""

    def __init__(self, app, auth_service, coordinator: SpecialistAgentCoordinator,
                 health_store: Any | None = None,
                 agent_manifest_store: AgentManifestStore | None = None,
                 agent_activation_registry: AgentActivationRegistry | None = None,
                 agent_deployment_supervisor: AgentDeploymentSupervisor | None = None):
        if not isinstance(coordinator, SpecialistAgentCoordinator):
            raise TypeError("coordinator must be a SpecialistAgentCoordinator")
        if health_store is not None and not callable(getattr(health_store, "snapshot", None)):
            raise TypeError("health_store must provide snapshot()")
        self.app, self.auth, self.coordinator = app, auth_service, coordinator
        self.health_store = health_store
        if agent_manifest_store is not None and not isinstance(agent_manifest_store, AgentManifestStore):
            raise TypeError("agent_manifest_store must be an AgentManifestStore")
        if agent_activation_registry is not None and not isinstance(agent_activation_registry, AgentActivationRegistry):
            raise TypeError("agent_activation_registry must be an AgentActivationRegistry")
        if (agent_manifest_store is not None and agent_activation_registry is not None
                and agent_activation_registry.catalog is not agent_manifest_store):
            raise ValueError("agent_activation_registry must use the configured agent_manifest_store")
        if agent_deployment_supervisor is not None and not isinstance(agent_deployment_supervisor, AgentDeploymentSupervisor):
            raise TypeError("agent_deployment_supervisor_invalid")
        if agent_deployment_supervisor is not None:
            if agent_activation_registry is None or (
                agent_deployment_supervisor.activation_registry is not agent_activation_registry
            ):
                raise ValueError("agent_deployment_supervisor_dependencies_mismatch")
            if health_store is None:
                health_store = agent_deployment_supervisor.health_store
            elif agent_deployment_supervisor.health_store is not health_store:
                raise ValueError("agent_deployment_supervisor_dependencies_mismatch")
        self.health_store = health_store
        self.agent_deployment_supervisor = agent_deployment_supervisor
        self.agent_activation_registry = agent_activation_registry
        self.agent_manifest_store = (
            agent_manifest_store if agent_manifest_store is not None
            else (agent_activation_registry.catalog if agent_activation_registry is not None else None)
        )

    def __getattr__(self, name):
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "/")
        if (path != _PREFIX and not path.startswith(_PREFIX + "/")
                and path != _AGENT_MANIFESTS_PATH
                and not path.startswith(_AGENT_MANIFESTS_PATH + "/")
                and path != "/v1/agent-activations"
                and not path.startswith("/v1/agent-activations/")
                and path != _AGENT_DEPLOYMENTS_PATH
                and not path.startswith(_AGENT_DEPLOYMENTS_PATH + "/")):
            await self.app(scope, receive, send)
            return
        try:
            user = await self._user(scope)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            method = scope.get("method", "GET").upper()
            if path == _AGENT_DEPLOYMENTS_PATH:
                if self.agent_deployment_supervisor is None:
                    return await self._respond(send, 503, {"error": "agent_deployment_unavailable"})
                if method != "GET":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                if not self._has(user, "agents:read"):
                    return await self._respond(send, 403, {"error": "forbidden"})
                states = await asyncio.to_thread(
                    self.agent_deployment_supervisor.reconcile_all, limit=200,
                )
                return await self._respond(send, 200, {"deployments": list(states)})
            deployment_match = re.fullmatch(
                re.escape(_AGENT_DEPLOYMENTS_PATH)
                + r"/([A-Za-z0-9][A-Za-z0-9_.-]{0,79})(?:/(audit))?",
                path,
            )
            if deployment_match is not None:
                if self.agent_deployment_supervisor is None:
                    return await self._respond(send, 503, {"error": "agent_deployment_unavailable"})
                agent_id, operation = deployment_match.groups()
                if method == "GET":
                    if not self._has(user, "agents:read"):
                        return await self._respond(send, 403, {"error": "forbidden"})
                    if operation == "audit":
                        events = await asyncio.to_thread(
                            self.agent_deployment_supervisor.audit, agent_id=agent_id,
                        )
                        return await self._respond(send, 200, {"events": list(events)})
                    state = await asyncio.to_thread(
                        self.agent_deployment_supervisor.reconcile, agent_id=agent_id,
                    )
                    return await self._respond(send, 200, {"deployment": state})
                if operation is not None or method != "PUT":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                if not self._has(user, "agents:manage"):
                    return await self._respond(send, 403, {"error": "forbidden"})
                body = await self._body(receive)
                desired_state = body.get("desired_state")
                if desired_state == "active":
                    if set(body) != {"desired_state", "expected_generation", "version", "digest"}:
                        return await self._respond(send, 400, {"error": "invalid_body"})
                    result = await asyncio.to_thread(
                        self.agent_deployment_supervisor.set_desired,
                        actor_id=user.user_id, agent_id=agent_id,
                        desired_state=desired_state,
                        expected_generation=body["expected_generation"],
                        version=body["version"], digest=body["digest"],
                    )
                elif desired_state == "stopped":
                    if set(body) != {"desired_state", "expected_generation"}:
                        return await self._respond(send, 400, {"error": "invalid_body"})
                    result = await asyncio.to_thread(
                        self.agent_deployment_supervisor.set_desired,
                        actor_id=user.user_id, agent_id=agent_id,
                        desired_state=desired_state,
                        expected_generation=body["expected_generation"],
                    )
                else:
                    return await self._respond(send, 400, {"error": "desired_state_invalid"})
                return await self._respond(send, 200, {"desired": result})
            activation_match = re.fullmatch(
                r"/v1/agent-activations/([A-Za-z0-9][A-Za-z0-9_.-]{0,79})(?:/(rollback|audit))?",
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
                    if not self._has(user, "agents:read"):
                        return await self._respond(send, 403, {"error": "forbidden"})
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
                re.escape(_AGENT_MANIFESTS_PATH)
                + r"/([A-Za-z0-9][A-Za-z0-9_.-]{0,79})/([0-9]{1,5}(?:[.][0-9]{1,5}){2})(?:/(review|revoke|audit))?",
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
                    is_owner = record["owner_id"] == user.user_id
                    is_admin = self._has(user, "agents:manage")
                    can_read = is_owner or is_admin or (
                        record["state"] == "approved" and self._has(user, "agents:read")
                    )
                    if not can_read:
                        return await self._respond(send, 404, {"error": "not_found"})
                    if operation == "audit":
                        events = await asyncio.to_thread(
                            self.agent_manifest_store.audit, agent_id=agent_id, version=version,
                        )
                        return await self._respond(send, 200, {"events": list(events)})
                    if record["state"] == "approved" and not is_owner and not is_admin:
                        record = {key: value for key, value in record.items() if key != "owner_id"}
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
        except AgentDeploymentConflict:
            return await self._respond(send, 409, {"error": "deployment_conflict"})
        except AgentActivationConflict:
            return await self._respond(send, 409, {"error": "activation_conflict"})
        except (AgentPlanError, AgentManifestConflict):
            return await self._respond(send, 409, {"error": "registry_conflict"})
        except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError, RecursionError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 500, {"error": "internal_error"})

    @staticmethod
    def _has(user, permission):
        return permission in getattr(user, "permissions", frozenset())

    async def _user(self, scope):
        authorization = [
            value for key, value in scope.get("headers", [])
            if isinstance(key, bytes) and key.lower() == b"authorization"
            and isinstance(value, bytes)
        ]
        if len(authorization) != 1:
            return None
        raw = authorization[0].decode("latin-1")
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
        value = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
        if not isinstance(value, dict):
            raise ValueError("JSON object required")
        return value

    @staticmethod
    async def _respond(send, status, payload):
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        headers = [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store"),
            (b"x-content-type-options", b"nosniff"),
        ]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})
