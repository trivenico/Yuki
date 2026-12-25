# Security-sensitive skill audit failure policy

## Required-audit mode

The guarded skill invocation boundary supports an explicit `require_audit=True` mode. In this mode:

1. Persistent skill review and exact one-shot invocation approval are checked first.
2. The one-shot approval is consumed before the audit start receipt is requested.
3. The audit sink must return the literal boolean `True` for the `execution_started` event. Missing sinks, exceptions, `False`, and non-acknowledging sinks block dispatch before skill code runs.
4. After dispatch, the sink must also acknowledge the terminal `completed`, `skill_failed`, or `execution_failed` event.
5. If the terminal event cannot be persisted after dispatch, Yuki returns `audit_outcome_unknown`. This means the action may have happened; operators must inspect side effects before retrying. It is not safe to automatically retry.

The legacy `yuki.py` skill runtime enables required-audit mode and uses the metadata-only local audit writer, whose success result is explicit. The reusable guarded runtime leaves the policy opt-in so test and embedded callers must choose their durability contract deliberately.

## What the audit contains

The legacy JSON audit writer records only bounded timestamp, action and outcome metadata. It does not store prompts, skill arguments, results or memory content. Its file updates use the shared JSON file lock and atomic replacement helper. A missing file is treated as an empty first-use store; unreadable, malformed, or structurally invalid existing audit data raises a storage error. Writes fail with an explicit negative acknowledgement and preserve the original bytes rather than replacing uncertain audit evidence.

The approval/MCP execution audit is a separate SQLite-backed, append-only hash chain. It hashes owner and pending identifiers at rest and supports chain verification. Do not treat these two stores as interchangeable.

## Remaining persistence work

This policy does not complete issue #339. Cross-process locking and crash recovery for all memory/learning stores, disk-full and permission failure tests, migrations, retention, backup/restore acceptance, and independent review remain required. Autonomous self-upgrade promotion remains disabled until those gates pass.
