# Specialist desired-state deployment controller

`AgentDeploymentSupervisor` stores an operator's desired state separately
from catalog approval and activation. It uses generation compare-and-set to
prevent stale operators from overwriting newer intent.

- `active` desired state pins an exact approved manifest version and digest.
  It does not activate that version.
- `stopped` desired state does not deactivate the specialist or stop a process.
- `reconcile` compares desired state with the current activation pin and
  bounded worker heartbeat records. It returns suggested actions and status;
  it never starts, stops, activates, deactivates, or replays work.
- Audit history records the actor, desired-state transition, generation,
  version, digest and timestamp.
- The authenticated API permits readers to inspect state and administrators
  to change desired state. Stale generations return a conflict.

The hosted web launcher composes this controller. It is a declarative control
plane only; worker startup remains an explicit host-bootstrap operation.
There is no implicit process lifecycle side effect in an API request.
