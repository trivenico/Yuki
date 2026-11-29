# Native Runner Bootstrap and macOS Profile Fixture Audit

Date: 2026-11-29
Reviewed revision: `1d0940aa634c345e18ca6fb5b4112da15714eae8`
Follow-up test fix: `079c5ac8d6e9200c1716b1718fb5b9f4c8d55aaa`

## Scope

Reviewed the Linux native runner bootstrap path and protocol implementation:

- `evaluation/native_runner_protocol.c/.h`
- `evaluation/linux_runner_transport.c/.h`
- `evaluation/linux_runner_spawn.c/.h`
- `evaluation/linux_runner_helper.c`
- `evaluation/linux_namespace_isolation.py`
- `evaluation/runner_isolation_policy.py`
- protocol and transport regression tests

Also triaged the failing macOS specialist-worker CI job.

## CI failure and correction

The macOS job's specialist-worker tests passed. A subsequent coordinator test failed while creating a maintenance-fence profile. macOS exposes the temporary directory through a symlinked `/var` path; the private-profile validator intentionally uses `O_NOFOLLOW` for each path component and rejected that unresolved alias.

The production validator's no-follow policy was not weakened. The two affected test fixtures now resolve the OS-provided temporary-directory path before creating the private profile. This preserves the security contract while testing the canonical filesystem path.

## Native bootstrap security observations

The reviewed bootstrap implementation has several useful fail-closed controls:

- fixed-size `SOCK_SEQPACKET` protocol frames, version/magic/nonce validation, and explicit state transitions;
- peer credentials checked both with `SO_PEERCRED` and per-message `SCM_CREDENTIALS`;
- unexpected `SCM_RIGHTS` descriptors are closed and rejected;
- ancillary truncation and packet truncation are rejected;
- helper executable is opened without following symlinks, checked as a regular ELF, checked for ownership and write/set-id bits, and checked for file capabilities;
- execution is pinned to the opened executable inode and the spawned process is tracked with pidfd where available;
- abort/reap paths are bounded and retain recovery handles when cleanup cannot be verified.

No exploitable protocol-authentication, descriptor-passing, or process-identity defect was confirmed in this review of the bootstrap path.

## Important implementation boundary

This is not evidence that a complete isolated code-execution runner is already enforced. The helper currently announces bootstrap readiness and accepts abort only; it deliberately rejects later setup/exec phases. The namespace inspection and isolation-policy modules describe validation/read-back contracts and explicitly do not create namespaces, configure cgroups, install seccomp, mount filesystems, drop credentials, or execute workloads.

Production execution must remain disabled until a supervisor applies and independently verifies those controls, binds the verified child to the resource-limited cgroup, and completes the remaining protocol phases. Treating policy fingerprints or namespace snapshots alone as proof of enforcement would be unsafe.

## Validation status

- GitHub CI exposed the macOS temporary-path fixture failure; the test fixture was corrected in commit `079c5ac8d6e9200c1716b1718fb5b9f4c8d55aaa`.
- The native protocol and transport source review above is static inspection; no local native test binary was built or run during this pass.
- The post-fix GitHub checks must complete before the CI correction can be considered green.

## Disposition

- Fixed the macOS test fixture without weakening production path validation.
- No additional native bootstrap code change was justified by the evidence reviewed.
- Keep native workload execution disabled until the isolation enforcement path is implemented and independently tested.
