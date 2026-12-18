# Production security bootstrap

Yuki's canonical web launcher has two composition modes.

- **Local development:** loopback-only operation may use the existing local composition. Guarded tools remain deny-by-default unless a trusted local tool protocol is explicitly injected.
- **Production/public:** setting `YUKI_ENVIRONMENT=production`, setting `YUKI_WEB_ALLOW_PUBLIC_BIND=true`, passing a non-loopback `YUKI_WEB_HOST`, or explicitly supplying a `ProductionSecurityContext` activates strict composition. The launcher refuses to load application configuration or initialize providers unless its trusted host caller passes a validated `ProductionSecurityContext`.

The context must be assembled by deployment-owned bootstrap code. It contains one shared AuthorizationGateway backed by a durable SQLiteAuthorizationAuditLog, trusted actor and workload identity resolvers, and an exact policy revision. It must not be populated from environment variables, YAML, prompts, model output, task payloads, or request bodies.

Strict web mode currently enables owner-scoped chat and provider selection through the shared gateway. It wraps each owner's direct model invocation and guarded-tool runtime with the same gateway, authenticated principal and policy revision. It deliberately does not compose memory/learning APIs, income opportunities, device inference, OAuth/MCP, evaluation, hosted specialist workers, event inbox, or sandbox execution yet; those surfaces are rejected/omitted until their resource-owning boundaries use the same central authorization and durable audit. Tool execution remains empty/deny-by-default in this strict web MVP. Local development mode retains the wider existing capability set.

The command-line web entrypoint does not manufacture a security context from environment variables. A deployment must import `api.launcher.create_app` from trusted host bootstrap code and pass the context explicitly. Starting the canonical web command in production/public mode without that bootstrap fails closed before loading config or initializing providers.

## Trusted host bootstrap factory

The repository now provides `api.production_bootstrap.build_production_security_context()`
as the common composition point for a deployment-owned host bootstrap. It creates
the durable local authorization audit writer and gateway, then validates them
through `ProductionSecurityContext`. The host must still inject:

- A real policy implementation whose revision is managed by the deployment.
- Actor and workload identity resolvers backed by the trusted authentication /
  workload-credential systems (never request fields or environment-supplied IDs).
- An independently administered `AuthorizationAuditAnchor` implementation.
- An absolute, private persistent path for the local audit database.

Example host composition (the anchor and identity resolver implementations are
deployment-owned and intentionally not fabricated by this package):

```python
from api.launcher import create_app
from api.production_bootstrap import build_production_security_context

security = build_production_security_context(
    audit_database_path="/var/lib/yuki/authorization-audit.sqlite3",
    policy=deployment_policy,
    principal_for_actor=trusted_actor_resolver,
    principal_for_worker=trusted_worker_resolver,
    policy_revision=deployment_policy.revision,
    audit_anchor=independent_anchor,
)
app = create_app(production_security=security)
```

The factory refuses relative audit paths and unprovisioned/mismatched/stale
anchors. It does not create or reset an anchor, bootstrap credentials, start the
ASGI server, publish checkpoints, or start specialist workers. The host must
supervise `security.audit_maintenance().run_once()` independently and must
alert on failure. This is a reusable composition seam, not a complete OCI
deployment: no production anchor backend, identity provider, policy package,
TLS proxy, systemd unit, or secret provisioning is bundled here.

## Independent audit checkpoint and readiness requirements

Strict production security now requires a host-supplied independent AuthorizationAuditAnchor. The local SQLite authorization audit remains hash chained, but the external anchor protects the retained prefix against privileged local rewrite or truncation. Production bootstrap verifies the anchor and chain before accepting the security context and rechecks both integrity and checkpoint freshness through verify_audit_integrity().

The host must operate AuthorizationAuditCheckpointPublisher as a separately supervised scheduled job, with an independently administered, durable monotonic compare-and-set anchor. The in-memory anchor used in tests is not a production implementation. The default freshness budget is 300 seconds.

Strict API runtimes expose GET /health/ready. It re-verifies audit integrity and checkpoint freshness on every request, returns 200 only for a valid audit state, and otherwise returns a generic 503 without leaking exception details. This is an audit-integrity readiness signal only; deployment must separately check policy, identity, storage, provider and external anchor health.

## Scheduled audit maintenance

The deployment scheduler should invoke `production_security.audit_maintenance().run_once()` on a monitored interval. This job is bound to the exact durable audit writer and independent anchor held by the validated production security context. The bounded job verifies the local chain and current external checkpoint before publishing a newer head, then re-reads and verifies the exact event ID and hash. An unchanged head is not republished merely to refresh its timestamp. Exceptions must fail the scheduled job and trigger alerting; do not mark the cycle healthy when the anchor is unavailable. Anchor adapters must durably enforce monotonic event IDs, reject conflicting hashes for an existing event ID, and make identical checkpoint publication idempotent. Initial anchor provisioning remains a separate operator-controlled step.

## Separate specialist worker deployment boundary

The hosted web runtime does not start specialist workers. A deployment host may separately compose the activation-enforced worker through build_specialist_worker_deployment, but composition now rejects a TaskRuntime that relies only on a worker ID or legacy authorization callback. It requires the same central AuthorizationGateway and exact policy revision, a workload credential verifier and audience, a DelegationAuthority sharing the workflow SQLite transaction domain with delegation enforcement enabled, and a host-injected credential provider that obtains the current task lease and issues a fresh one-use, task/action/lease-generation-bound credential for each renewal, completion and failure. The deployment must supply a real independently managed signing-key provider, issuer identity source, lease authority, revocation/replay state adapter and isolated OS process adapter. The test verifier, in-memory process adapter and local SQLite state are not multi-host production infrastructure. Constructing the deployment does not start it; start/stop remain explicit host operations.
