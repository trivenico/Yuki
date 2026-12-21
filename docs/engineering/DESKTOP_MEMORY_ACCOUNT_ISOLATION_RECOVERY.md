# Desktop account-scoped memory recovery

**Status:** Required security work; not yet integrated into canonical `main`.

## Current-main finding — 2026-12-21

The desktop memory composition on `main` is still profile-scoped:

- `ui/desktop/memory.py:create_desktop_memory()` accepts only a keyring module and writes the shared `memory.enc.json` file.
- Its keyring label is derived from `profile_id`, not the authenticated account.
- `ui/desktop/launch.py` calls `create_desktop_memory(self.sessions.keyring)` after login but does not pass the authenticated `identity.actor_id`.
- Therefore two different authenticated accounts using the same OS profile can share the same encrypted memory namespace. This is the data-isolation issue tracked by [#1072](https://github.com/trivenico/Yuki/issues/1072).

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
