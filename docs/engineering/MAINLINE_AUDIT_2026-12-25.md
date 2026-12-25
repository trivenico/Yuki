# Mainline engineering audit — 2026-12-25

## Scope and evidence

This is a targeted mainline audit, not a claim that every historical PR, issue, or branch has been reviewed. The canonical branch was read at:

- `main`: `28edd09e4284541d9795fa68651ccf05ec5acfd5`

The audit checked the canonical launcher, hosted specialist runtime, provider factory/hybrid routing, specialist audit API composition, relevant open PR metadata and patches, and specialist-related branches. No PR was created, merged, closed, retargeted, or otherwise modified. No branch was changed or deleted.

## Verified mainline state

- `main.py` remains a small standard-library dispatcher for terminal, desktop, web, and CLI entrypoints. Domain composition stays in runtime modules.
- The hosted specialist control plane is composed by `automation/hosted_specialist_runtime.py`. It includes the curated specialist catalog, manifest store, activation registry, health stores, and a hosted task runtime whose authorization callback denies execution.
- The authenticated web launcher composes the hosted specialist control plane and durable specialist-tool audit store. `api/runtime.py` mounts the authenticated audit and specialist registry APIs.
- The local Brain runtime composes the hosted specialist registry and shares activation/provider-health dependencies with its worker runtime. Specialist activation remains explicit; catalog presence does not activate a handler.
- The cloud consent store and hybrid provider authorization seam exist. The standard web launcher does not supply the trusted principal, approval verifier, and request-bound authorization gateway required for cloud dispatch. Cloud execution therefore remains disabled/fail-closed.
- The local inference worker and reservation lifecycle are present, but the authenticated reservation-backed admission path remains unavailable when the reservation service is configured. Do not remove the fail-closed response until pre-claim reserve/bind and crash recovery are complete.
- The web launcher remains loopback-only; public deployment is not enabled by this audit.

## PR and branch recovery findings

### Specialist worker deployment chain

Reviewed PRs #1534, #1535, #1536, and #1537, plus related PRs #1550–#1555, #1578, and #1583.

- Activation governance, specialist manifests, provider health, authenticated specialist audit, manifest-authorized read tools, and hosted control-plane composition are already represented on `main`.
- The local Brain activation/provider-health integration from #1583 has already been selectively adapted into mainline composition. Its source PR remains open/draft; no PR state was changed.
- The worker process-manager layer from #1536/#1537 is not present on `main`. Its process adapter is host-injected and the PR explicitly does not provide a production OS process implementation, isolation policy, or automatic recovery. Adding only the adapter interface would not make specialist deployment production-ready.
- The old #1536 provider-health patch is not compatible as-is: it wraps `_connect()` in `closing()`, while mainline `ProviderHealthStore._connect()` is already a contextmanager that yields a connection and closes it in its `finally` block. Applying that patch would break the current connection contract. Keep the current mainline implementation.
- The specialist deployment branch is heavily stacked and diverged from main. Do not merge the full branch or import its 100+ commit stack wholesale.

### Cloud-consent chain

Reviewed #1610 and #1611. The request-bound grant store exists on main, but the canonical web launcher does not construct the complete trusted approval and gateway composition. Preserve fail-closed behavior until the end-to-end identity, owner approval, exact request binding, audit, provider-switch, and revocation path is tested.

### Broader integration branches

PR #1606 and related branches contain a large accumulated integration stack with account erasure, device revocation, inference reservations, cloud consent, and other changes. Its head is thousands of commits ahead of and substantially diverged from main. The PR itself documents unfinished recovery, launcher, security, and exact-head CI work. Do not merge it wholesale; recover capabilities only after file-level compatibility and security review.

## Exact-head CI snapshot

For main SHA `28edd09e4284541d9795fa68651ccf05ec5acfd5`, GitHub reported 17 push-triggered workflow runs, all queued at the time of inspection. The combined commit status returned no status entries. No local tests were run in this session. This is not a green CI result.

## Next safe engineering order

1. Complete exact-head CI and investigate any failures on the current main SHA.
2. Implement and validate a real host-owned worker process adapter with OS isolation, bounded resource policy, readiness handshake, shutdown, and crash recovery before exposing specialist execution.
3. Complete request-bound cloud-consent composition through authenticated owner approval and every provider creation/switch path; keep cloud dispatch disabled until accepted.
4. Complete inference reservation pre-claim admission and durable recovery without weakening claim-token, encryption, or no-replay guarantees.
5. Finish account-erasure coordination across all stores, credentials, remote grants, backups, replicas, and recovery journals before claiming account-wide erasure.
6. Continue the PR/branch audit in dependency order, comparing each capability against main and porting only independently validated, non-duplicate changes.

## Implementation policy

Python remains the orchestration and integration layer; TypeScript remains the UI layer. Rust, CUDA/C++, Triton, JAX, or Mojo/MAX should be introduced only for measured bottlenecks with reproducible benchmarks, tested fallbacks, and parity coverage. Everyday conversation can improve Yuki through consent-controlled memory, retrieval, feedback, and advisory learning signals; it must not silently retrain foundation-model weights. AGI/ASI are research ambitions, not current capabilities or release claims.
