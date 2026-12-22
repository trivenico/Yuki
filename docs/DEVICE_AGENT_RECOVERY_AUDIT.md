# Device-agent and resource-scheduling recovery audit

Date: 2026-12-21

## Canonical main state

The canonical branch already contains the paired-device credential and inference-job foundation:

- `core/device_pairing.py` issues short-lived, single-use pairing challenges and revocable bearer credentials.
- `core/inference_jobs.py` stores owner-scoped jobs and uses expiring, hashed worker leases.
- `api/inference.py` exposes the existing pairing and inference-job HTTP surface.
- `api/runtime.py` composes the pairing and inference-job services when both are supplied.

The current `api/conversations.py` constructor does not accept a device-agent service and does not expose a device-heartbeat route. Therefore, adding a heartbeat registry alone would not make paired devices usable end-to-end.

## Historical recovery candidates

The historical `feature/device-agent-client` branch contains a coherent candidate set:

- `core/device_agent.py`: authenticated, sequence-checked heartbeat metadata registry, bounded hardware capability validation, and optional capacity publication.
- `core/device_agent_client.py`: HTTPS-first heartbeat client and effective resource discovery, including Linux cgroup mount-aware discovery.
- `core/device_resource_reservations.py`: authenticated capacity publication and expiring resource leases with fencing tokens.
- `core/distributed_model_scheduler.py`: deterministic best-fit placement decisions and optional reservation-backed placement.
- `tests/test_device_agent.py`, `tests/test_device_agent_api.py`, `tests/test_device_agent_client.py`, `tests/test_device_resource_reservations.py`, `tests/test_distributed_model_scheduler.py`, and `tests/test_effective_container_resources.py`.

That branch is 20 commits ahead and 1,039 commits behind `main` (diverged). The separate `feat/effective-container-resources` branch is 17 commits ahead and 1,039 behind. Neither is safe to merge wholesale.

## Newly verified inference-worker reconciliation (2026-12-21)

The historical worker stack is not a drop-in port:

- Current `main/automation/local_inference_worker.py` uses the existing `lease_token` completion contract exposed by current `main/core/inference_jobs.py`.
- Historical PR #582 introduced a different `claim_generation` + `claim_token` contract on `feature/distributed-model-placement`.
- PR #600 fixed stale-claim completion for that historical contract, but it was merged into `feature/distributed-model-placement`, not into `main`.
- PR #584 (remote client fencing) was closed unmerged and likewise targets the historical worker foundation.
- PR #538 remains a broad draft with a non-mergeable stacked history. Its discussion records earlier mismatches between remote/local workers and the claim-fencing contract.

Therefore, do not cherry-pick the worker changes from #600 or #584 into current main without first choosing one canonical lease/fencing model and migrating the service, local worker, remote API, client and tests together. The current `lease_token` contract is already present on main; preserving it is the lower-risk route unless a demonstrated security gap requires a coordinated migration.

The same audit found that PR #592's mountinfo-aware cgroup resolver is contained in an intermediate resource branch. Its path-resolution tests are useful recovery material, but it has not been established as part of the current main client/runtime. Port it only alongside the complete current resource-discovery module and tests, not as a detached helper.

## Integration blockers before porting

1. The candidate API wiring modifies `api/conversations.py` and `api/runtime.py`. It must be reconciled against the current API/runtime contracts, not copied as a branch-level merge.
2. The historical `DeviceAgentService` creates its own SQLite database directly; it does not use the current `prepare_private_sqlite_path` hardening helper. The reservation store also needs a private-path review. Do not expose either store to production until this is fixed and tested.
3. The heartbeat service and reservation ledger coordinate capacity publication across separate SQLite transactions. Crash recovery, stale-sequence fencing, revocation races, and outbox replay need adversarial tests on the integrated composition.
4. The client sequence file uses a temporary file and replace, but concurrent writers and crash durability need explicit handling and tests.
5. Resource placement is a decision, not execution. A placement result must not be interpreted as a dispatched workload. Execution requires a separate host-authorized worker boundary, fresh approval, isolation, cancellation and audit.
6. The current main inference API and job worker are separate from this candidate scheduler. Do not imply distributed inference is active until an explicitly authorized execution adapter connects them.

## Safe port sequence

1. Port and harden the device heartbeat registry and client independently; add focused API routes using the existing authenticated conversation runtime and separate device bearer authentication.
2. Add reservation storage with the repository's private SQLite path controls, owner/session validation, atomic admission, fencing and revocation tests.
3. Port the pure placement scheduler and test it against current heartbeat schemas.
4. Add one explicit, bounded integration path from placement to a reservation-backed worker. Keep it disabled until host isolation and execution authorization are verified.
5. Run focused tests, the full quality gate, and cross-platform client tests on the exact `main` commit before describing the feature as complete.

## Non-goals and safety boundaries

- Heartbeats report bounded metadata; they do not authorize commands or remote code execution.
- The scheduler selects one eligible device for one workload; it does not pool device memory or automatically launch work.
- GPU discovery is optional. Unknown capacity must remain unknown, not be treated as free capacity.
- A paired device is not automatically a trusted execution host for arbitrary code.
- No historical branch is merged, no PR is created, and no branch is deleted by this audit.

## Acceptance evidence still required

- Private database path and file-permission tests on supported platforms.
- Authenticated owner isolation, device revocation, replay/out-of-order heartbeat and stale capacity tests.
- Crash/restart and outbox replay tests around cross-store capacity publication.
- Atomic reservation contention, idempotency, expiry, fencing and stale-worker rejection tests.
- API authentication, request-size, rate-limit and response-shape tests.
- Effective CPU/memory discovery tests for cgroup v1/v2, mount namespaces and unknown usage.
- Exact-head focused CI and full quality gates.


## Current-main implementation increment (2026-12-21)

The first isolated code increment has now been added directly to `main`:

- `core/distributed_model_scheduler.py` provides deterministic, best-fit, single-device placement decisions.
- `tests/test_distributed_model_scheduler.py` covers best-fit ordering, offline/busy rejection, explicit GPU requirements, device allowlists, unknown-capacity fail-closed behavior, duplicate/malformed device records, bounded inventory, fractional CPU millicores, serialization, and boolean-as-integer rejection.
- The scheduler accepts registry-shaped snapshots but does not itself authenticate their origin. Callers must supply fresh, authenticated registry records.
- Placement is explicitly plan-only. No dispatch, reservation, model download, process execution, or memory pooling is performed.
- The module is not yet composed into the authenticated device API or `main.py` CLI. That wiring depends on first integrating and hardening the heartbeat registry, private SQLite storage, and reservation lifecycle.

The new source and test files were pushed to `main` in commits `464484f` and `a1fbc58`. GitHub Actions was triggered for the test commit; the initial workflow response showed jobs queued/pending, so no test pass is claimed.


## Current-main heartbeat registry increment — 21 December 2026

The following changes have since been ported directly to `main` as a narrow adaptation of the historical device-agent work:

- `core/device_agent.py` now stores authenticated heartbeat metadata in the same private SQLite database as device pairing. It uses `prepare_private_sqlite_path`, rejects a separate database path, and authenticates the bearer token inside the same `BEGIN IMMEDIATE` transaction that advances the monotonic heartbeat sequence. This serializes heartbeat updates against credential revocation.
- Capability input is allowlisted and bounded: fixed OS/architecture strings, integer CPU/memory/storage quantities, at most eight GPU records, and a 12 KB serialized metadata ceiling. Commands, executable payloads and arbitrary fields are rejected.
- Active registry listing joins the paired-device table and excludes revoked credentials. Heartbeat sequence replay and out-of-order updates are rejected.
- `api/inference.py` exposes opt-in `POST /v1/devices/heartbeat` using the separate device bearer credential and `GET /v1/devices/registry` using the authenticated owner session. Invalid device credentials return 401; owner identity is never accepted from request JSON.
- `api/runtime.py` accepts an optional `DeviceAgentService` and verifies it references the exact configured pairing service before composing the authenticated API.
- Added `tests/test_device_agent.py` and extended `tests/test_inference_api.py` for private storage, same-database composition, replay rejection, revocation, owner isolation, bearer/session separation and route behavior.

Commits: `93065b9`, `0839da1`, `c391dd0`, `9a20c66`, `0c52c76`, `54a919a`, `0d9b6d8`, `b30a5da`, `64fcd2a`, `f597b8b`, `04cacba`.

The runtime API accepts the registry as an explicit dependency; the default launcher has not yet been verified to construct and inject it. The device heartbeat client, capacity outbox, reservation ledger, scheduler-to-reservation authorization, and worker dispatch remain separate integration tasks. Heartbeat metadata is not proof that a device is safe to execute arbitrary workloads.

At exact head `04cacba5b2467235cc4b6366aec9ad41374ccd39`, GitHub Actions returned 17 push-triggered workflow runs: all 17 queued/pending/in progress, with no completed result in the snapshot. No test pass or full quality-gate pass is claimed. The feature remains opt-in until the canonical launcher, focused API tests, cross-platform checks and security review complete.


## Current-main heartbeat client and CLI increment — 21 December 2026

A compatible subset of the historical device-client branch is now integrated on current `main`:

- `core/device_agent_client.py` reports bounded host metadata, including effective CPU millicores and memory constrained by Linux cgroup v1/v2 limits. Cgroup membership is resolved against mountinfo and symlink/path escapes are rejected.
- The client uses HTTPS for remote endpoints (plain HTTP is limited to loopback), a separate paired-device bearer token, bounded response/payload sizes, and a persistent monotonic sequence file.
- Sequence advancement now uses an OS-level file lock (POSIX `flock` or Windows `msvcrt` locking), restrictive file permissions where supported, flush and fsync. This prevents concurrent client processes from reusing a sequence number.
- The API acknowledgement contract is `{"heartbeat":{"sequence":N,...}}`; the recovered historical client expected a different response shape. The current-main client has been adapted to validate the actual API response before accepting an acknowledgement.
- The registry now accepts bounded `cpu_millicores` values reported by the client, with a ceiling of 4,096,000.
- `yuki_cli.py` adds `device-agent`; because `main.py` delegates CLI arguments to `yuki_cli.run_cli`, the canonical entrypoint exposes it as `python main.py device-agent --endpoint https://...`. The device token is read only from `YUKI_DEVICE_TOKEN`; endpoint and sequence-file environment variables are also supported. The command does not initialize a model provider and does not execute remote tasks.
- Added `tests/test_device_agent_client.py`, `tests/test_effective_container_resources.py`, and CLI tests for parser wiring and missing-credential behavior. API tests assert stale heartbeat sequences return HTTP 409.

The client has not yet been run on Windows/macOS/Linux in this work session. OS-level locking and cgroup behavior still require platform CI and real container validation. This is a heartbeat/metadata client only; it is not a remote execution agent.

The old reservation branch is not ported yet. Its current implementation uses a separate SQLite file without `prepare_private_sqlite_path`, and it has cross-database device-revocation/capacity races that require a designed transaction/outbox boundary. No reservation or distributed inference capability is claimed.

## Fractional CPU placement safety correction — 22 December 2026

The scheduler previously treated a legacy `cpu_cores` value as an exact whole-core capacity whenever `cpu_millicores` was absent. That compatibility fallback could overstate effective capacity when a device process was constrained by a fractional cgroup/container quota.

Current `main` now requires the effective `cpu_millicores` value for placement. Legacy-only snapshots are rejected with `insufficient_or_unknown_cpu` until the device reports a fresh effective-capacity heartbeat. The `cpu_cores` field remains accepted as descriptive compatibility metadata, but it is not used to authorize placement.

Regression coverage updates the normal test fixture to include effective millicores and verifies that a legacy-only record cannot be selected. This remains a read-only placement decision; it does not reserve capacity or dispatch inference.

Commits: `08e6333` (scheduler fix) and `673f5e6` (regression tests). Exact-head GitHub Actions was queued/pending when checked; no test pass is claimed. Issue #573 remains open pending CI and the wider scheduler/reservation acceptance criteria.
## Device revocation/heartbeat race verification — 22 December 2026

The current-main implementation addresses the check/use race by using the pairing database write transaction for both heartbeat authentication/state advancement and device revocation. DeviceAgentService.list_devices() joins against active pairing credentials, so revoked devices are excluded immediately even when their last heartbeat is recent. Revocation leaves the heartbeat row intact for audit rather than deleting history.

A concurrency regression test races a sequence-advancing heartbeat against revocation, then verifies that every heartbeat attempted after revocation returns is rejected, the device is absent from active presence, and the historical heartbeat row remains. This supplements the existing post-revocation heartbeat rejection test.

The test has been added to tests/test_device_agent.py; it has not yet been executed locally. Issue #565 remains open until exact-head CI confirms the race test and API-level revocation behavior is accepted. The active registry intentionally lists active devices only; revoked status is retained in the pairing database for audit, not exposed as an active device record.

## Re-pairing identity isolation regression — 22 December 2026

Added a regression test proving that re-pairing the same owner/device display name creates a distinct device identity. The old heartbeat remains historical but does not reappear in the active-device listing; the replacement becomes visible only after its own heartbeat, and the revoked token remains unusable. This verifies identity isolation at the service layer. The HTTP/API revoked-status representation remains an explicit acceptance gap; active listing intentionally filters revoked devices rather than returning a revoked record.



## Owner-scoped device history API — 22 December 2026

The active registry contract remains unchanged: `GET /v1/devices/registry` returns heartbeat records for active paired devices only. A separate authenticated `GET /v1/devices/registry/history` endpoint now exposes a bounded (100-record), owner-scoped view of all pairings, including revoked devices and devices that have never sent a heartbeat.

History records include pairing name/creation time, nullable heartbeat metadata, an explicit `revoked` flag and `revoked_at` timestamp. A revoked device is always serialized with `online=false`; a device with no heartbeat has null sequence/timestamps, empty capabilities and `online=false`. The response does not expose bearer tokens, token hashes or owner IDs. The owner identity is taken exclusively from the authenticated session.

Implementation commits on `main`: `c872a2e` (history query), `2a45522` (authenticated route), `1f1b096` (revocation/owner-isolation test), and `3d8bae0` (never-heartbeated pairing test). The tests are committed but exact-head CI is still running; no local test execution or CI pass is claimed. Issue #565 remains open until exact-head checks and broader API/security acceptance are complete.
