# Hermes and OpenClaw OAuth Reuse Assessment

Date: 2026-11-29

## Decision

Use Hermes and OpenClaw as reviewed implementation references and selectively port small, provider-neutral pieces where they fit Yuki's Python architecture. Do not wholesale-copy either authentication stack or add either project as a runtime dependency.

Both repositories currently declare the MIT License:
- Hermes Agent: https://github.com/NousResearch/hermes-agent
- OpenClaw: https://github.com/openclaw/openclaw

Any copied or adapted source must retain the applicable copyright and MIT license notice, record the upstream path and commit, and receive a Yuki-specific security review. MIT licensing permits reuse subject to its notice conditions; it does not establish that a component is safe or compatible.

## Useful Hermes material

Reviewed:
- `hermes_cli/auth_oauth_pkce_plugin.py`
- `hermes_cli/plugin_oauth.py`

Promising patterns:
- Declarative provider metadata (authorization/token endpoints, scopes, redirect behavior, client ID source).
- Authorization Code + PKCE with S256, state validation, loopback callback handling, and token-host allowlisting.
- Provider-specific scope separators and authorization parameters without provider-specific flow rewrites.
- Binding grants to a fingerprint of the provider configuration so changed endpoints, hosts, scopes, or client settings require fresh consent.
- Attaching bearer tokens only to explicitly declared hosts instead of exposing raw credentials to plugins.

Yuki already has PKCE transaction storage, encrypted credential storage, pinned HTTPS transports, strict endpoint validation, and an OAuth provider registry. The best reuse target is therefore provider configuration/adaptation logic and tested edge-case behavior—not another credential store or another HTTP stack.

## Useful OpenClaw material

Reviewed:
- `src/agents/mcp-oauth-provider.ts`
- `src/agents/auth-profiles/oauth-provider-operations.ts`
- `src/agents/auth-profiles/oauth-refresh-marker.ts`

Promising patterns:
- Explicit lifecycle assertions around authorization and token persistence.
- Durable ownership/lease checks before and after asynchronous OAuth work.
- Combining cancellation signals for network operations.
- Separating provider refresh capability discovery from refresh execution.
- Durable refresh-generation markers to prevent a stale or uncertain refresh from restoring an old credential.

OpenClaw's implementation is TypeScript and is not directly importable into Yuki's Python runtime. Port the invariants and test cases, not its TypeScript SDK integration. Yuki's SQLite generation fence and dispatch-lease design should remain the source of truth for local credential lifecycle.

## Yuki integration strategy

1. Keep one local owner identity derived from the trusted Yuki installation/OS profile. There is no Yuki account registration, password, or sign-in screen.
2. Keep external-service consent: each provider may still require OAuth authorization or an API key. Store credentials locally, encrypted, and scoped to the provider/account.
3. Add provider adapters as declarative configuration over Yuki's existing PKCE, token validation, pinned transport, vault, and refresh services.
4. Bind each grant to a stable provider-configuration fingerprint, including issuer, authorization/token/revocation endpoints, client ID, scopes, resource/audience, redirect rules, and allowed hosts. A material security change must invalidate the old grant or require re-consent.
5. Keep provider endpoint allowlists, HTTPS validation, DNS/IP pinning, response bounds, and no-redirect behavior in Yuki's trusted transport. Never let a plugin-supplied endpoint receive a Yuki-managed client secret or bearer token merely because a manifest declares it.
6. Keep refresh single-attempt where provider rotation semantics make retry ambiguous. Preserve the previous refresh token when the provider omits a replacement. Use version and lifecycle-generation compare-and-swap.
7. Keep dispatch leases around the full outbound MCP request and fail closed if a lease cannot be acquired. A process crash may leave a lease requiring explicit recovery; do not expire it automatically while transport cancellation is not end-to-end guaranteed.
8. Build provider-by-provider acceptance tests using mock HTTPS endpoints and documented test credentials. Never put real user tokens in CI, fixtures, logs, or repository files.

## Single-user scope

Yuki is a personal, local-first assistant. Remove account onboarding and multi-user product requirements from the Gate A MVP. Do not remove authorization checks inside sensitive subsystems: a local OS identity is still a security principal, and owner/session binding protects against confused-deputy bugs, stale callbacks, local IPC spoofing, and accidental cross-profile access. A single-user product still needs a private data directory, encrypted credentials, explicit external-service consent, approvals for consequential actions, and recovery/audit controls.

## Acceptance criteria

- A provider can be added through validated metadata without duplicating PKCE or token-storage code.
- Authorization state, PKCE verifier, callback, issuer/resource, scopes, and provider identity are bound to the same local owner and provider configuration.
- Refresh is single-flight or compare-and-swap protected and cannot overwrite a disconnected/re-authorized credential.
- Disconnect prevents new dispatch leases, drains active requests within a bounded wait, and never claims cancellation when the transport cannot guarantee it.
- Tests cover malformed endpoints, host mismatch, redirect attacks, state mismatch/replay, changed provider configuration, missing refresh token, refresh rotation, disconnect races, process interruption, and secret redaction.
- Third-party license notices and upstream provenance are retained for any copied/adapted source.

## Immediate findings

The current Yuki lifecycle table constraint omitted the `revoking` state even though disconnect code uses it. The schema now includes that state and migrates the older constraint transactionally. Additional regression coverage exercises migration, disconnect draining, and repeated/empty disconnect behavior. These changes are committed to PR #1346; their GitHub Actions results must pass before the lifecycle slice is considered verified.
