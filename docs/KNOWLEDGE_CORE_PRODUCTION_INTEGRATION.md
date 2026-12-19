# Knowledge Core production integration contract

This document describes the deployment-owned work required before enabling Knowledge search in a production Yuki web service. The feature is implemented behind a strict host-composition seam; a unit-tested adapter is not evidence that a deployment has supplied trustworthy storage, workspace, parser, or mount dependencies.

## Runtime boundary

The strict web launcher accepts `knowledge_tool_runtime_for_owner(owner_id)` only when a trusted `ProductionSecurityContext` is present. For every authenticated owner, the launcher checks that the returned `GuardedToolRuntime`:

- uses the exact same central `AuthorizationGateway` as the web runtime;
- is bound to the authenticated human `Principal`, not a model-supplied owner ID;
- carries the current policy revision;
- exposes exactly one `knowledge_search` tool, classified as context-required;
- does not expose legacy or unrestricted tools.

The API publishes a fixed `knowledge_search` schema with only `query` and bounded `limit` arguments. Owner, workspace, source, scope, and filesystem selectors are not model-controlled arguments. The handler rejects direct calls without a trusted `ToolExecutionContext`.

## Deployment prerequisites

Before constructing the per-owner runtime, the deployment must provide all of the following:

1. **Private Knowledge database.** Apply the supported migrations to schema version 4. Use a private data directory, enable SQLite foreign keys on every connection, and verify the connection is idle at composition time. Do not share one SQLite connection concurrently between request threads.
2. **Fresh connection factory.** Authorization callbacks must open a new connection for each operation and close it in a `finally` block. Do not pass a connection, database path, or workspace ID from model arguments.
3. **Trusted identity and workspace resolution.** Resolve the live session through the authenticated auth service, require the same human actor as the request context, and resolve that actor's unique active workspace from the authorization database. Reject workload principals and ambiguous memberships.
4. **Trusted filesystem root.** Map the authenticated workspace ID to a configured workspace root using deployment-owned configuration. The resolver must never accept a model-provided path. Validate the actual mount topology outside the model/tool request and only set `trusted_mount_topology=True` when that validation has succeeded.
5. **Source integrity and parser verification.** Use the secure POSIX source reader/verifier supported by the current implementation. Inject a parser/chunker verification callback that independently validates the exact source bytes, parser identity/version, chunk ordinals, text hashes, and byte offsets before a generation can be activated.
6. **Durable authorization audit.** Supply an audit writer that persists allowed and denied Knowledge access decisions. Audit failure must fail closed; do not silently fall back to an in-memory logger.
7. **Per-request repository lifecycle.** The `repository_for_workspace` callback must return a repository backed by a request-safe connection lifecycle. Do not cache a mutable SQLite connection across concurrent requests.

## Composition sequence

1. Build the shared `ProductionSecurityContext` from the deployment's trusted principal resolvers, central gateway, policy revision source, and independently anchored audit writer.
2. Run and verify Knowledge schema migrations before starting the API service.
3. Construct `build_sqlite_knowledge_authorization_callbacks(connection_factory)` using the private migrated database.
4. Construct `build_knowledge_core_read_dependencies(...)` with the authenticated session resolver, fresh membership checks, durable audit callback, fixed workspace-root resolver, current policy resolver, parser verifier, and host-validated mount topology.
5. For each authenticated owner, call `build_production_knowledge_tool_runtime(...)` with that owner's trusted ID, the same auth service and `ProductionSecurityContext`, the database-backed workspace resolver, and the request-safe repository factory.
6. Supply that factory as `knowledge_tool_runtime_for_owner` to `api.launcher.create_app`. Never share one owner's guarded runtime with another owner.
7. Run authenticated API tests against the real deployment composition, including cross-owner denial, workload-principal denial, revoked session during retrieval, changed policy revision during retrieval, missing source grants, source replacement, parser mismatch, audit outage, and workspace path/symlink/reparse-point attacks.

## Request and evidence behavior

- The handler accepts only JSON `query` and optional `limit`; duplicate keys, extra selectors, invalid types, and oversized values are rejected.
- The live session and authorization version are checked before and after repository access. The central policy revision and authenticated principal are rechecked after retrieval.
- Search returns only activated/published generations authorized for the current owner and workspace.
- Retrieved text is untrusted evidence, bounded before it is returned to the model. Citations are generated only for excerpts actually included in the response.
- Citation metadata is provenance, not an access token. Citation rendering or opening a source must perform a fresh authorization check; a citation ID alone never grants file access.
- Any dependency, authorization, parser, source-integrity, or audit error returns a generic denial and must not expose exception details or source text.

## Release gate

Keep Knowledge search disabled in production until all deployment prerequisites are supplied and the end-to-end tests above pass on the actual Linux/OCI deployment. The current repository contains the strict adapter and composition hooks; it does not, by itself, prove that a deployment has a private migrated database, trusted mount attestation, production parser verifier, or real owner-scoped repository factory.

Do not weaken strict-mode checks to make a deployment start. Missing trust anchors are deployment blockers, not optional features.
