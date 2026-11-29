# Runner Isolation Enforcement and Wake-Word Test Race Audit

Date: 2026-11-29
Reviewed revision: `48b033be0a53216c4e3604a3ae4b02a7a8165605`
Wake-word test corrections: `52965af5a15bed53e9ab03db7cf3a0e76a6247b0`, `b1c060088998899d6b9f9e3f4015bedc5d9a68c2`, `ce119590837cb308d8999e208b02f0705db872f6`

## CI regression fixed

The `Desktop wake-word integration` GitHub job failed in `tests/test_wakeword_session.py::WakeWordSessionTests::test_odd_byte_pcm_frames_are_rejected`.

The test started a worker with an immediately available invalid frame, then read the private `session._thread` field and unconditionally called `join()`. The worker can validly process the frame, report the error, finish its callbacks, and clear `_thread` before the caller reads it. This is a test synchronization race, not evidence of a production session lifecycle defect.

The test now waits on a `threading.Event` set by the error callback, then asserts the failed state and resource cleanup. It no longer relies on a transient private thread reference.

## Follow-up CI timing race

The later CI run on revision `0a562c5d0c0f086b1af3a71043eb0fca5f8be4ce` exposed the same test pattern in three more cases: invalid-frame, invalid-detector-result, and oversized-frame handling. The worker may finish and clear `session._thread` before the test reads it. These assertions now wait on a `threading.Event` set by the error callback instead of joining a transient private thread reference. This is test synchronization only; no production wake-word behavior was changed.

## Isolation enforcement review

Reviewed:

- `evaluation/runner_supervisor.py`
- `evaluation/runner_isolation_policy.py`
- `core/gate_first_sandbox_executor.py`
- `core/sandbox_runtime.py`
- `core/linux_sandbox_evidence.py`
- `core/cgroup_evidence.py`
- runner supervisor and gate-first executor tests
- the specialist-worker and coding-task runner integration modules

### Confirmed architecture boundary

The runner supervisor is an ordering contract over an injected `RunnerSupervisorAdapter`; there is no production OS adapter implementation in the reviewed tree. The protocol requires cgroup creation and verification, a blocked child, pidfd-bound identity, descriptor allowlist verification, an execution barrier, membership verification, immutable artifact binding, and verified cleanup. The tests use a fake adapter and establish ordering/fail-closed behavior only. They do not demonstrate kernel enforcement.

The policy module creates and fingerprints requested settings. Its own documentation explicitly states it does not enforce namespaces, cgroups, seccomp, mounts, or credentials. Cgroup read-back checks compare values but do not prove controller activation, process membership, hierarchy inheritance, or continued enforcement.

The Linux process/cgroup evidence collectors explicitly return diagnostic-only, non-attested observations and list their race and trust limitations. Docker info parsing likewise treats daemon claims as diagnostics, not proof.

The gate-first Docker executor has an operator-provided host-preflight hook, but that hook is optional at construction and exposed as a separate `validate_deployment_host()` call. The inspected coding-task runner and specialist-worker modules do not directly reference the gate-first executor or runner supervisor. Do not treat the existence of these contracts or tests as proof that a production sandbox execution path is wired and enforced.

### Security disposition

No new kernel-isolation bypass was confirmed from the reviewed code because the native runner adapter and end-to-end production execution wiring are absent. The important risk is deployment/feature-state confusion: policy fingerprints, fake-adapter tests, Docker daemon diagnostics, or sequential procfs/cgroup observations must not be presented as a completed sandbox attestation.

Keep untrusted workload execution disabled unless a production adapter is implemented, deployment startup fails closed without a trusted host preflight, and integration tests exercise the real kernel boundary (including cgroup controller activation, child membership before exec, namespace and mount isolation, seccomp, no-new-privileges/capability drop, descriptor allowlist, network isolation, bounded termination, and independently verified cleanup).

## Validation status

- The failing GitHub job log showed 36 tests passed and one test failed before the test-only synchronization correction.
- The correction is pushed in `52965af5a15bed53e9ab03db7cf3a0e76a6247b0`.
- The follow-up corrections use callback events for all three affected worker-failure assertions.
- No local test execution was performed during this pass.
- GitHub CI on the updated head is required to validate the correction.
