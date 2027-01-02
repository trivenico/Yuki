# Supervised local inference worker

## Lifecycle

`InferenceWorkerSupervisor` provides an explicit, synchronous service loop around `LocalInferenceWorker.run_once()`. It starts no process, thread, timer, socket, or listener on import or construction. The host must own the supervisor's execution thread/process and provide a stop event.

The loop provides bounded idle polling, capped exponential backoff, a maximum consecutive-error limit, and immediate termination after device authentication failure. Its aggregate counters contain no prompt, provider response, endpoint, or credential data. Exception messages are deliberately excluded from logs because adapter exceptions can carry sensitive values.

## Worker outcome contract

Every worker result is validated before counters or recovery state are changed:

- An unclaimed result must be `idle` or `busy`, with no job ID or error code.
- A claimed result must have a bounded, non-empty job ID and one terminal status: `succeeded`, `failed`, `lease_lost`, or `cancelled`.
- Optional error codes must be bounded printable text. A `succeeded` outcome must not carry an error code; `failed` and `lease_lost` outcomes must carry one; `cancelled` may carry one when available.
- Malformed, contradictory, or incomplete outcomes count as transient supervisor errors. Repeated malformed results cannot reset the consecutive-error shutdown threshold.

A job result with `lease_lost` or `cancelled` is counted as a failed claim outcome; the supervisor never retries that job itself. Retry remains an explicit owner-authorized operation that creates a new job with lineage.

## Composition boundary

The OS-vault credential primitive already exists in `core/device_credential_store.py`. It provides owner/device-scoped lookup through explicit Windows Credential Vault, macOS Keychain, or Linux Secret Service backends and rejects unsupported/file backends. Its presence does not by itself enroll a device, prove the caller's owner identity, or compose a runnable worker host.

The web launcher currently creates authenticated pairing, encrypted inference storage and the resource-reservation service, but it deliberately does not start an inference worker. `LocalInferenceWorker` still accepts a raw device-token constructor argument, and `InferenceWorkerSupervisor` only runs an already-constructed worker. There is no supported standalone inference-worker command in `main.py` or console entry point in `pyproject.toml`.

A future host composition must authenticate the owner through the trusted host, verify the paired device belongs to that owner and remains active, retrieve its credential through `DeviceCredentialStore`, resolve a strictly configured model-to-provider allowlist, and construct the worker from the same trusted pairing/jobs/reservation services. It must own startup rollback, health/readiness, stop signaling, worker close, and deterministic resource cleanup through an explicit application lifecycle. Do not pass credentials through public API request bodies, command-line arguments, prompts, or logs.

## Limits

This supervisor serializes calls to one worker instance; it is not a fleet-wide admission controller. Process memory quotas, host-wide worker quotas, reservation/job dual-heartbeat integration, and end-to-end launcher lifecycle wiring remain separate production acceptance work.


## Authenticated host composition

`automation/local_inference_host.py` provides the first explicit composition
boundary for a local worker. It accepts a live owner session token, resolves
the principal through `BuiltInAuthService`, checks that the selected device is
actively owned by that principal, reads the bearer token from the native
`DeviceCredentialStore`, and authenticates that token against the pairing
database again before constructing `LocalInferenceWorker`.

The owner ID is derived only from the authenticated session; callers cannot
select an arbitrary owner namespace. The jobs service must reference the exact
same pairing-service instance. A missing/expired session, inactive or
foreign-owned device, missing vault credential, revoked token, or owner/device
mismatch prevents worker construction. The host module starts no threads and
does not start automatically from the web launcher.

This is a composition primitive, not yet a standalone worker command or
managed service. A production host still needs explicit CLI/desktop lifecycle
integration, provider configuration from trusted local settings, health and
readiness reporting, startup rollback, deterministic shutdown, and
reservation-bound admission before queued jobs can be dispatched. The API's
fail-closed admission behavior remains unchanged.
