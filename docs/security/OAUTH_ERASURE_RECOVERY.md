# OAuth account-erasure recovery

## Scope

The OAuth erasure service is a host-composed, owner-fenced stage. It revokes remote grants through a trusted provider adapter before deleting local credential and connection records. The service persists an attempt journal so a process restart does not repeat a remote operation whose outcome may already have occurred.

## Recovery behavior

| Durable journal state | Automatic behavior |
| --- | --- |
| No attempt | A trusted configured revoker may be called once. |
| `confirmed` with a valid redacted receipt | Continue local cleanup without calling the provider again. |
| `attempting` | Stop and require operator review; the process may have died after the provider acted. |
| `ambiguous`, `failed`, or `unsupported` | Keep local credentials and metadata; do not retry automatically. |

A confirmed remote revocation is not sufficient by itself to complete erasure. The service must also delete local credential and connection rows and verify both owner tombstones.

## Operator handling for ambiguous outcomes

1. Keep the owner work fence in place. Do not restore sessions or allow new OAuth writes for the owner.
2. Inspect the redacted erasure request and provider/account identifiers through the approved operational channel. Never copy access tokens, refresh tokens, authorization headers, or raw provider exceptions into tickets or logs.
3. Verify the remote grant state using the provider's official administrative interface or a trusted provider-side audit record.
4. Do not edit SQLite journal rows manually and do not rerun the erasure worker to force progress. The current service intentionally has no operator override API; an ambiguous journal remains blocked until a separately reviewed, audited reconciliation capability is implemented.
5. Escalate to the service owner to implement or approve that reconciliation path. Preserve the pending erasure request and evidence until the state is resolved.

## Restart verification

The regression test `test_confirmed_revocation_recovers_after_store_reconstruction` simulates interruption after the credential vault is cleaned but before the connection registry is cleaned. It constructs fresh registry, vault, and conversation-store instances against the same durable databases and verifies that the confirmed provider receipt is reused, local cleanup completes, and the provider callback is not repeated.

## Production integration requirements

- Supply a trusted provider revoker from the host; never synthesize one from user input.
- Compose the registry, vault, and conversation runtime against the exact same owner-work fence instance.
- Keep the erasure scheduler disabled unless the host supplies the complete trusted lifecycle composition.
- Alert on pending ambiguous/unsupported/failed attempts and on tombstones that remain in progress.
- Do not mark the overall account-erasure request complete until every required data-store stage has independently verified deletion and durable evidence.
