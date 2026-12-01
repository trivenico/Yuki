# Gate-first Docker resource reconciliation

Gate-first execution stores a SQLite intent journal at
`<private_directory_root>/gate-resource-reconciliation.sqlite3`. The database
is owner-only and is created inside the already validated service-private
resource directory. Each execution commits its generated private-directory
path and generated Docker container name before allocating either resource.
The daemon-assigned full container ID is committed as soon as Docker create
returns it.

The journal is operational recovery metadata only. It does not authorize task
execution, release a gate token, or establish task completion.

## Startup behavior

Gate-first host validation refuses startup while any unresolved journal row
exists. This is intentional: automatic reconciliation during startup could
remove a resource still owned by an older worker process during an overlapping
restart or rolling deployment.

## Operator recovery

1. Stop all Yuki worker processes that use the same private resource root.
2. Confirm no old worker process is still executing gate-first tasks.
3. Construct the normal operator-owned gate-first executor with the same
   Docker endpoint and private resource root.
4. Invoke `executor.reconcile_pending_resources(limit=1000)`.
5. Check `executor.resource_journal.pending()`. Any remaining row means
   Docker absence or private-directory cleanup could not be verified. Do not
   start workers; investigate the daemon and host filesystem.
6. Run the normal deployment host validation and only then start workers.

The journal records the owning worker PID and Linux process start time. The reconciler refuses to touch any intent whose exact owner process is still alive, preventing PID reuse from being mistaken for the original worker. The operator stop-service procedure remains mandatory as an additional deployment-level fence.

The reconciler removes a container only by its persisted full daemon
ID. A generated Docker name is not proof of ownership: after a create timeout,
lost response, or malformed create response, the daemon may have created the
container, or the name may belong to a pre-existing container after a collision.
For that reason the reconciler deliberately refuses name-only removal and
leaves the intent and private directory pending for operator investigation.
It never performs broad label-based or name-prefix deletion.

For an intent with no persisted daemon ID, the operator must inspect the exact
generated name on the configured Docker daemon, verify the complete Yuki
ownership labels (managed-by, task ID, worker ID, owner hash, profile ID, and
image digest), immutable image and gate configuration, and creation timing
against the journal before taking action. If ownership cannot be established
unambiguously, do not remove the container; escalate for manual investigation.
If the exact container is verified as belonging to the intent, remove it by
its full daemon ID and verify absence. If inspection confirms that no container
belonging to this intent exists, the operator may mark the journal's container
resource absent using the recorded execution ID, then rerun normal
reconciliation. Never infer ownership from the generated name alone.

The reconciler removes a private directory only when its recorded path is a
direct child of the configured private root, has the generated Yuki
directory-name shape, is not a symlink, and is still service-owned and
private.

A failed or ambiguous operation leaves its journal row pending. Rows are
deleted only after Docker confirms container absence and the recorded private
directory is absent. Reconciliation is deliberately explicit and must not be
run concurrently with workers sharing the same private resource root. A
service-private lock file and nonblocking OS file lock serialize independent
operator processes. A second operator receives a fail-closed error rather than
racing Docker removal or directory deletion. The lock is opened without
following symlinks and its descriptor ownership, link count, type, and mode
are checked before use.

## Verification boundary

Unit tests cover journal persistence across instances, ordered state
transitions, identity replacement rejection, exact-ID-only recovery,
unverified cleanup retention, startup fencing, ambiguous intent preservation without name-based deletion,
process-identity fail-closed behavior, and concurrent-operator exclusion. These tests have not been
executed in the current engineering environment. Real Docker daemon recovery,
crash injection, and rootless/user-namespace integration remain required.
