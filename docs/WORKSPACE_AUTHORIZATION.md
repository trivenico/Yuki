# Workspace authorization policy

core.workspace_authorization.WorkspaceAuthorizationPolicy is the shared fail-closed policy adapter for workspace administration and recovery.

## Composition

Construct the membership store with policy.authorize_actor as its trusted mutation callback, then construct the policy with that store and an explicit host callback for global actions. Because the policy needs the store, create the store with a closure that resolves the policy after initialization:

    policy_ref = {}
    memberships = SQLiteWorkspaceMembershipStore(
        auth_service.database_path,
        authorize=lambda actor, action, workspace_id: (
            policy_ref["policy"].authorize_actor(actor, action, workspace_id)
            if "policy" in policy_ref else False
        ),
    )
    policy_ref["policy"] = WorkspaceAuthorizationPolicy(
        auth_service, memberships, authorize_global=host_authorize_global_action,
    )

Pass policy.authorize_user as the workspace API's workspace_authorize callback. For authenticated recovery, compose the host recovery_authorize callback to require both any additional host-level recovery approval and policy.authorize_user(user, "recovery:run", workspace_id).

## Default action rules

- workspace:create: delegated to the explicit host global-action callback; no implicit signup permission.
- workspace:members:read with no workspace: an active authenticated account may list its own memberships.
- workspace:members:manage: owner or admin of the selected active workspace.
- workspace:admins:manage: owner only; admins cannot grant or restore admin privileges.
- workspace:audit:read: owner or admin of the selected active workspace.
- workspace:disable and workspace:owner:transfer: owner only.
- recovery:run: global admin/operator account and owner/admin membership in the selected active workspace.
- Unknown actions, disabled accounts/workspaces, missing memberships, mismatched account role snapshots, callback failures, and cross-workspace requests are denied.

Global account roles do not grant workspace membership authority. Workspace membership roles do not grant global account permissions. Hosts may add stricter checks around these defaults, but should not bypass the policy's workspace binding.

The membership store independently selects the admin-grant action based on the requested membership role. This prevents a caller from bypassing the API check and using the lower-privilege member-management action to grant an admin role.

## Runtime wiring

For a production runtime, prefer the composition factory so the store's own mutation callback is the same policy used by the HTTP APIs:

    memberships, workspace_policy = build_workspace_authorization(
        auth_service,
        authorize_global=host_authorize_global_action,
    )
    runtime = build_conversation_runtime(
        config,
        auth_service=auth_service,
        agent_loop=agent_loop,
        workspace_memberships=memberships,
        workspace_policy=workspace_policy,
        recovery_scheduler=recovery_scheduler,
    )

The runtime binds the policy to workspace administration and recovery. If an additional host recovery approval callback is supplied, it is ANDed with the policy decision; it cannot widen access. The policy must reference the exact configured auth service and membership store. The legacy callback-only runtime configuration remains available for existing deployments, but does not automatically acquire these centralized policy guarantees.


## First shared resource: income opportunities

The income opportunity API supports an explicit optional `workspace_id` on create/status requests and as a query parameter on collection/item reads and deletes. With the central policy wired through the runtime, workspace members can read shared opportunities, while only workspace owners/admins can create, transition, or delete them. The store continues to use its existing owner partition key: personal rows remain keyed by the authenticated user ID, while shared rows are keyed by the validated workspace ID. The API never accepts an arbitrary owner ID and omits the internal partition key from public responses.

Workspace access denial for an item lookup intentionally returns the same not-found response as a missing item, limiting cross-workspace resource enumeration. Without a configured workspace policy, workspace-scoped income requests are denied; personal user-scoped behavior remains unchanged.

## Scope of workspace sharing

This is an incremental migration, not a blanket conversion of all owner-scoped APIs. Conversations, inference jobs, OAuth connections, MCP policies, evaluation runs, and other personal resources remain scoped to the authenticated user until each domain has an explicit workspace data model, permission actions, migration plan, and cross-tenant tests. A workspace member does not gain access to another member's personal resources merely by joining their workspace.


## Shared evaluation runs

The authenticated evaluation API accepts an optional `workspace_id` in run-creation JSON and as a query parameter for listing or retrieving runs. The central policy grants `evaluations:read` to active workspace members and `evaluations:manage` to workspace owners/admins. Creation is therefore restricted to owners/admins; members can inspect shared run reports. Run records remain partitioned by their existing `owner_id` field, which is the authenticated user ID for personal runs and the explicitly authorized workspace ID for shared runs. The public API omits that internal partition key.

Evaluation provider/model selection remains server-controlled; workspace sharing does not let callers submit provider identities, reports, or arbitrary execution settings. Without a configured workspace policy, workspace-scoped evaluation requests fail closed. Personal evaluation behavior remains unchanged.


## Workspace OAuth credential isolation

The central policy defines `integrations:read` for active workspace members and `integrations:manage` for owners/admins. The encrypted credential service in `core.workspace_oauth_credentials` intentionally requires `integrations:manage` for every secret-bearing operation, including retrieval for trusted execution. A member's metadata-read permission is not a credential-read permission.

The service stores workspace credentials in the existing encrypted OAuth vault under a distinct `workspace:` owner namespace. The vault's AEAD associated data binds ciphertext to that namespace, provider, account, and token kind. This keeps personal owner IDs and workspace IDs cryptographically and logically distinct. The service validates canonical workspace IDs and calls the trusted authorization callback on every store, retrieval, rotation, and disconnect. Callback exceptions and unknown memberships fail closed.

This is the credential access primitive, not a complete shared-integration product flow. OAuth authorization initiation/callback, safe member-visible connection metadata, workspace consent records, audit events, and trusted workload execution identity are not yet wired to this service. Do not expose `get_for_trusted_execution` directly as a member-facing API or model tool. Only a trusted integration runtime should receive credentials after owner/admin authorization and its own workload authorization.


## Workspace OAuth consent and metadata registry

`core.workspace_oauth_registry.SQLiteWorkspaceOAuthRegistry` stores workspace-scoped consent records, non-secret connection metadata, and append-only audit events. Connection registration requires an active consent record whose approved scopes cover every requested connection scope. Workspace members with `integrations:read` can list safe metadata; granting/revoking consent and registering connections require `integrations:manage`. Audit reads use `workspace:audit:read`.

Consent revocation marks the consent revoked and removes the visible connection metadata in one SQLite transaction. Audit rows record consent grants/revocations and connection registration; database triggers reject ordinary UPDATE/DELETE attempts. This is application-level append-only protection, not tamper-proof storage against a database administrator.

Important integration boundary: this registry does not itself delete encrypted vault credentials or perform provider-side token revocation. The host OAuth lifecycle must coordinate consent revocation with local credential deletion and, where supported, a single-attempt provider revocation. Until that orchestration is wired and tested, do not expose consent revocation as a complete credential-revocation guarantee.


## Workspace OAuth disconnect lifecycle

`core.workspace_oauth_lifecycle.WorkspaceOAuthLifecycleService` coordinates local credential deletion and consent revocation. It is an idempotent saga across the encrypted vault, consent registry, and optional provider revocation callback—not a distributed transaction.

The service first obtains the credential inside the trusted owner/admin boundary, optionally attempts provider-side revocation, deletes local encrypted credentials, and then revokes consent/removes connection metadata. Provider errors are contained and do not prevent local credential deletion. If metadata revocation fails after local deletion, a retry can complete the consent/metadata step; provider revocation is not retried once the local credential has been deleted because the refresh token is no longer available.

The result distinguishes local deletion, consent revocation, whether remote revocation was attempted, and whether the provider confirmed it. A false remote result means only that remote revocation was not confirmed; it must not be represented as a guarantee that the provider token remains valid or invalid. The host must supply a provider-specific revoker with correct provider semantics and should surface remote status accurately to administrators.


## Authenticated workspace OAuth management API

When the host has constructed the workspace OAuth registry, encrypted credential service, and lifecycle coordinator, pass `workspace_oauth_registry` and `workspace_oauth_lifecycle` to `build_conversation_runtime`. Both must be supplied together, the lifecycle must reference the exact registry instance, and the central `workspace_policy` is mandatory. The API derives the actor from a live bearer session; callers cannot supply actor or owner IDs.

- `POST /v1/workspaces/{workspace_id}/integrations/oauth/consents` accepts exactly `provider_id`, `account_id`, and `scopes`; it records explicit owner/admin consent.
- `GET /v1/workspaces/{workspace_id}/integrations/oauth/connections` returns safe connection metadata to authorized workspace members.
- `DELETE /v1/workspaces/{workspace_id}/integrations/oauth/connections/{provider_id}/{account_id}` invokes the disconnect saga, deleting local credentials and revoking consent before reporting the remote revocation result.

These routes manage consent and existing connections; they do not initiate OAuth authorization-code flows. The personal OAuth authorization service remains user-owner-bound. A workspace authorization flow must use a separate transaction model that binds workspace identity, authenticated initiator, provider, state, PKCE verifier, and consent snapshot, and must not accept workspace identity from the callback payload.


Credential authorization is additionally bound to the live consent record. Construct `WorkspaceOAuthCredentialService` with a trusted `consent_check` callback that delegates to `SQLiteWorkspaceOAuthRegistry.has_active_consent` for the exact workspace, provider, account, and requested scope set. Store, trusted retrieval, and token rotation fail closed if consent is absent, revoked, or too narrow. Disconnect remains available to purge local ciphertext even after consent has been revoked; in that state provider revocation cannot be attempted from the deleted/unauthorized credential.


## Workspace OAuth authorization-code flow

The dedicated `AuthenticatedWorkspaceOAuthAuthorizationAPI` adds:
- `POST /v1/workspaces/{workspace_id}/integrations/oauth/providers/{provider_id}/{account_id}/authorize`
- `POST /v1/workspaces/{workspace_id}/integrations/oauth/providers/{provider_id}/{account_id}/callback`

Both routes require a live authenticated session and pre-existing consent for the provider/account and the configured authorization scopes. The resolver is host-owned and receives the authenticated user plus the route's workspace/provider/account tuple. The returned `WorkspaceOAuthAuthorizationService` must be bound to that exact workspace and initiating user; the API verifies those bindings before use.

`WorkspaceOAuthVaultAdapter` adapts the existing PKCE, state, token-response, identity and optional OIDC validation engine to `WorkspaceOAuthCredentialService`. OAuth transaction owner identity is the distinct `workspace:{workspace_id}` namespace, while the authenticated session token is separately bound to the transaction. The adapter rejects personal-owner or alternate-workspace overrides and persists only through consent-checked workspace credential storage. Connection metadata is registered only after token exchange; failed registration triggers version-conditional local credential compensation.

Runtime hosts opt in with `workspace_oauth_authorization_service_for_provider` alongside the workspace OAuth registry/lifecycle and central workspace policy. The host resolver must build each service with trusted provider endpoints, transport pinning, client configuration, identity verification, transaction store, and the workspace-bound vault adapter. Never construct provider endpoints, account IDs, callback destinations, or service objects from model-controlled data. The host must also ensure its OAuth transaction store has durable storage and suitable cleanup/retention.

This flow does not itself implement provider-specific refresh scheduling or provider-side token revocation. Those remain separate lifecycle integrations.


## Workspace OAuth token refresh and uncertain outcomes

`WorkspaceOAuthRefreshService` performs refresh only for credentials nearing expiry (configurable leeway), and only through a host-provided exchange callback and identity verifier. The host callback must use fixed provider endpoints, bounded network timeouts, safe TLS validation, provider-specific client authentication, and the same response validation rules as the provider's OAuth integration. It receives the credential only inside trusted application code; tokens are never returned by a member-facing API.

The credential vault now persists one refresh-attempt record per workspace/provider/account. `begin_refresh` serializes attempts across processes using SQLite write transactions and binds the attempt to the exact credential version. Rotation is a compare-and-swap that atomically updates encrypted tokens, increments the credential version, and marks the attempt completed. If the provider call, identity verification, or local rotation fails after the attempt starts, the generation is marked `uncertain`; the old refresh token is not automatically retried. A process crash during an in-flight attempt leaves it in `started`, which is also treated as uncertain and blocks retries.

This deliberately favors credential safety over automatic availability. The recovery path is to disconnect the affected connection (which deletes local credentials and clears the refresh-attempt fence), grant consent again, and complete a fresh authorization-code flow. Provider-side revocation remains best-effort and may fail independently. A missing refresh token requires reauthorization. Scope expansion and identity mismatch are rejected; a refresh response that omits a replacement refresh token retains the prior token, as permitted by OAuth providers.

Hosts should schedule refresh work outside request handlers with bounded concurrency and per-provider rate limits. The refresh service itself does not create a scheduler, retry queue, or background thread. Do not automatically clear a `started` or `uncertain` record merely because it is old: the provider may already have consumed that refresh token.


## Provider-bound workspace OAuth refresh operations

`OAuthAuthorizationService.exchange_refresh_token()` reuses the provider's configured token endpoint, pinned form transport, client ID, strict token-response parser, the exact credential-granted scope ceiling, and trusted account identity verifier. It performs exactly one network exchange and returns a short-lived in-process grant object; it does not persist tokens or retry. `WorkspaceOAuthProviderRefreshAdapter` binds that operation to one configured provider/account, and `WorkspaceOAuthRefreshService` supplies workspace consent checks plus the vault's durable credential-version refresh fence.

`WorkspaceOAuthRefreshSupervisor` runs finite, sequential batches. The host must provide an authenticated actor, an explicit workspace authorization callback, and a trusted resolver that returns only configured provider/account bindings. The resolver output is bounded before materialization, duplicate bindings are rejected, per-provider work per cycle is capped, and cancellation is checked between accounts. Provider exceptions are reduced to aggregate failure counts; no token, provider body, or exception text is returned. The supervisor starts no background thread, cron, queue, or timer. A production host must invoke it from its managed scheduler and supply its own deployment-level rate limits, retry policy for safe pre-exchange failures, monitoring, and shutdown lifecycle.

The vault serializes refresh attempts per workspace/provider/account across processes using SQLite transactions and durable attempt state. This is not a global provider-wide rate limiter across different accounts or workspaces. The per-cycle provider cap is a local batch bound, not a distributed quota. Hosts with provider-wide quotas must add a shared limiter in their scheduler/queue layer. Uncertain refresh attempts are intentionally not retried automatically; they require a fresh authorization flow.

Consent and credential storage use separate SQLite databases, so they cannot participate in one atomic transaction. Every credential read and rotation rechecks current consent, and the disconnect lifecycle deletes local credential material before revoking consent. A host must use the lifecycle disconnect operation for revocation and must not call the registry's low-level consent mutation as a substitute for credential cleanup. If a consent change races an already in-flight refresh, a successful vault write may occur only while the credential service's live consent check still permits it; subsequent reads fail closed after revocation. Hosts should serialize consent mutation and refresh scheduling per workspace/provider/account where strict immediate revocation ordering is required.


## Durable OAuth refresh scheduling and cycle recovery

\`WorkspaceOAuthRefreshLedger\` persists workspace/provider/account scheduling timestamps and finite cycle state in a private SQLite database. It exposes bounded due-item reads, explicit schedule configuration, cycle start, heartbeat, finish, stale detection, and operator-authorized stale resolution. The database contains no token values, provider responses, callback URLs, or exception strings.

A partial unique index permits only one active or stale cycle for a workspace/provider/account, while allowing any number of historical completed cycles. Stale cycles continue holding the lock until an explicitly authorized operator resolves them; expiry alone never releases a lock or proves that a provider refresh did not happen. A stale or interrupted cycle must be inspected before rescheduling.

The ledger forces uncertain, permanent, and interrupted outcomes to a far-future scheduling sentinel. This prevents automatic replay of a possibly consumed refresh token. A new authorization or explicit operator resolution must configure a new due time. Safe pre-exchange transient failures may be rescheduled by the host with bounded exponential backoff and jitter; the host should cap attempts and honor provider Retry-After responses. Do not classify timeouts after a token request as safe pre-exchange failures.

This ledger is a durable scheduling primitive, not a running scheduler or distributed provider quota service. The host must invoke it from its managed scheduler, coordinate schedule/consent mutation, and provide a shared provider-wide limiter if quotas span accounts or workspaces. Schedule and credential/consent databases are separate; each credential read and write still performs a live consent check. Hosts should serialize disconnect/revocation against active refresh work and must use the workspace OAuth lifecycle service for local credential deletion.


## Ledger-backed OAuth refresh cycle runner

`automation.workspace_oauth_refresh_cycle_runner.WorkspaceOAuthRefreshCycleRunner` connects the durable ledger to trusted provider/account bindings. A host-managed scheduler calls `run_cycle` with an authenticated actor and workspace. The runner reads a bounded due set, reserves each item through the ledger's partial unique active-cycle index, verifies the resolver returns the exact requested provider/account binding, records heartbeats around the synchronous refresh call, and commits a sanitized outcome plus the next schedule.

The host supplies a trusted authorization callback, exact binding resolver, clock, and scheduling policy. The scheduling policy receives only an outcome category and current timestamp; it must return a bounded integer timestamp. A known `refresh_not_started` result is eligible for host-configured transient backoff. Uncertain exchanges, permanent reauthorization requirements, unknown result states, and unclassified exceptions are quarantined and never automatically retried. The runner intentionally classifies unexpected exceptions conservatively because it cannot prove the provider request was never sent.

The runner checks cooperative shutdown between accounts. It does not start a thread, cron, queue, or timer. Because provider exchange is synchronous, heartbeats bracket rather than continuously renew during the call; provider transports must enforce bounded network timeouts. A stale cycle continues to hold its lock. An operator must verify the prior host process is stopped before resolving it; heartbeat expiry alone is not proof of process termination or provider-side token state.

This is a single-workspace bounded cycle primitive, not a distributed provider quota coordinator. Hosts must add a shared provider-wide limiter when quotas span accounts/workspaces and serialize consent revocation/disconnect against refresh work. All credential access and rotation continue to recheck live consent.


## Provider-wide OAuth refresh quota coordination

`automation.provider_rate_limit_ledger.ProviderRateLimitLedger` provides a durable SQLite token bucket keyed only by configured provider ID. Deployment-owned policies define each provider's bucket capacity and refill rate. Each acquisition runs under SQLite `BEGIN IMMEDIATE`, so workers sharing the same database serialize quota consumption across processes and workspaces. The ledger stores token-bucket counters and timestamps only; it does not store credentials or provider response data.

Pass the limiter to `WorkspaceOAuthRefreshCycleRunner` to acquire quota immediately before each provider exchange. A denied acquisition skips the exchange and schedules a safe pre-exchange retry through the host's bounded scheduling policy. Unknown providers fail closed. The limiter rejects invalid capacities/refill rates and protects against wall-clock rollback minting additional quota.

The limiter is only distributed among workers that share the same SQLite database on a storage system with correct SQLite locking semantics. It is not a cross-region or multi-database distributed coordinator. For deployments spanning independent database files or regions, replace it with a strongly consistent shared limiter (for example, a host-managed transactional datastore) while preserving atomic acquire semantics. Provider-specific Retry-After headers and dynamic quota changes remain host responsibilities; never infer quota configuration from tenant or model input.


## OAuth refresh operational health

`automation.workspace_oauth_refresh_observability.WorkspaceOAuthRefreshObservability` provides an aggregate workspace health snapshot for authenticated operators with `integrations:read`. It reports scheduled and currently due accounts as counts, active and stale cycle counts, and completed/failed cycle totals over the preceding 24 hours. It deliberately omits account IDs, provider response bodies, exception strings, access tokens, refresh tokens, and credential metadata.

The snapshot is a point-in-time operational view, not a durable metrics exporter or alerting system. Hosts should export these bounded aggregate values to their approved metrics backend and configure alerts for stale cycles, rising failure counts, and due work backlog. Avoid labels containing workspace IDs, account IDs, or other tenant-identifying values in shared metrics systems; use controlled tenant-aware dashboards instead. Quota utilization metrics should be added only from an authoritative limiter snapshot, not inferred from refresh outcomes.


### Refresh quarantine and operator recovery

A stale refresh cycle is treated as an ambiguous provider exchange, not as a safe retry. Operator stale resolution requires `integrations:manage` and only clears the stale-cycle lock; it moves the schedule to `stale_resolved_reauthorization_required` with automatic execution quarantined. The stale-resolution operation does not accept a retry time.

To release quarantine, the host must construct `WorkspaceOAuthRefreshLedger` with a trusted `reauthorization_check(actor, workspace_id, provider_id, account_id)` callback. The callback must verify that a fresh, successfully authorized credential generation is present for that exact workspace/provider/account after the ambiguous cycle. `reschedule_after_reauthorization` requires `integrations:manage`, exact callback result `True`, and an expected schedule `updated_at` value; the update is compare-and-set and fails on stale operator state. Without the callback, recovery remains denied. This confirmation must inspect the credential vault/authorization state, not merely the consent registry or operator assertion.


### Authenticated OAuth refresh operator API

When a host supplies `workspace_oauth_refresh_ledger` to `build_conversation_runtime`, the runtime mounts authenticated operator routes under the existing workspace OAuth API:

- `GET /v1/workspaces/{workspace_id}/integrations/oauth/refresh-schedules/{provider_id}/{account_id}` returns that schedule's next-run time, failure count, safe status, and `updated_at` CAS version. Requires the ledger's `integrations:read` authorization.
- `POST /v1/workspaces/{workspace_id}/integrations/oauth/refresh-cycles/{cycle_id}/resolve` resolves a stale cycle into reauthorization quarantine. Requires `integrations:manage`; request body must be empty.
- `POST /v1/workspaces/{workspace_id}/integrations/oauth/refresh-schedules/{provider_id}/{account_id}/reauthorize` accepts only `expected_updated_at` and `next_run_at`. It succeeds only when the ledger's trusted reauthorization callback confirms a fresh credential generation and the schedule version still matches.

All routes derive the actor from a live bearer session. Responses are no-store, contain no credentials or provider payloads, and return sanitized errors. The ledger's authorization callback remains the enforcement point for workspace membership and operator permissions; the host must configure it to use the same central workspace policy. Runtime wiring does not create a scheduler or grant credential access.


### OAuth refresh dashboard and operator audit

The refresh ledger exposes a bounded workspace dashboard through `GET /v1/workspaces/{workspace_id}/integrations/oauth/refresh-dashboard`. It returns schedule rows (provider/account identifiers, next-run timestamp, safe status, failure count and schedule version) plus aggregate active/stale and 24-hour completed/failed counts. The endpoint requires `integrations:read`; the list is capped at 100 rows.

Operator history is available through `GET /v1/workspaces/{workspace_id}/integrations/oauth/refresh-audit`, requiring `workspace:audit:read`. The ledger records stale-cycle quarantine and successful reauthorization rescheduling in the same SQLite transaction as the state change. Audit rows include authenticated actor ID, workspace, action, provider/account identifiers, optional cycle ID and timestamp. SQLite triggers reject application-level UPDATE and DELETE; this is not tamper-proof against a database administrator or filesystem-level modification. No tokens, URLs, provider payloads, or exception strings are recorded.

Hosts should expose these routes only through the configured central workspace authorization policy and protect operational dashboards with normal workspace access controls. Dashboard counts are point-in-time snapshots and are not a substitute for an external metrics/alerting pipeline.


Provider quota visibility is optional and enabled only when the host supplies a trusted `ProviderRateLimitLedger` to `build_conversation_runtime(workspace_oauth_provider_rate_limiter=...)` alongside the refresh ledger. The dashboard includes a `provider_quotas` object only for workspace managers authorized for `integrations:manage`, and only for providers present in that workspace's bounded schedule page: configured capacity, current available token estimate, refill rate, and estimated wait for one token. Ordinary members see an empty quota object. This restriction matters because snapshot reads do not consume quota and the values are provider-wide across workspaces and workers using the same SQLite ledger; they are not tenant-specific allocations. A missing policy is reported as `configured: false`. The quota ledger is only coordinated across processes sharing that same SQLite database; it is not a multi-region distributed limiter.

The host remains responsible for configuring realistic provider quotas and alert thresholds. The dashboard exposes raw bounded signals, not a built-in paging/alerting service; operators should alert on stale cycles, quarantined schedules, sustained failures, and low provider token availability using their deployment's monitoring stack.


### OAuth refresh threshold alerts

Hosts may inject a `WorkspaceOAuthRefreshAlertService` into `build_conversation_runtime(workspace_oauth_refresh_alerts=...)`. The service must use the exact configured refresh ledger and its database. Configure bounded positive thresholds for stale cycles, failed refreshes in the trailing 24 hours, and due schedules.

The authenticated operator routes are:

- `POST /v1/workspaces/{workspace_id}/integrations/oauth/refresh-alerts/evaluate` — explicitly evaluate current workspace health and atomically open or resolve threshold alerts; requires `integrations:manage`.
- `GET /v1/workspaces/{workspace_id}/integrations/oauth/refresh-alerts` — read current and historical alert states; requires `integrations:read`.
- `GET /v1/workspaces/{workspace_id}/integrations/oauth/refresh-alert-events` — read append-only opened/resolved transitions; requires `integrations:read`.

One active alert per workspace/rule is maintained by a partial unique index. Repeated evaluations update the active observation without emitting duplicate opened events; an alert resolves when its condition falls below threshold. A later recurrence creates a new alert. Transition events are append-only at the SQLite application layer, not tamper-proof against database administrators or filesystem modification.

Evaluation is an explicit bounded request and does not start a worker, timer, cron job, or notification delivery. Hosts should invoke evaluation from a managed scheduler with an authenticated service principal, then forward newly observed transitions to their chosen notification/monitoring system. Thresholds are service configuration, never request parameters. Alerting is a signal layer, not a substitute for provider-side status checks or distributed monitoring.


### OAuth refresh notification delivery outbox

Hosts may optionally construct `WorkspaceOAuthNotificationOutbox` and pass it as `workspace_oauth_notification_outbox` to `build_conversation_runtime`. It must share the configured refresh ledger database. The host supplies three trusted boundaries: workspace authorization, a workspace destination resolver, and a delivery callback.

The destination resolver returns only bounded destination IDs and one of `email`, `slack`, or `webhook`. The delivery callback receives the destination ID, channel, sanitized alert event, and a stable idempotency key. It must resolve credentials from a host-managed secret store and enforce strict destination allowlists, TLS, bounded network timeouts, and SSRF protections. Do not store destination URLs, tokens, API keys, email addresses, or webhook secrets in this outbox.

- `enqueue_events(actor, workspace_id, events)` accepts only persisted alert transition events belonging to that exact workspace. It re-reads and compares every event against the canonical append-only alert event table. A unique event/destination constraint makes repeated enqueue idempotent.
- `POST /v1/workspaces/{workspace_id}/integrations/oauth/refresh-notifications/dispatch` claims and delivers a bounded batch; it requires `integrations:manage`.
- `GET /v1/workspaces/{workspace_id}/integrations/oauth/refresh-notifications` returns bounded delivery status and dead-letter metadata without exposing payloads or secrets; it requires `integrations:read`.
- The host can also invoke `dispatch_due` directly from its managed scheduler using an authenticated service principal.

Delivery is at-least-once: a process can fail after the remote provider accepts a message but before the local acknowledgement commits. The callback must honor the supplied idempotency key (event ID plus destination ID). Retry delays use bounded exponential backoff; attempts eventually move to a terminal `dead` state for operator review. Expired delivery leases can be reclaimed. Configure the host delivery timeout below the outbox lease duration; the SQLite lease is not a substitute for a distributed queue or network-level cancellation.

The outbox stores only a sanitized alert payload, destination identifier, channel, status, attempt count, timestamps, and a generic failure category. It never stores provider response bodies or exception text. The runtime does not create a scheduler or send notifications until the host explicitly invokes delivery.


#### Slack delivery adapter

`automation.slack_notification_adapter.SlackNotificationAdapter` is a concrete Slack Web API adapter and can be passed directly as the outbox `deliver` callback. It uses the fixed HTTPS origin `slack.com` and fixed `/api/chat.postMessage` path; destination configuration supplies only a validated Slack channel ID and opaque secret reference. The secret resolver must read a bot token from the host secret manager. Tokens are not persisted or included in errors.

The adapter uses TLS certificate validation, a bounded connection timeout and response size, no redirect-following HTTP client, sanitized alert text, and a deterministic UUIDv5 `client_msg_id` derived from the outbox idempotency key. It treats non-success Slack responses as delivery failures and raises sanitized exceptions so the outbox can retry without recording provider response text.

Host configuration must grant only the Slack `chat:write` scope to the bot and restrict destination IDs/channels to approved workspace-owned configuration. Slack's client message identifier is a deduplication hint; delivery remains at-least-once and must not be described as exactly-once.

Email and arbitrary webhook adapters are not enabled by this implementation. Do not route those channels to the Slack adapter; it returns `False` for non-Slack channels. SMTP/email and outbound webhook transports require separate reviewed adapters with TLS, destination allowlists, and SSRF protections.


#### Email delivery adapter

`automation.email_notification_adapter.EmailNotificationAdapter` is a TLS-only SMTP adapter and can be passed directly as the outbox `deliver` callback. Each trusted destination maps to an SMTP host, port, username, sender, recipient, and opaque secret reference. The host must be present in an explicit allowlist; only implicit TLS on port 465 or STARTTLS on port 587 is accepted. Certificate verification uses the platform default trust store.

The adapter resolves the SMTP password just in time, uses a bounded connection timeout, emits only fixed alert labels and numeric metrics, and derives a deterministic Message-ID from the outbox idempotency key. SMTP Message-ID is not a guaranteed deduplication mechanism: delivery remains at-least-once. Host configuration must enforce sender/recipient policy, use a dedicated least-privilege SMTP credential, and monitor provider-side send limits.

The adapter does not support arbitrary SMTP hosts, plaintext SMTP, caller-provided message content, attachments, or arbitrary headers. Exceptions are sanitized before reaching the outbox.


#### Combining delivery channels

Use `automation.notification_delivery_router.NotificationDeliveryRouter` as the outbox `deliver` callback to combine the reviewed adapters. Its channel-to-handler map is fixed by trusted host configuration; event data cannot choose an import path or handler. For example, configure `{"slack": slack_adapter, "email": email_adapter}` and pass the router to `WorkspaceOAuthNotificationOutbox`. Unconfigured channels fail closed. A webhook adapter is intentionally not supplied until its URL resolution, DNS/IP policy, redirect handling, and network egress controls are implemented and reviewed.

## Notification delivery adapters

The OAuth refresh notification outbox stores opaque destination IDs and sanitized alert events only. Delivery adapters are injected by trusted host composition; the router never accepts handler paths or endpoint URLs from event payloads.

- Slack uses a fixed HTTPS API host/path, a host-resolved secret reference, bounded response reads, and a deterministic provider client message ID.
- Email uses host-configured SMTP destinations, an explicit SMTP hostname allowlist, TLS (STARTTLS or implicit TLS), and a host-resolved secret reference.
- Webhooks use an explicit DNS hostname allowlist, HTTPS on port 443 only, no URL credentials/query/fragment, DNS resolution followed by public-IP validation and direct connection to the validated address, TLS hostname verification, bounded socket/response limits, no redirect following, and an HMAC-SHA256 signature over the exact JSON body.
- Webhook URLs and secret references must come from a trusted host-owned destination resolver. Tenant/model input cannot provide or modify them. The resolver's configured hostname allowlist is an additional egress boundary; hosts should maintain it as a narrow list of approved destinations.
- All adapters return success only for provider-accepted responses. Provider responses and credentials are not surfaced in errors or outbox status.
- The outbox remains at-least-once. Its idempotency key is passed downstream; receivers should deduplicate it. SMTP cannot guarantee exactly-once delivery, and provider-side idempotency semantics vary.

No adapter starts a scheduler or sends notifications during construction. The host must explicitly compose the adapters into NotificationDeliveryRouter and invoke the outbox dispatcher from a managed, bounded worker. Production hosts should also enforce outbound network policy at the infrastructure layer; application DNS/IP checks are defense in depth, not a replacement for network egress controls.

## Verified workspace webhook destination lifecycle

`core.webhook_destination_registry.SQLiteWebhookDestinationRegistry` manages workspace webhook destinations independently of the notification outbox. It stores the endpoint URL, an opaque host secret reference, hostname, status and timestamps; it never stores secret values. Registration is owner/admin-authorized, restricted to an explicit hostname allowlist, and requires a trusted endpoint-verification callback to return exact `True` before the destination becomes active.

The registry supports:
- `register`: verify a challenge against the endpoint using a host-resolved signing secret before persisting an active destination.
- `rotate_secret`: verify the new secret reference against the existing endpoint before atomically switching references; failed verification leaves the old reference active.
- `disable`: immediately removes the destination from trusted delivery resolution; repeated disable is idempotent.
- `get_active` and bounded `list_audit`: safe metadata and append-only audit history under workspace authorization.

The host composes `WebhookNotificationAdapter` with `registry.trusted_resolver_for_workspace(workspace_id)` as its destination resolver and a separate host secret-store resolver for secret values. The returned resolver is host-only and must never be exposed as an API route, model tool, or tenant callback. Since it resolves active state on every delivery, a disabled destination stops resolving immediately. The outbox continues to store only opaque destination IDs.

The verification callback is a security boundary: it must use the same strict HTTPS hostname allowlist, DNS resolution and public-IP validation, direct connection to a validated address, TLS hostname verification, redirect rejection, and bounded network timeouts as the delivery adapter. It must verify a cryptographic challenge signed with the referenced secret and return exact `True` only on successful verification. Do not implement verification by making an unrestricted HTTP request or by accepting a tenant-provided verification result.

Audit rows record verification, secret rotation and disable events, and SQLite triggers reject ordinary updates/deletes. This is application-level append-only protection, not tamper-proof against database administrators. Secret values and challenge contents are never stored in the registry or audit. Rotation verifies the new secret before activation; hosts remain responsible for retiring the old secret in their secret manager after the registry switches references.

## Authenticated webhook destination API

When configured, `AuthenticatedWebhookDestinationAPI` exposes these workspace routes:

- `POST /v1/workspaces/{workspace_id}/integrations/webhooks` registers a destination with `destination_id`, HTTPS `endpoint_url`, and a shared secret in the request body.
- `GET /v1/workspaces/{workspace_id}/integrations/webhooks` lists safe active destination metadata.
- `GET /v1/workspaces/{workspace_id}/integrations/webhooks/{destination_id}` reads one active destination.
- `POST /v1/workspaces/{workspace_id}/integrations/webhooks/{destination_id}/rotate-secret` verifies and rotates its shared secret.
- `DELETE /v1/workspaces/{workspace_id}/integrations/webhooks/{destination_id}` disables the destination and requests local secret deletion.
- `GET /v1/workspaces/{workspace_id}/integrations/webhooks/audit` returns bounded append-only lifecycle history.

All routes derive the actor from a live bearer session. The API requires the central workspace policy through the registry authorization callback and is mounted only when the host supplies both a destination registry and trusted secret-store callbacks. The API never returns the submitted secret, secret reference, full endpoint URL or endpoint path. The raw shared secret is passed directly to the host secret-store callback and is not written to SQLite. The host callback must return an opaque bounded reference; the registry uses that reference only inside its trusted delivery resolver.

The host secret-store callback contract is `store_secret(actor, workspace_id, destination_id, secret_value) -> secret_ref`; deletion is `delete_secret(secret_ref)`. The host must encrypt secrets at rest, scope references to the exact workspace/destination, prevent reference reuse across tenants, and restrict secret reads to the webhook adapter. The registry's verification callback must resolve the reference from that same secret manager and perform the cryptographic challenge described above.

Registration and rotation clean up a newly provisioned secret reference if registry verification/commit fails. Rotation switches the active reference before requesting deletion of the previous reference. Disable commits the disabled state before requesting secret deletion, so delivery is denied even if cleanup fails. Secret-manager deletion failures are deliberately not surfaced as credential material or rolled back; production hosts should reconcile orphaned secret references from registry state and their secret manager inventory. The callback operations are not a distributed transaction.

The host must construct `SQLiteWebhookDestinationRegistry` with the same central workspace authorization policy used by other workspace APIs, an explicit exact-host allowlist, and a secure verification callback. The registry database path and secret-manager namespace must be private to the service. These routes do not provision or expose a public webhook receiver.

