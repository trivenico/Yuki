# Durable coding-task execution attempts

Coding-task sandbox execution now requires an explicit caller-supplied execution_key. The key is hashed before persistence and is single-use in the execution evidence database.

## Protocol

1. Validate task state, reviewed patch integrity, exact workspace, argv executable allowlist, and trusted approval adapter.
2. Persist a `reserved` attempt with task ID, patch digest, and command digest before invoking the sandbox runner.
3. Invoke the sandbox with approval bound to the task, patch digest, and exact sandbox request.
4. Persist hash-only output evidence under the reserved attempt ID, then mark the attempt `completed`.
5. If the runner raises, mark the attempt `uncertain`. If evidence persistence fails, leave the reservation in place.

Reusing an execution key is rejected even if the first attempt ended uncertain or evidence persistence failed. Operators must inspect the sandbox/provider outcome and issue a new explicitly authorized execution key only after reconciliation. The system intentionally does not infer that a failed request had no side effects.

## Guarantees and limitations

- The attempt reservation is durable before the external execution boundary.
- Duplicate requests using the same key cannot start a second sandbox execution.
- Raw output and command arguments are not stored in the attempt journal; the existing evidence store retains digests and bounded metadata only.
- This does not provide exactly-once external effects. A different execution key is a new attempt and must receive fresh approval.
- Attempt and evidence databases currently use the existing local SQLite model. Multi-host use requires a shared transactional store and coordination protocol.
- Database backup, retention, and operational reconciliation remain deployment responsibilities.
