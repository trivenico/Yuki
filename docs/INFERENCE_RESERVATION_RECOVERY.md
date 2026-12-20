# Inference reservation recovery lifecycle

## Purpose

The inference job store and device reservation ledger are separate SQLite authorities. A crash can leave a durable reserve-before-bind intent or a terminal job with a pending reservation-release operation. These records must be reconciled without replaying work or releasing a newer reservation generation.

## Runtime ownership

`InferenceReservationRecoveryScheduler` is explicitly composed by the host and started/stopped by the ASGI lifespan. Import and construction are inert. The local non-strict launcher opts in after composing the shared `InferenceJobService` and `DeviceResourceReservationService` instances.

Each cycle runs off the event loop and processes at most the configured batch from each journal:

1. `reconcile_pending_reservation_intents` recovers a reserve-before-bind operation by owner, device, job, idempotency key and resource vector.
2. `reconcile_pending_reservation_operations` completes exact-generation release intents for terminal jobs.
3. Any unhandled cycle error is reduced to a stable error code; pending durable records remain for a later retry.
4. Shutdown stops scheduling and waits for the finite active cycle.

Startup composition continues to run bounded synchronous reconciliation before exposing worker claim routes. The periodic supervisor provides recovery after later transient failures or interrupted lifecycle operations.

## Safety constraints

- Never infer owner identity from a request body.
- Never release a reservation by task ID alone; preserve owner, device, job, reservation ID and fencing generation checks.
- Never automatically replay an expired inference claim. A provider may have completed the work before lease loss.
- Never enable remote dispatch solely because a reservation exists.
- Keep the scheduler host-owned; no import-time thread, timer, network listener or hidden background task.

## Remaining production gates

This scheduler is a single-process host lifecycle component, not a distributed leader-election mechanism. Before multi-worker or remote execution is enabled, validate cross-process reconciliation ownership, crash injection at every cross-database boundary, expiry and revocation recovery, operator-visible blocked-intent handling, metrics/alerts, and full OS/Python CI. A clean install and production deployment acceptance are still required.
