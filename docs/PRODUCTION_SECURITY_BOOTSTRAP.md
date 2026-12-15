# Production security bootstrap

Yuki's canonical web launcher has two composition modes.

- **Local development:** loopback-only operation may use the existing local composition. Guarded tools remain deny-by-default unless a trusted local tool protocol is explicitly injected.
- **Production/public:** setting `YUKI_ENVIRONMENT=production`, setting `YUKI_WEB_ALLOW_PUBLIC_BIND=true`, passing a non-loopback `YUKI_WEB_HOST`, or explicitly supplying a `ProductionSecurityContext` activates strict composition. The launcher refuses to load application configuration or initialize providers unless its trusted host caller passes a validated `ProductionSecurityContext`.

The context must be assembled by deployment-owned bootstrap code. It contains one shared AuthorizationGateway backed by a durable SQLiteAuthorizationAuditLog, trusted actor and workload identity resolvers, and an exact policy revision. It must not be populated from environment variables, YAML, prompts, model output, task payloads, or request bodies.

Strict web mode currently enables owner-scoped chat and provider selection through the shared gateway. It wraps each owner's direct model invocation and guarded-tool runtime with the same gateway, authenticated principal and policy revision. It deliberately does not compose memory/learning APIs, income opportunities, device inference, OAuth/MCP, evaluation, hosted specialist workers, event inbox, or sandbox execution yet; those surfaces are rejected/omitted until their resource-owning boundaries use the same central authorization and durable audit. Tool execution remains empty/deny-by-default in this strict web MVP. Local development mode retains the wider existing capability set.

The command-line web entrypoint does not manufacture a security context from environment variables. A deployment must import `api.launcher.create_app` from trusted host bootstrap code and pass the context explicitly. Starting the canonical web command in production/public mode without that bootstrap fails closed before loading config or initializing providers.
