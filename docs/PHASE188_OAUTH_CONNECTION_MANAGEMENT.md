# Phase 188 — Authenticated OAuth connection management

## Delivered

- Add a SQLite registry containing only owner/provider/account identifiers, granted scopes and connection timestamps. No access or refresh tokens are stored in this registry.
- Add authenticated GET /v1/integrations/oauth/connections to list the current owner's connections.
- Add authenticated DELETE /v1/integrations/oauth/connections/{provider_id}/{account_id} to initiate owner-authorized disconnect.
- Resolve disconnect services from trusted host configuration, never request-supplied endpoints.
- Preserve local credential deletion semantics when remote provider revocation is unavailable; report remote revocation separately.
- Add tests for owner isolation, non-secret projections, successful local disconnect, remote revocation failure, and failed disconnect handling.

## Explicitly not included

This phase does not expose authorization initiation/callback endpoints, provider discovery, or arbitrary provider configuration. The host must register a connection after completing the trusted OAuth authorization flow and provide a trusted provider-specific disconnect service resolver. No model-controlled provider IDs, URLs, credentials, or tool permissions are accepted.

## API

- GET /v1/integrations/oauth/connections
- DELETE /v1/integrations/oauth/connections/{provider_id}/{account_id}

All responses are no-store. Authentication uses the existing Yuki owner session.


## Workspace boundary

OAuth connections remain personal and are partitioned by the authenticated user's ID. Workspace membership does not grant access to another member's OAuth connections, tokens, scopes, authorization transactions, or disconnect operations. The current API does not accept a workspace selector; list and disconnect always resolve against the authenticated user. MCP discovery and tool-policy management likewise continue to use that personal OAuth connection owner.

A future shared-integration feature must be a separate, explicit capability: it needs workspace-owned credential records, workspace-scoped authorization actions, an owner/admin-only credential lifecycle, member-safe metadata projections, consent and audit semantics, and migration/rollback tests. Do not implement it by substituting a caller-supplied workspace ID for the authenticated owner ID.
