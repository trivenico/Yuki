# Supervised local inference worker

## Lifecycle

`InferenceWorkerSupervisor` provides an explicit, synchronous service loop around `LocalInferenceWorker.run_once()`. It starts no process, thread, timer, socket, or listener on import or construction. The host must own the supervisor's execution thread/process and provide a stop event.

The loop provides bounded idle polling, capped exponential backoff, a maximum consecutive-error limit, and immediate termination after device authentication failure. Its aggregate counters contain no prompt, provider response, endpoint, or credential data. Exception messages are deliberately excluded from logs because adapter exceptions can carry sensitive values.

A job result with `lease_lost` or `cancelled` is counted as a failed claim outcome; the supervisor never retries that job itself. Retry remains an explicit owner-authorized operation that creates a new job with lineage.

## Composition boundary

The web launcher currently creates authenticated inference storage and the resource-reservation service, but it does not possess a configured local-worker device credential or a trusted model-to-provider allowlist. It therefore must not start this supervisor automatically. A later host composition change must source those values from the authenticated pairing and operator-controlled secret/configuration lifecycle, then own shutdown through the application's resource lifecycle. Do not pass credentials through public API request bodies, command-line arguments, or logs.

## Limits

This supervisor serializes calls to one worker instance; it is not a fleet-wide admission controller. Process memory quotas, host-wide worker quotas, reservation/job dual-heartbeat integration, and end-to-end launcher lifecycle wiring remain separate production acceptance work.
