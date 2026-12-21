# PR #1521 — external skill catalog security review

**Review date:** 2026-12-21  
**Canonical base reviewed:** `main` at `92372ba2f3e4e186dcf22b5ef880328ba6b95868`  
**PR:** [#1521](https://github.com/trivenico/Yuki/pull/1521) — open, draft, unmerged

## Current mainline state

The safe data-only skill-pack parser and descriptor-bound byte-reading helper are already present in `core/skill_packs.py`. The external quarantine catalog module and its CLI lifecycle are not present on `main`; the PR must not be merged wholesale because it is stacked on a different base and has diverged substantially.

## Blocking finding: owner isolation is not enforced

The PR's CLI obtains an actor identifier using `load_or_create_local_owner_id(workspace)`, but places every catalog record under the same `workspace/external_skill_catalog` directory. Record filenames are derived from `skill_id`, not from an authenticated owner namespace. The catalog read/write methods do not accept or verify an owner identity.

Consequently, two local accounts that share a workspace can enumerate and mutate each other's catalog records. Recording an actor in the audit trail does not enforce access control. This is a security blocker, not merely a provenance issue.

A review comment documenting this finding was posted on PR #1521 (comment ID `7902260197`).

## Required correction before recovery

1. Make the catalog owner-scoped at its storage boundary. Derive a stable, domain-separated namespace from the authenticated owner identifier; never use a caller-supplied display name as identity.
2. Require the caller to provide the trusted owner identity when constructing/accessing the catalog. Do not provide a shared default catalog path that silently bypasses isolation.
3. Ensure the CLI uses its authenticated local owner ID and the desktop uses its authenticated session actor ID. Do not equate those identities or migrate one owner's records into another owner's namespace.
4. Add two-owner tests proving list, get, review, enable, disable, and revoke cannot cross owner boundaries, including same skill IDs in both namespaces.
5. Add race/atomic-publication tests for concurrent first creation and state transitions. The existing process-local lock is not a cross-process transaction.
6. Keep imported instructions as untrusted data. A catalog state of `enabled` must not itself register, load, or execute code.
7. Reconcile the registry with the existing CLI/desktop installed-skill stores only after a provenance-preserving per-owner migration contract exists.

## Issue #368 remaining scope

The issue remains open. In addition to the owner-scoped catalog blocker, outstanding acceptance work includes CLI/desktop lifecycle parity, runtime/dependency compatibility reporting, and Windows/Linux regression coverage for malformed manifests, unsafe paths, updates, removal, and pinning. Do not claim complete Agent Skills compatibility until those tests pass.

## Integration policy

- `main` remains canonical.
- No new PR, merge, branch deletion, or wholesale cherry-pick is authorized by this review.
- Recover only narrow changes after owner isolation, filesystem safety, and exact-head tests are verified.
- Do not describe catalog enablement as permission to execute a skill.
