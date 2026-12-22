# Inference resource-reservation integration contract

Status: design contract for issue #576. This document does not claim that
reservation-aware inference dispatch is implemented or enabled.

## Current mainline boundary

- `InferenceJobService` stores jobs in the paired-device database. That
  database also serializes device authentication and revocation.
- `DeviceResourceReservationService` stores capacity and reservations in a
  separate private SQLite database.
- The local inference worker currently claims jobs using a job lease. It does
  not yet validate a resource reservation before provider execution.
- Job lease expiry marks an uncertain attempt failed. It must never make the
  same attempt automatically claimable again.
- Reservation credentials and job lease credentials are secrets. They must
  not be logged, returned by public job serializers, or included in exception
  messages.

The two SQLite databases do not share an atomic transaction. Any integration
must be an explicit durable saga/outbox with idempotent steps and compensation.

## Required identities and fencing

A reservation binding must include all of:

- owner ID;
- device ID;
- stable job ID (also used as the reservation task identity);
- reservation ID;
- reservation fencing token;
- reservation credential stored only in protected host-side state.

The job claim must independently retain its existing random lease credential.
Both fences are required. A valid job lease cannot substitute for a valid
resource reservation, and a valid reservation cannot substitute for a current
job claim.

Public job representations must omit both credentials. Reservation IDs and
fencing generations may be exposed only where existing authenticated API
contracts require them; never expose the reservation token.

## Lock order and saga boundaries

The established lock order is:

1. acquire the paired-device/jobs database write transaction;
2. authenticate and verify the active paired device in that transaction;
3. while holding that transaction, enter the reservation ledger operation;
4. perform the fenced job transition;
5. commit the reservation ledger operation, then the jobs transaction.

Do not introduce a reverse reservation-ledger -> pairing/jobs lock path.
The reservation service's lock-held fence callback is designed for this
ordering. It must be used only while the caller already holds the paired
device/jobs write lock.

Because the databases commit independently, record durable operation intent
and outcome in the jobs database. Each saga step must be idempotent and
recoverable after a crash. A process restart must reconcile incomplete
operations; it must not infer that a provider call stopped or replay uncertain
inference.

Recommended operation states:

- `reserve_requested`: durable intent exists before creating the external
  reservation;
- `reservation_created`: reservation ID and fencing token are durably bound;
- `job_queued`: job is eligible for a worker only after binding validation;
- `terminal_release_pending`: job is terminal and release must be retried;
- `complete`: all required durable effects are reconciled;
- `compensation_required`: a reservation exists without a usable job, or a
  job cannot retain its reservation.

Persist only the minimum protected reservation credential material needed to
renew/release. Use the existing secret-handling policy; never store plaintext
credentials in job JSON, logs, or public records.

## Execution protocol

1. Scheduler validates recent, non-degraded device presence and a current
   capacity snapshot. It checks model RAM, CPU and GPU requirements.
2. Scheduler creates a stable job identity and durable reserve intent.
3. Scheduler reserves capacity using that identity as the idempotency/task key.
4. Scheduler records reservation ID and fencing token in the durable binding.
   If binding fails, it compensates by releasing the reservation.
5. Worker claim verifies the paired device, current job lease and reservation
   binding before any provider availability check or inference call.
6. Worker renews the job lease and reservation as one coordinated heartbeat
   operation. If either renewal fails, it stops accepting output and cannot
   complete the job.
7. Completion revalidates both fences. A late worker cannot publish a result
   after cancellation, revocation, job-lease expiry or reservation fencing.
8. Cancellation and terminal completion durably record release intent and
   retry release idempotently until reconciled.
9. Startup recovery expires stale reservations and reconciles orphaned
   bindings. It never requeues or replays an interrupted provider call.

## Failure-injection acceptance matrix

The implementation is not complete until tests cover:

- crash after reserve intent, before reservation creation;
- crash after reservation creation, before job binding;
- crash after job binding, before worker claim;
- duplicate reserve/bind/release requests;
- reservation expiry while provider inference is running;
- job lease expiry while reservation remains active;
- late completion after either fence changes;
- cancellation racing completion and renewal;
- device revocation racing claim, renewal, heartbeat and completion;
- two workers racing for the same queued job;
- reservation-ledger lock/busy errors and process restart;
- recovery of every nonterminal saga state without replaying inference;
- credential redaction from logs, exceptions and public serialization.

## Release criteria

Keep distributed reservation-aware dispatch disabled until the above protocol
is implemented in the canonical runtime, all failure-injection tests pass on
the exact `main` commit, and the production release gate has independently
verified security, recovery and supported-platform evidence.

The canonical application entrypoint remains `main.py`. This contract does
not authorize adding a second launcher or bypassing existing API/runtime
composition.
