# Production security bootstrap

Yuki's canonical web launcher has two composition modes.

- **Local development:** loopback-only operation may use the existing local composition. Guarded tools remain deny-by-default unless a trusted local tool protocol is explicitly injected.
- **Production/public:** setting `YUKI_ENVIRONMENT=production`, setting `YUKI_WEB_ALLOW_PUBLIC_BIND=true`, passing a non-loopback `YUKI_WEB_HOST`, or explicitly supplying a `ProductionSecurityContext` activates strict composition. The launcher refuses to load application configuration or initialize providers unless its trusted host caller passes a validated `ProductionSecurityContext`.

The context must be assembled by deployment-owned bootstrap code. It contains one shared AuthorizationGateway backed by a durable SQLiteAuthorizationAuditLog, trusted actor and workload identity resolvers, and an exact policy revision. It must not be populated from environment variables, YAML, prompts, model output, task payloads, or request bodies.

Strict web mode currently enables owner-scoped chat and provider selection through the shared gateway. It wraps each owner's direct model invocation and guarded-tool runtime with the same gateway, authenticated principal and policy revision. It deliberately does not compose memory/learning APIs, income opportunities, device inference, OAuth/MCP, evaluation, hosted specialist workers, event inbox, or sandbox execution yet; those surfaces are rejected/omitted until their resource-owning boundaries use the same central authorization and durable audit. Tool execution remains empty/deny-by-default in this strict web MVP. Local development mode retains the wider existing capability set.

The command-line web entrypoint does not manufacture a security context from environment variables. A deployment must import `api.launcher.create_app` from trusted host bootstrap code and pass the context explicitly. Starting the canonical web command in production/public mode without that bootstrap fails closed before loading config or initializing providers.

## Independent audit checkpoint and readiness requirements

Strict production security now requires a host-supplied independent AuthorizationAuditAnchor. The local SQLite authorization audit remains hash chained, but the external anchor protects the retained prefix against privileged local rewrite or truncation. Production bootstrap verifies the anchor and chain before accepting the security context and rechecks both integrity and checkpoint freshness through verify_audit_integrity().

The host must operate AuthorizationAuditCheckpointPublisher as a separately supervised scheduled job, with an independently administered, durable monotonic compare-and-set anchor. The in-memory anchor used in tests is not a production implementation. The default freshness budget is 300 seconds.

Strict API runtimes expose GET /health/ready. It re-verifies audit integrity and checkpoint freshness on every request, returns 200 only for a valid audit state, and otherwise returns a generic 503 without leaking exception details. This is an audit-integrity readiness signal only; deployment must separately check policy, identity, storage, provider and external anchor health.

## Scheduled audit maintenance

The deployment scheduler should invoke `AuthorizationAuditCheckpointPublisher(audit_log, anchor).run_once()` on a monitored interval. The bounded job verifies the local chain and current external checkpoint before publishing, publishes a newer head or refreshes an unchanged head, then verifies the result. Exceptions must fail the scheduled job and trigger alerting; do not mark the cycle healthy when the anchor is unavailable. Anchor adapters must durably enforce monotonic event IDs, reject conflicting hashes for an existing event ID, and make identical checkpoint publication idempotent. Initial anchor provisioning remains a separate operator-controlled step.
