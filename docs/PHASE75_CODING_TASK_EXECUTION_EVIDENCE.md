# Phase 75 — Approved coding-task execution and evidence

This phase records isolated checks associated with an approved coding task. It does not apply the reviewed patch, and its execution evidence must not be interpreted as proof that the patch passed tests.

- Task state must be approved, with an intact reviewed patch.
- Execution is bound to the exact workspace stored for the task.
- Executables are allowlisted; defaults are Python, pytest, Ruff, and mypy.
- The trusted approval adapter receives task ID, patch digest, and exact execution request, enabling actor/session, freshness, single-use, and operation-binding checks.
- Evidence persists task and patch identifiers as correlation metadata, command/output digests, byte count, exit code, timeout/truncation flags, duration, and timestamp. Raw output and command arguments are not persisted.
- The runner executes against the existing workspace; it does not stage or apply the stored patch. Therefore a successful run is not proof of the reviewed patch's behavior.
- Coding-task completion remains fail-closed until an isolated patch-staging/application workflow verifies the exact resulting workspace and binds that workspace digest to the execution evidence.
- No patch application, git writes, remote PR creation, or task completion occurs here.

Production follow-ups: wire the adapter to the authenticated approval coordinator; configure digest-pinned images and Docker permissions; add isolated real-Docker CI, cleanup monitoring, evidence backup/retention, and end-to-end approval tests.
