Typed execution callbacks require a lowercase 64-character SHA-256 argument digest; the legacy three-argument callable interface remains available but is explicitly outside this guarantee. The digest canonicalization matches the structured execution ledger's JSON payload hashing (sorted keys, compact separators, UTF-8, non-finite numbers rejected), enabling a future exact join once execution and call identifiers are propagated through the MCP runtime.

For typed `MCPExecutionAudit` callbacks, each lifecycle event also stores the SHA-256 digest of the canonical JSON arguments. The digest is included in the approval audit event hash chain and is repeated on the start and terminal/unknown event, binding the audited invocation to one exact argument object without persisting the arguments themselves. Legacy three-argument callbacks remain supported but do not provide this payload-correlation guarantee.

# Phase 196 — MCP execution lifecycle audit

## Delivered

- Extend the existing SQLite approval audit event vocabulary with execution_started, outcome_unknown, executed and execution_failed.
- Add MCPToolPolicyAudit and MCPExecutionAudit adapters that records event type, hashed owner, hashed per-invocation correlation ID, timestamp, hash-chain links, and bounded provider/account/tool identity.
- Do not persist arguments, credentials, remote results, or raw owner identifiers.
- Make policy-bound OAuth MCP client construction require an execution-audit callback.
- Emit execution_started durably before dispatch. If that audit write fails, do not send the remote call.
- Emit executed only after a valid success response. JSON-RPC error envelopes and MCP tool-level `isError` results are recorded as `outcome_unknown`, because either may occur after a partial external side effect.
- Classify transport/protocol ambiguity after dispatch as outcome_unknown; do not retry.
- Bind all lifecycle events to a random per-invocation ID.

## Semantics

Approval is an authorization decision, not execution success. execution_started means Yuki durably recorded intent immediately before dispatch. executed means a valid success response was received and the completion audit was persisted. A transport loss, malformed response, JSON-RPC error envelope, MCP tool-level `isError` result, or other ambiguous post-dispatch exception is outcome_unknown. Yuki must not automatically retry unknown outcomes; an operator must reconcile the provider state before deciding what to do next. An MCP tool-level `isError` result is not returned to the caller as an ordinary successful tool result: after the unknown outcome is durably recorded, the client raises a reconciliation-required error so dependent automation cannot mistake the provider's error payload for a completed operation.

A durable audit failure after a remote success response means the caller receives an error rather than a success claim; operators must reconcile the remote account before retrying.

## Scope

This phase adds lifecycle instrumentation at the MCP client boundary. It does not connect any provider, activate tools, implement provider-specific idempotency, or make income actions autonomous. External write and financial actions still require owner approval and platform-specific terms compliance.

## Validation

CI is authoritative. No local test execution is claimed.


### Structured execution correlation

MCP tool calls may now receive an optional structured execution_id and call_id pair. When supplied, both identifiers are validated and persisted on every lifecycle event, alongside the canonical argument digest, as part of the tamper-evident audit hash. Supplying only one identifier is rejected before dispatch. This creates an auditable identity bridge point; callers must still pass the same identifiers to the structured execution ledger, and recovery must compare the ledger record against the audited pair before making a decision.


### Durable MCP ledger integration

The policy-bound MCP runtime can now receive the application's shared SQLite tool execution ledger. API runtime composition binds the same ledger before clients are created. A ledger-enabled MCP client requires caller-supplied structured execution and call identifiers, persists the prepared/claimed/started lifecycle before network dispatch, records uncertain outcomes as unknown, and commits bounded successful output before releasing it. The canonical argument digest is checked against both stores. Existing installations without an application ledger retain the compatibility path; this integration is active when the API runtime receives a configured ledger. Recovery candidates now expose the identifiers and digest from the original audited start event, and the trusted recovery resolver must agree with those values.


### Local MCP skill dispatch boundary

The local `MCPPluginSkill` now receives a private SQLite execution ledger and approval-audit log from `SkillRegistry.defaults` whenever MCP servers are configured. By default, the stores live under the workspace's `.yuki_state` directory. Hosts that intentionally share one execution authority across CLI/API processes can pass `mcp_state_dir` to `SkillRegistry.defaults` or set `YUKI_MCP_EXECUTION_STATE_DIR` to the same protected absolute directory used by the API runtime. Both processes must point to the same files; merely using the same workspace name or separate SQLite files does not create a shared authority. SQLite deployment remains single-host and requires coordinated backup, locking, and shutdown ownership. The skill generates a fresh execution_id/call_id pair in trusted host code only after exact tool confirmation; these fields are never accepted from skill/model arguments. The resulting client requires the typed audit adapter and the durable ledger. If the host has not configured both stores, discovery remains available but tool invocation fails closed. This closes the previous direct-client bypass for the local skill path; the API policy-bound runtime remains a separate owner-scoped integration.


### Recovery scanner composition

Both MCP entrypoints now expose a recovery scanner bound to the exact audit and execution-ledger instances used for dispatch. The local skill registry composes its scanner alongside the private workspace stores. The policy-bound API runtime composes the scanner from its own audit log when a ledger is injected or bound. MCP audit skill identifiers contain a SHA-256 digest of the exact tool name and a separate non-reversible provider/account scope digest; recovery verifies the tool digest against the ledger record and checks the audited execution ID, call ID, and payload digest. Generic approval/workflow recovery still requires its explicit trusted binding resolver. This avoids guessing generic multi-call execution mappings from MCP-specific metadata.


### Mandatory API policy-bound execution ledger

The OAuth/policy-bound MCP runtime now refuses to create a dispatch-capable client unless a durable SQLite execution ledger has been injected or bound by the application. Discovery and policy inspection remain available without a ledger, but tool invocation cannot proceed through the compatibility-only path. API deployments must configure `tool_execution_ledger_path` or inject the application's shared ledger before creating MCP clients. This is a fail-closed runtime guard; it does not automatically coordinate separate processes unless they are configured to use the same protected database files.


### Distinct durable store files

The policy registry, approval audit log, and tool execution ledger must use distinct SQLite database paths. The MCP runtime rejects aliased paths during startup so migrations and transaction/failure domains cannot silently overlap. They may reside in the same protected state directory, but each authority owns its own database file.


### API startup recovery integration

When an API host composes an MCP runtime with the shared tool execution ledger, it now passes that runtime's exact MCP recovery scanner into the conversation application lifecycle. ASGI startup refreshes both the primary approval recovery scanner and the MCP-specific scanner. MCP candidates are retained separately as metadata for operator reconciliation; startup never replays or retries an ambiguous remote call. The scanner is required to reference the exact same ledger object as the API runtime.


### Owner-isolated MCP recovery API

The authenticated endpoint `GET /v1/integrations/mcp/recovery` lists only MCP recovery candidates whose audit actor digest matches the authenticated administrator's own account. `POST /v1/integrations/mcp/recovery/{pending_id_hash}/{started_event_id}` accepts an explicit decision and reason. Cross-owner candidate identifiers return not-found, non-admin sessions are denied, duplicate JSON keys are rejected, and the body is bounded. Final `executed` and `not_executed` decisions remain constrained by the scanner's exact durable ledger checks; `unresolved` preserves the fence. These endpoints append audit resolution metadata only and never dispatch or retry remote work. Responses omit actor, execution, and call identifiers.


### Provider-native receipts required for final MCP reconciliation

A local execution ledger proves Yuki's recorded dispatch lifecycle, not the remote provider's resulting state. Final MCP decisions (`executed` or `not_executed`) therefore require a host-injected `provider_receipt_verifier` on `ApprovalRecoveryScanner`. The verifier must validate the provider's native receipt/signature and bind it to the exact provider account, tool operation, target resource, and requested outcome; it returns only the normalized attestation fields `provider_id`, `account_id`, `receipt_id`, `outcome`, and `verified_at`. Yuki hashes that attestation into the existing audit event `payload_hash`, which is covered by the audit hash chain. Raw receipts are never included in audit events; when durable recovery is enabled, the opaque signed envelope is stored separately in the protected provider-receipt evidence database. Without a configured verifier, final MCP decisions fail closed; administrators can still mark a candidate `unresolved`. Generic non-MCP recovery retains its existing ledger-based policy. The API runtime can now provision the verifier when both the receipt-store path and host secret references are supplied. Final MCP reconciliation remains unavailable until a compatible provider emits the signed receipt contract and the deployment provisions its matching account-specific public key.


### Host-pinned Ed25519 provider receipt verifier

Yuki now includes `core.mcp_provider_receipts.Ed25519MCPProviderReceiptVerifier`, a concrete cryptographic verifier suitable for providers that issue signed execution receipts. The deployment must pin each provider/account Ed25519 public key as raw 32-byte material and inject the verifier into `MCPRuntimeService(provider_receipt_verifier=...)`; the runtime binds that exact verifier to its recovery scanner. Private signing keys remain with the provider and are never stored by Yuki.

The submitted receipt is a JSON envelope with exactly `claims` and `signature`. Claims are exactly `provider_id`, `account_id`, `receipt_id`, `execution_id`, `call_id`, `tool_hash`, `payload_hash`, `outcome`, and timezone-aware `issued_at`. The signature is unpadded base64url Ed25519 over canonical UTF-8 JSON claims (sorted keys, compact separators, no ASCII escaping). Verification binds provider/account to the candidate's recorded scope digest and binds execution ID, call ID, tool hash, payload hash, and requested outcome to the original audit/ledger identity. Duplicate JSON keys, unknown/missing claims, untrusted account keys, mismatched identities, invalid signatures, and timestamps beyond the configured future clock-skew window are rejected. The resulting normalized attestation digest is appended to the tamper-evident recovery audit event; the raw receipt is not persisted.

This is a signed-receipt protocol adapter, not an integration with a named commercial provider. A provider must actually issue receipts conforming to this contract, and the deployment must securely provision its account-specific public key. Until then, final MCP reconciliation correctly remains disabled; do not fabricate receipts or treat ordinary API responses as signed evidence.


### MCP HTTP receipt transport boundary

The MCP HTTP client now recognizes the optional `MCP-Execution-Receipt` response header on `tools/call` responses. If configured, a host-owned `provider_receipt_sink` receives the bounded opaque receipt together with the exact Yuki-generated execution ID and call ID. The sink is propagated through `MCPRuntimeService` and the OAuth connection manager; its callback is bound to the authenticated owner, provider, and account by trusted runtime code. A missing header creates no evidence. Invalid/oversized headers or sink persistence failures fail the tool call closed; the ledger remains uncertain and the client does not retry. The sink must persist receipts in a protected, durable store and make them available to the authenticated recovery workflow; it must never trust receipt contents until the Ed25519 verifier validates them. This transport header is a Yuki adapter contract, not a standard MCP protocol guarantee. A provider that does not implement it needs a separately authenticated status/receipt adapter; transport timeouts cannot be upgraded into proof of non-execution.

The verifier also requires a host-provided durable atomic replay guard keyed by provider, account, and receipt ID. It rejects receipts older than the configured maximum age (24 hours by default) or too far in the future; the replay guard must atomically claim first use across all Yuki processes and survive restarts. An in-memory set is not an acceptable production implementation. Signature verification precedes replay claiming so unauthenticated input cannot burn a legitimate receipt ID.


### Durable provider receipt evidence and replay registry

The API host can configure `mcp_provider_receipt_store_path` to compose `SQLiteMCPProviderReceiptStore`. The store uses the repository's private SQLite path hardening, owner-only POSIX database permissions, transactional writes, and a unique owner/provider/account/execution/call key. It stores the opaque signed envelope separately from the approval audit chain, records a SHA-256 integrity digest, rejects replacement of evidence for an existing execution identity, and exposes owner-scoped exact execution lookup. Raw receipt bytes are therefore retained only in this protected evidence database (not in audit events or API responses); deployments must apply encrypted-volume protection and secure backup/retention controls because SQLite file permissions are not encryption.

The same store implements the atomic provider/account/receipt-ID replay registry with a unique constraint and `BEGIN IMMEDIATE`; a receipt may be re-verified idempotently only for the same execution/call pair, while reuse against a different pair is rejected. This allows an operator to retry reconciliation after an audit/storage interruption without permitting cross-execution replay. When bound, the MCP runtime installs this durable replay claim into the Ed25519 verifier and routes captured HTTP receipt headers into the store with authenticated owner/provider/account and Yuki execution/call IDs. The recovery API no longer accepts raw receipt material from an administrator request: final decisions load the receipt already captured for the authenticated owner's exact execution/call pair, verify it, and audit only the normalized attestation digest. Missing evidence, ambiguous lookup, store integrity failures, or unavailable storage fail closed. Configure the store path alongside the MCP runtime and shared execution ledger; the receipt store must be a distinct SQLite file.


### Host-side public-key provisioning

Set `mcp_provider_receipt_key_refs` in the trusted API runtime configuration to a mapping of `(provider_id, account_id)` tuples to environment-variable names, for example `{("acme-mcp", "production-account"): "YUKI_ACME_PROD_RECEIPT_PUBLIC_KEY"}`. The referenced secret value must be standard Base64 encoding of exactly 32 raw Ed25519 public-key bytes. Yuki resolves the value at runtime through `os.environ.get`; tests and managed-secret deployments may inject a trusted secret resolver directly into `MCPRuntimeService.bind_provider_receipt_store`. The configuration contains references only, never key bytes. Missing secrets, malformed Base64, wrong key lengths, invalid names, and reused references abort startup. Never place private signing keys in Yuki: the provider retains its private key and Yuki receives only the public verification key. Rotate keys by coordinating provider signing-key rotation and deployment of the corresponding public-key reference; the current receipt format pins one active key per provider/account, so overlapping multi-key rotation is not yet supported.

### Provider adapter compatibility boundary

The HTTP transport implements Yuki's provider adapter contract: after a `tools/call` response, a compatible provider returns a signed JSON envelope in the `MCP-Execution-Receipt` response header. The envelope must contain the exact claim set documented above and be signed with the account's Ed25519 private key over canonical JSON. The claims bind the Yuki execution ID, call ID, trusted tool hash, payload hash, outcome, provider/account identity, receipt ID, and issue time. This is deliberately provider-neutral; no vendor-specific adapter can be declared production-integrated until a target provider and its documented signing/status API are selected and tested against the contract. Providers without this header need a separate authenticated status adapter; absence of a header or a transport timeout remains insufficient evidence.
