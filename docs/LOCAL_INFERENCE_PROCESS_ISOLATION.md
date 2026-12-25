# Local inference provider process isolation

## Execution model

`LocalInferenceWorker` remains the owner of inference-job claims and lease
renewal. Provider readiness and generation run in a fresh Python
`multiprocessing` child created with the cross-platform `spawn` start method.
The child reconstructs only the exact `OllamaProvider` type from its validated
base URL, model ID and timeout. It does not receive the device credential,
database handle, job lease token, or authority to update inference state.

The parent:
- owns the authenticated job lease and renews its exact claim token;
- supervises the child against a monotonic wall-clock deadline and a parent-side cancellation event;
- validates generation inputs as finite JSON, caps the serialized request at 1.05 MB, and accepts only a bounded JSON result over a one-way pipe;
- terminates, then kills if necessary, a child that exceeds the deadline or loses its lease;
- commits output only after the child returns and the lease remains valid.

The child never writes the job database. An uncertain provider operation is
not automatically replayed; the job lease is allowed to expire and the owner
must explicitly retry under the existing retry policy.

## Worker lifecycle

The inference worker exposes two host-owned entrypoints:

- `run_once()` performs one finite claim/execute cycle.
- `run_forever()` performs bounded polling with capped idle waits, exponential
  error backoff, a consecutive-error shutdown threshold, and a health summary.
- `close()` requests shutdown and signals cancellation to an in-flight
  isolated provider operation. Late provider output is not committed.
- The worker does not create its own service process, daemon thread, listener,
  or automatic restart loop. A trusted local service host must own process
  creation, OS resource limits, health monitoring, and shutdown/join semantics.
- The authenticated web/API launcher does not start local inference workers.
  A paired device runtime must supply the authenticated device credential and
  the allowlisted local provider configuration before a worker can be composed.

A stopped worker reports `status="stopped"`; authorization failure or repeated
cycle failures report `status="degraded"` and a stable stop reason. Operators
must treat degraded health as requiring intervention, not as an idle worker.

## Boundaries and limits

- Each executor instance serializes its own provider operations.
- The inference worker also serializes `run_once` per instance.
- Generation input is detached into a finite JSON-only payload before process creation; message/tool counts and the serialized 1.05 MB request cap are enforced in the parent, avoiding unbounded or arbitrary-object multiprocessing pickle payloads.
- Provider output/IPC is capped at 2.1 MB and final persisted output remains
  subject to the worker's stricter configured output limit.
- Only the exact built-in `OllamaProvider` can use the process executor.
  Test doubles and alternative adapters must inject a deliberate executor;
  subclasses are not silently run in-process.
- The child is spawned without inheriting the parent's live Python thread
  state. Provider redirect rejection and URL validation remain in the adapter.
- The process boundary is not an OS-enforced memory sandbox. The current code
  bounds request/response sizes, but does not yet impose per-child RSS/virtual
  memory limits or a fleet-wide process quota.
- The hard-deadline tests must run on every supported OS. A dedicated
  macOS focused-test job has now been added; macOS support remains unverified
  until that job passes on the current main commit.
- Process startup, OS scheduler stalls, and pathological kernel/process cleanup
  cannot be advertised as mathematically strict real-time guarantees.

## Verification required before closing issue #562

The focused executor suite now covers normal execution, trickling and
non-returning providers, lease-loss cancellation, rejected provider subclasses,
process-start failure cleanup, and child exit without a result. Run
`tests/test_isolated_ollama_execution.py` and
`tests/test_local_inference_worker.py` on Windows, macOS and Linux, including
the never-returning and continuously trickling provider cases. Then run the
full supported CI matrix on the exact main commit. Add OS-specific memory
limits and fleet-wide admission before claiming resource-bounded isolation.
