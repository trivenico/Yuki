# Canonical mission aggregate

The mission aggregate is stored in the same SQLite database file owned by
`WorkflowRunStore`. It is not a second task journal and does not create a
parallel database. The aggregate persists mission identity, owner, canonical
plan ID and DAG, subtask state, task links, monotonic mission version, active
decision digest, and reconciliation idempotency records.

## Current contract

- `MissionStore` is constructed from an existing `WorkflowRunStore`.
- Mission creation is owner- and plan-bound and validates a bounded acyclic DAG.
- A subtask can be linked only to an owner-matched workflow task; dependencies
  must already be marked succeeded.
- Linking a task increments the mission version.
- Successor reconciliation runs in one `BEGIN IMMEDIATE` transaction. It
  checks owner, mission and plan identity, expected version, predecessor active
  decision digest, and succeeded source task before updating the active decision,
  subtask state, mission version, and idempotency ledger.
- Exact retries return the original receipt without applying another version
  increment. Reusing the key with a different payload conflicts.

## Important integration boundary

This store is a persistence primitive, not a complete production mission
service. The application must still supply authenticated owner authorization,
create/link missions from its trusted planner and task-enqueue flow, update
subtask lifecycle from authoritative task events, and wire successor proposals
and immutable decisions to this store. In particular, the existing successor
proposal schema still does not persist a stable `mission_id`; therefore the
current pipeline must not yet call this store as though its proposal data were
fully bound to a mission. That binding and end-to-end composition are required
before claiming production-ready successor reconciliation.

Do not expose `MissionStore` directly to model-generated arguments. Route
operations through authenticated application services and trusted adapters.


## Successor review mission identity binding

Successor proposals and immutable reviewer decisions now persist `mission_id`; the canonical evidence-manifest digest includes it, and the lifecycle pipeline compares proposal and decision mission IDs before evidence verification or reconciliation. Existing proposal/decision schemas receive additive nullable-column migrations. Legacy rows without a mission ID fail closed on read rather than being assigned a guessed mission. Trusted predecessor/reviewer scope resolvers must supply the authoritative mission ID. The production composition now constructs MissionStore over the existing WorkflowRunStore database and routes verified decisions directly through its transactional reconciliation CAS. The mission authorization adapter is mandatory; live predecessor, reviewer, and evidence scope adapters must supply the same authoritative mission ID. The pipeline does not accept an arbitrary reconciliation callback from the application composition.
