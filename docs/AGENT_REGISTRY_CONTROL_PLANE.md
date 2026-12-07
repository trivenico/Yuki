# Specialist agent registry control plane

Yuki has one persistent specialist registry: the `specialist_agents` table
owned by `SpecialistAgentCoordinator`. The authenticated API is an adapter
over that registry and does not maintain a second catalog.

## Routes

- `GET /v1/agents` — list sanitized agent IDs, names, actions, capabilities,
  and enabled state.
- `POST /v1/agents` — register an agent. Requires
  `agent_id`, `name`, `capabilities`, `action`, and `enabled`.
- `PATCH /v1/agents/{agent_id}/enabled` — enable or disable a registration.

Only the `admin` role receives `agents:manage`. Both `admin` and
`operator` receive `agents:read`; ordinary users receive neither. The API
checks both the authenticated permission set and the coordinator's trusted
authorization callback. Either layer can deny an operation.

The API accepts only `emit` actions, bounded identifiers, at most 32
capabilities, and bounded JSON bodies. It never accepts executable code,
arbitrary handler references, Python module names, or permission grants from
the client. Agent permissions are deliberately not returned in list responses.
New registrations begin with an empty permission set and therefore cannot
satisfy specialist tasks that require elevated permissions.

## Runtime wiring

Pass the configured `SpecialistAgentCoordinator` as
`agent_coordinator` to `build_conversation_runtime`. The registry API is
mounted only when this trusted dependency is supplied.

The coordinator remains responsible for deterministic capability routing,
plan persistence, dispatch authorization, and task creation. The worker
factory continues to validate enabled registry entries before building
handlers.

## Health and operational status

This registry API reports configuration state, not process liveness. An enabled
agent is not necessarily backed by a running worker or available model provider.
Worker health remains owned by `WorkerSupervisor` snapshots and deployment
monitoring. A later health endpoint must aggregate explicitly injected worker
health snapshots rather than infer health from the enabled flag.

The registry currently uses SQLite and is suitable for one host with a local
filesystem. Multi-host control planes need shared transactional storage and
coordinated deployment/worker lifecycle management.
