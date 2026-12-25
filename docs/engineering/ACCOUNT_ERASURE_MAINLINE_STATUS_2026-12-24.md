# Account-erasure mainline status — 2026-12-24

## Scope of this increment

The account-erasure ledger previously landed on `main`, but the canonical
`ConversationStore` did not yet expose the owner-work fence contract consumed
by the coordinator proposed in PR #1606. This increment adds that contract at
the conversation persistence boundary without importing the divergent PR's
runtime, API, worker fleet, OAuth or Knowledge Core stack.

## Mainline implementation

- `core/conversation_store.py`
  - Adds a durable `owner_work_fences` table keyed by the authenticated owner
    identifier, with a request binding that cannot be rebound.
  - Adds idempotent `fence_owner_work`, `is_owner_work_fenced`, and a bounded
    `owner_work_write_guard` for coordinating external owner-store writes.
  - Rejects new conversation creation, message appends, generation leases,
    lease renewal, checkpoint updates, archival and per-conversation deletion
    after the fence is committed.
  - Converts a running generation to `cancelled` when it attempts to finish
    after its owner has been fenced. Lease release remains available so
    already-running work can drain.
  - Adds `delete_all_owner_conversations`, which requires the matching fence,
    refuses deletion while any generation lease or run remains, deletes only
    the target owner's conversations, and verifies remaining conversation,
    message, lease and run counts before committing.
  - The permanent fence row is retained after deletion to prevent later writes.

- `tests/test_conversation_store_erasure_fence.py`
  - Covers write rejection, idempotent request binding, active-work blocking,
    deletion verification, retained tombstones and cancellation behavior.

## Safety boundary

This is a conversation-store primitive, not a completed account-erasure
service. The following are still not composed into the canonical runtime:
authenticated erasure intake/status API, trusted coordinator, service
supervisor and scheduler, memory and learning deletion, Knowledge Core
deletion, OAuth remote revocation and local credential deletion, paired-device
revocation, artifact/backup/replica inventory, and final cross-store
verification. A completed ledger stage must never be inferred merely because
a request was accepted or a local conversation store was cleared.

The separate `core/owner_erasure_fence.py` primitive also remains present.
Its relationship to the conversation-store fence must be reconciled before
claiming one unified owner-erasure boundary across every writer and restore
path. Every owner-data writer and backup/restore path must participate in the
same durable fence protocol before account-wide erasure can be enabled.

## Legacy PR reconciliation

PR #1606 contains a broad 272-file integration stack. Its account-erasure
coordinator/runtime/scheduler/supervisor/worker and authenticated API are
valuable recovery candidates, but the PR also changes device revocation,
cloud consent, skill installation, storage routing, backup/restore, learning,
Knowledge Core and many unrelated runtime files. The entire branch is not
safe to merge as one unit.

PR #1608 is only a host-composition layer over an OAuth erasure service that
is not on `main`; its imports must not be cherry-picked independently.
PR #1599 contains useful owner-memory and storage hardening, but it is also a
large divergent stack. Continue with dependency-ordered vertical slices and
exact-head tests rather than wholesale branch merges.

## Validation status

- Source and regression-test changes were pushed directly to `main`.
- GitHub Actions runs for the latest main commit were queued when checked.
- No passing CI result or local test execution is claimed in this record.
- The application is not declared production-ready by this increment.


## OAuth local-store deletion increment

A focused subset from PR #1600 was recovered to main:

- `SQLiteOAuthCredentialVault.delete_owner(owner_id=...)` removes only that
  owner's locally encrypted credential rows in one immediate SQLite
  transaction.
- `SQLiteOAuthConnectionRegistry.delete_owner(owner_id=...)` removes only
  that owner's non-secret connection metadata in one immediate transaction.
- Regression tests cover owner isolation, idempotent repeated deletion and
  rollback when SQLite rejects a deletion.

These are low-level local deletion primitives only. They do not revoke provider
grants, do not prove provider-side disconnection, do not establish a durable
OAuth erasure tombstone, and do not fence concurrent token writes. They must
not be called as a complete OAuth erasure workflow.

PR #1608's `OAuthErasureService` is not safe to import by itself. It expects
additional registry/vault contracts including write-fence binding, per-owner
erasure tombstones, key-reference inventory and a durable per-account remote
revocation journal. Those contracts are not supplied by the small PR #1600
patches recovered here. Remote revocation must be confirmed before deleting
the only local token copy; ambiguous provider responses require operator
reconciliation rather than blind retries.


## Shared OAuth writer-fence composition

The OAuth credential vault and connection registry now accept the same
`OwnerErasureFence` instance used by the account-erasure system. When supplied,
credential creation, refresh-token rotation and connection registration hold
the shared fence's bounded write guard for the complete local transaction.
Tombstone creation therefore serializes with those writes: an in-flight write
finishes before the tombstone, or a later write observes the tombstone and is
rejected.

The explicit host factory `build_oauth_credential_vault` now accepts the fence
and passes it into the vault. Tests cover tombstone rejection through the host
factory and directly through both stores.

This is an opt-in composition contract, not yet a claim that every OAuth
runtime instance is protected. The production host must construct one durable
fence database and pass that same instance to the vault and connection
registry, as well as all future owner-scoped OAuth writers. The current standard
web launcher does not initialize or mount the OAuth runtime, so no implicit
OAuth key initialization or credential migration has been introduced.


## Shared owner-memory erasure fence composition — 25 December 2026

- Added OwnerErasureFence.owner_read_guard, which serializes owner reads with tombstone creation and rejects reads after a tombstone is committed.
- OwnerMemoryService now accepts the shared fence. Status, list, insights and retrieval context use the read guard; consent enabling and memory creation use the write guard. Explicit forget/erase and consent withdrawal use the cleanup guard so deletion remains possible after erasure starts.
- The standard web launcher constructs the fence at workspace/owner-erasure.sqlite3, the same durable database used by create_conversation_store, and injects it into owner memory.
- Added unit tests for tombstone read rejection, read/tombstone serialization, memory write/read rejection and post-tombstone cleanup. Added a launcher composition test that verifies both services share the same fence database.
- This closes the memory-vs-conversation write/read gap for the standard SQLite web launcher. It does not prove every CLI, desktop, PostgreSQL, backup/restore, learning, knowledge, OAuth, device, export, log or replica writer participates. Account-wide erasure remains incomplete until all stores and restore paths share one fence and each deletion stage has independently verified evidence.
- CI status at the recorded commit: 17 Actions runs were pending/queued; no completed result was observed. No local test execution or production-readiness claim is made.


## Authenticated memory API tombstone behavior — 25 December 2026

- The authenticated memory API now maps OwnerErasureTombstoned to HTTP 410 with the stable response code account_erasure_in_progress rather than exposing an unhandled runtime exception or reporting a generic storage outage.
- Added an API regression test covering read/write rejection after tombstoning and continued explicit cleanup via DELETE /v1/memory.
- This response mapping is part of the standard web API path only; all other owner-data APIs still require their own reviewed erasure behavior.


## Historical PR reconciliation — focused erasure and memory review — 25 December 2026

Reviewed PRs #1608, #1600, #1598, #1599, #1597 and #1073 against current main. This is a targeted review, not an exhaustive review of every open PR or branch.

| PR | Finding on current main | Disposition |
| --- | --- | --- |
| #1600 OAuth owner erasure adapters | OAuth credential-vault and connection-registry delete_owner primitives already exist on main. These are local-row deletion only; remote provider revocation and complete erasure orchestration are not implied. | Do not duplicate methods. |
| #1608 OAuth erasure runtime composition | Its runtime wiring depends on core/oauth_erasure_service.py, which is absent from main. | Not ported. The missing service depends on broader store tombstones, journal and remote revocation contracts from #1598. |
| #1598 account erasure lifecycle | The durable ledger exists on main, but the PR introduces a large multi-store coordinator, worker, supervisor, OAuth revocation journal, Knowledge Core erasure and many cross-cutting migrations. | Do not cherry-pick the broad stack. Review each adapter and its current interfaces independently. |
| #1599 owner memory hardening and production bootstrap | Broadly changes storage, worker, memory and production bootstrap boundaries. | Not ported wholesale; current main must be reviewed against the exact security contracts first. |
| #1597 permanent conversation deletion | Owner-scoped ConversationStore.delete_conversation, authenticated DELETE route and tests are already present on main. | Capability already represented; avoid duplication. |
| #1073 desktop memory isolation | Current desktop memory uses the encrypted memory store with profile/account-scoped file naming. | Existing foundation; desktop erasure-fence participation remains separate acceptance work. |

Additional regression coverage now verifies that a tombstoned owner cannot read memory consent or re-enable consent through the authenticated API; explicit memory cleanup remains available.

This review reinforces that the standard web memory fence is not a universal account erasure implementation. Desktop memory, learning, Knowledge Core, OAuth remote grants, device credentials, exports, logs, backups and replicas require individually composed and verified stages.


## Additional branch and CI workflow reconciliation — 25 December 2026

Targeted branch comparisons against current main:

| Branch | Ahead | Behind | Disposition |
| --- | ---: | ---: | --- |
| privacy/owner-memory-erasure-clean | 1692 | 1430 | Deeply diverged; do not merge. |
| privacy/oauth-local-erasure-adapters-clean | 1376 | 1430 | Deeply diverged; do not merge. |
| fix/host-owned-oauth-erasure-composition-dec19 | 1876 | 1430 | Deeply diverged; do not merge. |
| brain/owner-memory-context-backend | 68 | 1430 | Historical launcher/runtime stack; review individual contracts only. |
| feat/yuki-memory-intelligence | 88 | 2301 | Historical conversation/memory implementation; not a safe merge base. |
| feature/local-semantic-memory-retrieval-v2 | 75 | 2250 | Historical inference/device stack; not a safe merge base. |
| learning/experience-insight-engine-v1 | 15 | 1499 | Compare isolated learning interfaces; no branch merge. |
| agents/100-specialist-catalog | 112 | 1430 | Main already has bounded specialist catalog/runtime; no wholesale merge. |
| architecture/lightweight-canonical-launcher | 7 | 1430 | Current main's lightweight main.py is the canonical launcher; historical branch is not a merge candidate. |

PR #1423's old workflow concurrency patch was not ported. Current main already uses workflow-specific concurrency groups keyed by immutable commit SHA for the full quality-gate workflow, which preserves exact-commit evidence and is stronger than the stale branch's branch-name grouping. The main workflow directory currently contains 30 workflow files.

Branch inventory is still incomplete: targeted branch searches were performed for memory, erasure, OAuth, launcher, learning, specialist and AGI-related names, plus paginated branch samples. No branch was deleted, rewritten or merged.


## Desktop encrypted memory joins the shared erasure fence — 25 December 2026

- CompanionMemory now accepts an optional trusted owner ID and erasure-fence dependency. With a fence configured, memory reads and context retrieval use the owner read guard; consent enabling and memory writes use the write guard; explicit forget/clear use the cleanup guard.
- create_desktop_memory passes the authenticated desktop actor ID into that guarded facade. Desktop session composition constructs OwnerErasureFence at workspace/owner-erasure.sqlite3, the same database path used by create_conversation_store for SQLite conversation persistence.
- Added test_desktop_memory_uses_shared_owner_erasure_fence: verifies memory can be read before tombstoning, that listing/context/new writes/consent enabling are rejected after tombstoning, and that explicit cleanup remains possible.
- This closes the desktop encrypted-memory read/write admission gap for the standard SQLite desktop runtime. It does not delete the encrypted memory file or revoke its OS-keyring encryption key, and it does not cover PostgreSQL conversation storage unless a shared fence is explicitly configured. Key destruction, backup/export, restore, cross-device replicas and the rest of the account-erasure coordinator remain acceptance work.
- Main commit: 3a12a519a3bd75aea3281f51b76416b40f060d3b. Exact-head Actions has 18 runs (17 queued, 1 pending) and no completed result. No local test execution or passing CI is claimed.


## Desktop encrypted-memory key erasure primitive — 25 December 2026

- Added an explicit owner-cleanup operation from CompanionMemory to EncryptedMemoryStore.destroy_encryption_key().
- The encrypted store takes the per-keyring-account cross-process lock, compares the current OS-keyring value against its own DEK, refuses to delete a replaced key, calls the keyring deletion API, verifies the entry is absent, and drops/overwrites its own cached key reference. Repeated calls after successful deletion are idempotent.
- The ciphertext file is deliberately retained. This is cryptographic key erasure for the keyring-held DEK, not physical media sanitization, not deletion from exported backups, and not proof that every process/platform has no cached key copy. Python cannot promise secure zeroization of immutable byte copies. Existing owner-erasure guards must continue to fence all live access paths.
- Added regression tests for successful key deletion, missing-key fail-closed behavior, idempotency, refusal to delete a replacement key, and the desktop facade's cleanup path after an owner tombstone.
- Main implementation commit: 28b64c6922e9cafa60e6ac5a8d6aeba83459bcd2; follow-up cached-reference overwrite fix: 113c21936f2da517bca22bc0db38cac423bc3c07. Exact-head CI is still queued; no test pass is claimed.
- Remaining acceptance: encrypted backup key revocation/expiry, all-platform keyring behavior, process-wide cached-key fencing, physical ciphertext removal where safe, and coordinated multi-store erasure recovery.


## Additional historical capability reconciliation — 25 December 2026

- The old `feat/independent-agent-evaluation` branch is deeply behind current main (3 commits ahead, 2,308 behind at inspection). Its review engine is already present on main as `automation/agent_evaluation.py`, with stronger current-main constraints: immutable SHA-256 subject IDs, private SQLite path preparation, bounded per-subject reviews, fail-closed authorization, reviewer revocation filtering, and concurrency tests. Do not merge the stale branch.
- The old `feat/ollama-native-streaming` branch is also deeply behind (3 ahead, 2,297 behind). Native NDJSON streaming is already present on main in `providers/ollama.py`, with bounded lines/total output, mandatory final event, tool-name validation and normalized guarded proposals. The current main tests cover stream completion and consumer-close behavior. Do not merge the stale branch.
- PR #1608's OAuth runtime composition patch imports `core.oauth_erasure_service.OAuthErasureService`, which is not present on main. It is stacked on the broad PR #1598 account-erasure lifecycle. Main currently has owner-scoped encrypted OAuth vault/connection adapters and an owner-initiated disconnect service, but that disconnect operation is not an account-wide erasure coordinator. The PR's runtime wiring was not ported without its missing service contract and durable journal dependency.
- Other targeted branch comparisons (memory intelligence/hybrid retrieval, evaluation integration, first-party model registry, local inference supervisor, learning, and owner-scoped provider defaults) were divergent by hundreds to thousands of commits behind. Their changes were not merged wholesale. Recover individual contracts only after dependency and current-main test review.
- Five pages of branch search results (up to 500 branch entries) were inspected; inventory remains partial. No branch was deleted, rewritten, or merged. No PR was created, closed, merged, or retargeted.



## OAuth owner-erasure read fence — 25 December 2026

Main commits:
- `f706e9a7a2dcd4d0ba6582b44c86547ae5a3d8d7` — fence encrypted credential retrieval and account listing.
- `b56a3f4997c6f32122e5f802d075ed7cb50aedaa` — add credential read/list tombstone regression coverage.
- `1acb89941e0e60f65d1b196488c254166a724cdb` — fence OAuth connection metadata reads.
- `119cf9a79b0c6fa3bc4713fa3033af21fcea238c` — add connection registry read/list tombstone regression coverage.

The shared `OwnerErasureFence.owner_read_guard` now wraps `SQLiteOAuthCredentialVault.get/list_accounts` and `SQLiteOAuthConnectionRegistry.get/list_for_owner`. Constructor validation requires both read and write guard contracts when a fence is supplied. This prevents normal token/connection retrieval after the owner tombstone commits while preserving owner isolation.

Important limitation: these adapters still have optional fence injection for backwards compatibility, and the production OAuth runtime composition has not yet been proven to inject the same fence into every vault and registry instance. The owner-wide cleanup path also needs a deliberately scoped post-tombstone revocation/cleanup capability; do not weaken ordinary reads or the shared fence to make cleanup work. Remote provider revocation, durable outcome journaling, restart recovery, key deletion and cross-store completion remain open.

Targeted historical OAuth branches remain deeply divergent: `privacy/oauth-local-erasure-adapters-clean` is 1,376 ahead / 1,442 behind; `fix/host-owned-oauth-erasure-composition-dec19` is 1,876 ahead / 1,442 behind; `security/oauth-lifecycle-hardening` is 220 ahead / 1,516 behind. No wholesale merge was attempted.

Exact-head Actions lookup for `119cf9a79b0c6fa3bc4713fa3033af21fcea238c` returned zero runs. No local tests were executed; no pass is claimed. This is a focused read-boundary hardening, not a complete OAuth or account-erasure lifecycle.



## OAuth runtime erasure-fence composition — 25 December 2026

Main commits:
- `ec897adbaca65be27449192e2736b0d77090a4e5` — expose the connection registry's configured erasure fence as a read-only property.
- `082ffdc61fd8bd4c49b03dbe252082dfc9045c39` — require an owner erasure fence when mounting OAuth APIs and verify the registry fence resolves to the same database path.
- `7a100c3e15a3f8eba755099127d2be8e6533f863` — compare canonical resolved paths.
- `5e567ad2f467afc791e58041b852bd4880aea266` — reject missing and mismatched runtime fences in regression tests.

This closes one composition hole: an authenticated runtime can no longer mount OAuth connection APIs with an unfenced registry or a registry pointed at a different erasure ledger. Standalone registry construction remains backward compatible, but mounting it in the authenticated OAuth runtime now requires an explicit shared `OwnerErasureFence`.

Scope limitation: the standard `api/launcher.py` currently does not instantiate/mount OAuth connection APIs or an OAuth credential vault. The generic runtime accepts host-provided OAuth dependencies. This check validates the registry's fence database, but does not introspect provider-specific authorization/disconnect services to prove every underlying credential vault uses the same fence. Production OAuth provider composition and vault lifecycle therefore remain separate acceptance items. Remote revocation, durable journal/recovery, post-tombstone cleanup and all-store erasure are still outstanding.

No local test execution was available. Exact-head GitHub Actions status must be checked after the final documentation commit; no test pass is claimed.


## Local Brain learning erasure-fence composition — 25 December 2026

Main commits:
- `0ce27d8d110bf0e7c8b32ae5f1b32e580e865d5c` — inject a durable owner-erasure fence into local specialist worker learning.
- `5273a62e321201636708440ce3679d5a65668d78` — compose the same workspace fence through the Local Brain application runtime.
- `680e79242910bb785c0a6e7f24ead5556eeaae23` — test tombstone-denied local learning reads/writes and post-tombstone cleanup.
- `b90c666a7d68999073198d87f4eb7513f6fcf619` — assert the Local Brain builder passes the shared fence to its worker runtime.

The local worker factory now creates `owner-erasure.sqlite3` under its workspace when no fence is supplied, and accepts a host-supplied fence when one already exists. `build_local_brain_application_runtime` composes and passes the workspace fence into the worker. Thus local task outcome learning, direct consent reads and cleanup use the same tombstone serialization contract as the local runtime's other stores when they share the configured workspace.

Scope limitation: this fences the local worker's learning service; it does not establish that every local/desktop workflow store, specialist audit store, backups, exports, or other process-owned data stores participate in account erasure. The authenticated host must continue to supply a verified owner identity; prompts and workspace files are not identity sources. This is not complete account-wide erasure.

Exact `main` head at implementation: `b90c666a7d68999073198d87f4eb7513f6fcf619`. Exact-head Actions were queued/pending with no completed result at the time checked; combined status had no reported statuses. No local tests were executed and no CI pass is claimed.
