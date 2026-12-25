# Desktop account-scoped memory recovery

**Status:** Core account isolation is now partially implemented on canonical `main`; account-bound portable backup/restore and cross-platform acceptance remain open.

## Current-main finding — 2026-12-21

The desktop memory composition on `main` now requires the authenticated actor and derives separate account namespaces. The following work remains:

- `ui/desktop/memory.py:create_desktop_memory()` now requires `actor_id` and uses opaque account-scoped filenames and keyring labels derived from `(profile_id, actor_id)`.
- `ui/desktop/launch.py` supplies `identity.actor_id` from the authenticated session.
- The encrypted backend now uses descriptor-bound no-follow reads and a cross-process key-creation lock. Account-scoped keys never inherit the shared legacy default key; the old profile-wide ciphertext is not opened by the new account-scoped path.
- `CompanionMemory` now serializes operations with invalidation; desktop logout invalidates the facade before slower task and credential cleanup.
- Regression tests now cover two-account storage separation, cross-account read/delete isolation, missing account-key fallback and stale-facade invalidation. These tests have not yet been executed in this environment.

Do not treat encryption alone as account isolation. The key and ciphertext namespace must both be bound to the live authenticated account.

## Historical implementation evidence

- [PR #1073](https://github.com/trivenico/Yuki/pull/1073), `security/account-scoped-desktop-memory`, contains account-scoped filenames and keyring labels, stale-facade invalidation, legacy-key non-inheritance, and account-bound backup/restore tests. It remains open and draft.
- The PR is 129 commits ahead and 178 behind current `main`; its 18 changed files are a useful patch inventory, not a safe wholesale merge.
- The existing `integration/conversation-erasure-knowledge-dec19` lineage also contains the account-scoped memory composition and expanded logout regressions, but is 2,105 commits ahead and 71 behind current `main`. Do not merge or copy its launcher wholesale.
- The account-erasure and owner-memory erasure work in PRs #1598, #1599 and #1606 is separate from desktop account isolation. A local memory erasure adapter is not a complete account deletion workflow.

## Required dependency-aware recovery

Recover and validate the following as one coherent security slice against current-main APIs:

1. Derive an opaque, domain-separated namespace from `(profile_id, authenticated actor_id)`; never place raw account IDs in paths, keyring labels or backup metadata.
2. Require the actor ID from the live authenticated desktop session at memory construction. Never accept it from UI or request input.
3. Remove profile/default-key fallback for account-scoped ciphertext. Missing account keys must fail closed; old profile-wide ciphertext and keys remain quarantined and are never assigned to the first account.
4. Make encrypted file reads descriptor-bound with no-follow and file-type/link-count/size validation where supported. Document Windows reparse-point and ACL limitations until a Windows-safe implementation is tested.
5. Permanently invalidate the memory facade at the start of logout and serialize reads, writes, context retrieval and consent changes against invalidation. Retained stale references must become unusable.
6. Bind portable backup metadata and restore to the exact authenticated account namespace. Require explicit opt-in for memory-key export and reject cross-account restore. Keep memory-key export disabled if this binding is not available.
7. Add same-profile/two-account tests for independent ciphertext and keys, read/write/delete/clear isolation, session switching, logout invalidation, missing-key behavior, legacy quarantine and account-bound backup/restore.
8. Update desktop UI, launcher, controller and documentation without replacing unrelated current-main lifecycle, voice, worker or shutdown behavior.

## Release gates

- Linux, macOS and Windows exact-head CI for memory, authentication, desktop lifecycle and backup/restore.
- Verify account isolation through public facades, not just distinct filenames.
- Verify logout invalidation before slower task/credential cleanup begins.
- Review keyring rollback and restore publication failure paths.
- Complete a fresh install and upgrade/legacy-profile migration review.
- Keep #1072 open until all acceptance criteria are demonstrated. Keep #1073 draft/unmerged until its changes are reconciled and exact-head checks pass.

This document records an integration blocker and a recovery plan. It does not claim the fix is already present or that desktop memory is production-safe for multiple accounts.


## Current implementation boundary

Portable account-memory key export/import is deliberately blocked in `ui/desktop/controller.py` until the encrypted archive envelope and restore path are updated to authenticate the account namespace. The regular profile backup may preserve encrypted account ciphertext, but it does not make that memory portable to a different keyring. Do not enable memory-key export/import or claim cross-device memory restore until that work and its tests are integrated.


## Reconciliation against current main — 25 December 2026

The earlier note above saying portable account-memory key export/import is blocked is stale. Reinspection of the current `main` files confirms that the account-bound backup path has since been implemented:

- `ui/desktop/controller.py` derives the account namespace from the live authenticated session identity. It requires explicit `include_memory_key=True` when account ciphertext exists, refuses legacy profile-wide memory, and passes the authenticated actor ID to the backup service.
- Restore requires explicit `import_memory_key=True` and passes the live session actor ID; it does not accept an actor ID from the archive or UI.
- `ui/desktop/backup.py` wraps the account memory key inside the encrypted archive using a domain-separated key and authenticated metadata. The account namespace is verified against the authenticated actor before key installation. A wrong-actor restore is rejected before publication.
- The current `tests/test_desktop_backup.py` includes account-bound backup/restore, wrong-actor rejection, keyring non-mutation on rejected restore, and keyring rollback/publication-failure coverage. The current `tests/test_desktop_memory.py` covers same-profile account separation, cross-account read/delete isolation, stale-facade invalidation, and legacy-key non-inheritance.

This corrects the historical implementation-boundary paragraph above; it does not close issue #1072. Remaining acceptance gates are exact-head CI on Linux, macOS and Windows; independent review of the account identity and keyring rollback boundaries; fresh-install and upgrade/legacy-profile migration checks; and end-to-end restore/lifecycle verification on each supported OS. The branch for PR #1073 remains highly divergent (129 commits ahead / 1,697 behind at this comparison) and must not be merged wholesale. No PR or issue state was changed and no local tests were run in this audit.
