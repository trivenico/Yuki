# Paired-device task handler registry

**Status:** registry foundation implemented; no production device handlers are enabled.

## Contract

`DeviceTaskHandlerRegistry` is an in-process, code-defined allowlist. It starts
empty. A task can resolve only when both its exact `task_kind` and exact
`required_capability` match one registered manifest. Unknown task kinds,
capability mismatches, duplicate registrations and registry overflow fail
closed.

Each immutable manifest pins:
- exact task kind and capability;
- an explicit positive integer handler version;
- maximum serialized UTF-8 payload and result sizes;
- a trusted application-code payload validator;
- a trusted application-code handler callable.

Before invoking the handler, the registry requires a JSON object, rejects
non-finite numbers and non-serializable values, enforces the byte limit, and
runs the manifest validator. Results must be JSON objects and pass equivalent
finite-value, serialization and byte-size checks. The registry returns the
handler version with the bounded result for audit correlation.

## Security boundary

This registry is **not** an operating-system sandbox. A registered Python
callable runs with the process privileges of the device agent. Registration
must therefore be limited to reviewed application code, never task-provided
module names, downloaded skill code or dynamically imported plugins.

Do not register handlers that provide generic shell execution, arbitrary
filesystem access, credential extraction, privilege escalation, unrestricted
network access, or silent file transfer. A future Windows executor must
independently enforce user-selected workspace roots, path canonicalization,
reparse-point/symlink defenses, ACLs, resource/time limits, network policy,
approval requirements and revocation checks at execution time.

The executor must claim only a task with a valid server lease, verify the exact
manifest/capability binding, check current device and owner authorization,
and complete with the original lease token. It must never automatically replay
a task with an unknown side-effect outcome. Task payloads must not contain
`local_only` content or paths that are sent to cloud storage.

## Selected workspace path preflight

`core/device_workspace_policy.py` adds a conservative preflight helper for
existing paths inside an explicitly selected and approved workspace root. It
rejects absolute paths, traversal segments, Windows drive/alternate-stream
syntax, missing targets, unapproved roots, and existing symlink/reparse-point
components, including symlinked ancestors of both the selected root and the
approved-root entry. Focused tests cover POSIX and Windows-style traversal
strings and symlink cases where the runner permits symlink creation.

This helper is **not sufficient to authorize production file operations**.
A path can be replaced between validation and use (TOCTOU), and checking a
resolved pathname does not provide handle-relative containment or enforce
Windows ACLs. Do not use it as the sole protection for reading/writing user
files. A production Windows executor still needs handle-based traversal,
reparse-point defenses at each open, explicit ACL checks, a user-selected
workspace grant, bounded read-only operations first, and tests against races.

## Current integration status

- Registry module: `core/device_task_handlers.py`.
- Focused tests: `tests/test_device_task_handlers.py`.
- The host-worker workflow runs these tests on Ubuntu and Windows, Python 3.11
  and 3.12.
- No handler is registered by default; `task_kinds == ()` on a new registry.
- The launcher capability allowlist remains empty. The registry does not
  activate capabilities, pair devices, claim tasks, or run a background worker.
- Do not enable a capability or mark device task execution production-ready
  until a restricted Windows executor, OS-level isolation, handler review,
  end-to-end lease/revocation tests and cross-platform CI are complete.
