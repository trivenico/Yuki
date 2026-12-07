# OAuth authorization completion race with disconnect

## Finding

The authorization-code completion path can recreate a credential after an owner has disconnected the same provider account.

Relevant flow in `core/oauth_authorization_service.py`:

1. `complete()` validates and consumes an owner/session-bound authorization transaction.
2. It performs the authorization-code exchange with the provider.
3. It validates the token response and verifies the provider identity.
4. It calls `credential_vault.store()` to persist the grant.

The disconnect path in `core/oauth_disconnect_service.py` independently reads the credential, optionally attempts remote revocation, and deletes the local vault row.

If the authorization exchange is already in flight when disconnect deletes the credential, the later `store()` can succeed because the vault currently has no durable disconnected/revoking tombstone. The authorization transaction was valid when consumed, but that does not prove the owner still intends the connection to remain active when the grant is persisted.

## Impact

An owner can receive a successful disconnect response and subsequently have a credential silently recreated by an older in-flight authorization completion. The result can be a provider connection that appears disconnected in the UI while a usable encrypted credential exists again.

This is distinct from the MCP dispatch race:
- dispatch race: a copied bearer token can be sent after disconnect;
- authorization completion race: a newly exchanged grant can be persisted after disconnect;
- refresh race: currently fenced by vault row existence and credential-version compare-and-swap, so a refresh cannot rotate a deleted row back into existence.

## Required fix

The lifecycle coordinator must fence *all grant creation*, not only dispatch and refresh:

1. Introduce a durable per-owner/provider/account lifecycle generation in the same SQLite database as credentials.
2. Capture the expected lifecycle generation when an authorization transaction is created (or bind it to an owner-scoped connection intent).
3. Before the network exchange, and critically again when persisting the grant, require the lifecycle generation to remain unchanged and in an allowed pending/active state.
4. Disconnect atomically advances the lifecycle generation and moves it to `revoking`/disconnected, invalidating every older authorization completion.
5. Grant persistence must be one transaction that checks the expected generation and inserts the encrypted credential row. A separate preflight check followed by the existing `store()` is insufficient.
6. A deliberate new authorization initiated after disconnect must create a new generation/intent. It must not reuse the stale generation of a transaction created before disconnect.

## Regression tests

- Begin authorization, pause the exchange after transaction consumption, disconnect, then resume exchange: credential persistence must fail.
- Race authorization persistence against disconnect across two independent vault instances sharing the same SQLite file; exactly one transaction ordering must win.
- A new authorization intent created after disconnect can establish a fresh generation.
- A stale callback cannot overwrite or recreate a newer grant.
- No token, authorization code, state, verifier, or provider response appears in error messages or lifecycle metadata.

## Status

Confirmed by code-path review. No fix is claimed in this report. The durable lifecycle/lease implementation must include this grant-creation fence before the OAuth disconnect guarantee can be considered complete.
