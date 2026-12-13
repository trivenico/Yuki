# Yuki isolated execution threat model

**Status:** design baseline; implementation and independent security validation are outstanding.  
**Scope:** generated code, repository tests, build steps, and other untrusted developer workloads.

## 1. Security objectives

Yuki must be able to prepare, inspect, and—only after explicit authorization—execute bounded developer workloads without granting those workloads the permissions of the Yuki process or the owner account.

The execution boundary must provide:

- Isolation from the host OS, owner files, credentials, and unrelated processes.
- No network access by default, including metadata-service and loopback access outside the sandbox.
- Read-only source inputs and a separate bounded writable scratch/output area.
- Enforced CPU, memory, process-count, file-size, disk, and wall-clock limits.
- A pinned, reviewed runtime image and deterministic invocation contract.
- Explicit approval bound to the exact workload, source digest, image digest, policy, and target.
- Bounded output, structured audit events, cancellation, cleanup, and reproducible result metadata.
- No fallback to host execution if the isolation backend is missing, misconfigured, or unhealthy.

## 2. Assets and trust boundaries

### Assets to protect

1. Owner credentials, API tokens, SSH keys, browser profiles, and OS credential stores.
2. Personal files, project files outside the selected workspace, and private application data.
3. Host integrity, availability, network identity, and other running processes.
4. Yuki's approval state, task queue, audit ledger, and trusted configuration.
5. Repository integrity, release artifacts, signing keys, and deployment credentials.
6. Confidential source code and generated outputs.

### Trust zones

| Zone | Trust level | Rule |
|---|---|---|
| Owner approval interface | Trusted only after authenticated confirmation | Approval is explicit, scoped, and digest-bound |
| Yuki control plane | Trusted computing base | Owns policy, identity, approvals, dispatch, and audit |
| Source snapshot / proposed patch | Untrusted input | Validate and mount read-only |
| Sandbox workload | Untrusted | Assume arbitrary code execution and compromise |
| Sandbox output | Untrusted | Treat as data; validate before import |
| Host OS and runtime | Trusted computing base | Harden, patch, minimize, and monitor |
| External network / registries | Untrusted | Pin artifacts and verify provenance |

A container is not automatically a sufficient security boundary. The selected runtime, kernel, configuration, host privileges, and mount topology all affect the actual isolation guarantee.

## 3. Threat actors and abuse cases

- **Malicious or compromised dependency:** executes install hooks, test discovery hooks, or import-time code to read secrets or persist on the host.
- **Prompt-injected repository content:** attempts to convince an agent to expose credentials, expand mounts, enable networking, or bypass approvals.
- **Compromised model/provider output:** emits hostile code, paths, commands, or output designed to exploit a runner.
- **Malicious test workload:** reads host files, probes metadata endpoints, forks processes, consumes resources, tampers with neighboring tasks, or exfiltrates data.
- **Compromised sandbox image or registry artifact:** introduces a backdoor into every execution.
- **Confused-deputy or approval replay:** reuses an approval for different code, target, image, policy, or workspace state.
- **Runtime failure / cleanup race:** leaves a workload running after cancellation, or returns output from a stale execution.
- **Output parser attack:** uses huge, malformed, binary, or terminal-control output to corrupt logs or downstream consumers.

## 4. Required controls

### Control plane and authorization

- Authenticate the owner through the configured trusted-principal mechanism; an actor ID string alone is not authentication.
- Bind approval to a canonical execution manifest containing source snapshot digest, selected test target, runtime image digest, policy version, resource limits, and output policy.
- Re-authorize immediately before dispatch; reject expired, replayed, or mismatched approvals.
- Keep agent planning and sandbox execution separate. A specialist cannot grant itself permissions or approve its own workload.
- Do not pass secrets into the workload environment, filesystem, mounts, command arguments, or logs.
- Do not expose the container runtime socket, host PID namespace, host network namespace, or privileged mode.

### Runtime isolation

- Prefer a rootless OCI runtime with user namespaces and enforced seccomp plus AppArmor/SELinux where supported; consider a microVM boundary for higher-risk workloads.
- Never run as host root. Drop all Linux capabilities; use no-new-privileges.
- Use a private PID, mount, IPC, and network namespace. Network must be disabled by default and enforced outside the workload, not merely by convention.
- Do not mount the host home directory, host procfs, writable sysfs, devices, Docker/Podman sockets, credential stores, or arbitrary host paths.
- Mount the selected source snapshot read-only. Provide a separate size-limited scratch/output mount.
- Use an immutable image referenced by digest, not a mutable tag. Verify image provenance and maintain an allow-list.
- Use cgroups v2 or equivalent hard limits for memory, CPU, PIDs, and I/O; enforce wall-clock timeout and bounded output/disk quotas.
- Use ephemeral instances and destroy them after completion, timeout, cancellation, or error.
- If a required control is unavailable, reject execution. Never silently weaken the policy.

### Input, output, and lifecycle

- Resolve and validate paths before constructing the execution manifest; reject traversal, symlinks, special files, and paths outside the selected snapshot.
- Do not accept arbitrary shell strings from model output. Use a fixed entrypoint and structured arguments.
- Cap stdout, stderr, artifacts, file count, and total output size. Record truncation explicitly.
- Treat all artifacts and logs as untrusted. Scan/validate before they enter the main workspace or trigger another tool.
- Cancellation must terminate the complete sandbox process tree and verify teardown.
- Record execution ID, actor, approval ID, manifest digest, source/image/policy digests, timestamps, exit status, timeout/cancellation state, resource usage, and output digests. Never log secret values.
- Importing artifacts into the main workspace is a separate operation requiring a diff review and fresh digest-bound approval.

## 5. Existing Yuki behavior and known gaps

- ApprovedTestRunner is a host subprocess runner. It uses a fixed Python module invocation, allow-list, approval callback, timeout, and audit callback, but its child process still executes with the host user's permissions. It is suitable only for trusted code and is not a sandbox.
- run_approved_regression_candidate rejects this host runner. It must remain fail-closed until a separately implemented and validated sandbox backend exists.
- The existing workspace proposal, diff, impact, and regression planning layers are preparation/review components; they do not provide isolation.
- `core/sandbox_policy.py` defines restrictive policy values. `core/sandbox_runtime.py` builds Docker argv and validates a capability declaration, but the argv builder does not launch Docker or probe the daemon. The capability record is metadata and is not proof of enforcement.
- The Docker argv builder now requires a sha256-pinned image, disables pulling at run time, bounds arguments, rejects symlink/root/comma-containing workspace paths, disables networking, drops capabilities, sets no-new-privileges, and constrains memory, swap, CPU, and PIDs. It still does not prove the daemon is rootless or that host-side controls are active.
- `hackback/sandbox.py` is a separate opt-in Docker runner and is not integrated with the regression-plan adapter. Its writable workspace mount and daemon trust assumptions require additional review; use only on a disposable host with a dedicated workspace containing no secrets.
- A container image alone, a subprocess timeout, a cleared environment, or a path allow-list does not prove sandbox isolation.
- No production sandbox backend is claimed by this document.

## 6. Sandbox backend acceptance gates

A backend is not eligible for regression workflow integration until all gates pass:

1. **Capability attestation:** reports runtime type/version, rootless status, namespaces, seccomp, mandatory access control, cgroup limits, network policy, and mount policy. Missing required capabilities fail closed.
2. **Manifest integrity:** approval binds the canonical manifest and all relevant digests; any mutation invalidates approval.
3. **Filesystem tests:** workload cannot read sentinel files outside the snapshot, follow symlinks into host paths, write source mounts, or access host sockets/devices.
4. **Network tests:** outbound, DNS, loopback-to-host, link-local, and cloud metadata access are blocked by default.
5. **Privilege tests:** workload cannot gain host root, capabilities, host namespaces, or access runtime control sockets.
6. **Resource tests:** CPU, memory, process, disk, output, and timeout limits are enforced under adversarial workloads.
7. **Lifecycle tests:** cancellation, timeout, crash, and daemon restart leave no running workload or writable mount behind.
8. **Output tests:** malformed, oversized, binary, and terminal-control output is safely bounded and represented.
9. **Audit tests:** denied, started, completed, failed, timed-out, cancelled, and cleanup-failure outcomes are attributable and tamper-evident within the supported audit model.
10. **Integration tests:** regression execution accepts only the concrete sandbox backend; host runner and backend spoofing remain rejected.
11. **Operational review:** supported OS/runtime matrix, patch cadence, image update process, incident response, and rollback are documented.
12. **Independent review:** security review of runtime configuration and adversarial tests is completed before production enablement.

## 7. Docker diagnostics probe: evidence limits and host-verification design

The bounded `core.docker_probe` command is an operator diagnostic, not an attestation mechanism.

### What the probe establishes

- A fixed Docker CLI argument vector was launched from an explicitly supplied executable path.
- The executable and its path components passed the current ownership, mode, symlink, and canonical-path checks immediately before process creation.
- The selected endpoint was a non-symlink Unix socket and was not world-writable at the time it was inspected.
- The CLI returned bounded UTF-8 JSON within the configured deadline and exit-status requirements.
- Parsed Docker daemon fields are **daemon-reported claims** only.

These observations do not establish that the executable remained unchanged between validation and execution, that the socket endpoint remained unchanged, that the daemon is uncompromised, or that any isolation control is active. The endpoint can be replaced after inspection; the executable path can also be subject to filesystem races. The current probe does not pin an executable file descriptor or verify a signed binary identity. Do not use this diagnostic as an authorization input.

### Evidence classes

A future verifier must keep three classes separate:

1. **Self-reported metadata:** Docker CLI/daemon output, runtime configuration, version strings, and declared capabilities. Useful for diagnostics; never sufficient for trust.
2. **Host-observed state:** observations collected by a narrowly privileged host verifier independent of the daemon response, bound to the exact runtime/container process identity and lifecycle. Examples include kernel namespace identities, cgroup membership and limits, mount-table state, active LSM profile/enforcement state, and process credentials.
3. **Behavioral acceptance tests:** controlled canary workloads that attempt prohibited reads/writes, namespace access, network egress, privilege changes, resource exhaustion, and persistence. Results must be tied to the exact image digest, policy digest, runtime instance, and test suite revision.

No single class is sufficient. Host-observed state can be incomplete or misinterpreted; behavioral tests sample behavior and cannot prove absence of every escape; self-reported metadata remains untrusted.

### Required host-verifier protocol

Before implementation can authorize execution, define a separate host-side verifier with these properties:

- It runs outside the workload and outside the model/provider process, under a dedicated least-privilege service identity.
- It accepts a one-time unpredictable nonce and a canonical execution manifest digest; it does not accept free-form claims from a specialist or container.
- It obtains the exact container/runtime ID from the trusted launch supervisor, then independently resolves the host PID and verifies process start time to prevent PID-reuse confusion.
- It collects kernel-backed namespace, UID/GID mapping, cgroup v2, mount, network, seccomp, LSM, capability, and runtime-socket exposure evidence from host interfaces. Unsupported or inaccessible observations are reported as unknown, never inferred as safe.
- It verifies the actual cgroup controls and effective mount/network policy, not merely requested CLI flags or daemon configuration.
- It binds every observation to nonce, manifest digest, runtime/container ID, process start identity, verifier version, host boot identity, and observation time.
- It emits a bounded, versioned evidence envelope with explicit source, collection method, observed value, limitations, and failure status. No caller-provided boolean may set `verified`, `attested`, or equivalent trust state.
- It fails closed on stale, partial, contradictory, replayed, or unverifiable evidence. Evidence expires when the container identity, policy, manifest, host boot, or relevant runtime state changes.
- It does not itself launch workloads, approve plans, grant permissions, or import artifacts. Those remain separate authorization and lifecycle responsibilities.

### Initial Linux process-observation implementation

`core/linux_host_evidence.py` now provides a bounded, read-only procfs snapshot parser for a supplied PID. It records the process start-time token twice to detect PID changes during collection, reads namespace-link identities, selected UID/GID and privilege fields, and cgroup-v2 membership. It rejects malformed or duplicate security fields, missing namespace links, unsafe cgroup paths, non-ASCII or oversized procfs files, and a symlink/non-directory procfs root.

This is a diagnostic parser, not a trusted verifier. The procfs root is injectable for deterministic tests and is not independently proven to be the host's real procfs mount. Namespace inode values are not compared with a trusted baseline; cgroup membership is not checked against controller files or effective limits; the collector does not inspect mounts, network policy, LSM state, seccomp filter contents, devices, sockets, or cleanup. Its output always has `attested=False` and enumerates controls that remain unknown. Do not use this snapshot to authorize execution.

### Initial cgroup-v2 limit observer

`core/cgroup_evidence.py` adds a separate read-only inspector for the cgroup-v2 membership reported by the process snapshot. It validates a canonical absolute membership path, rejects symlinked cgroup directories and control files, bounds control-file reads, validates controller names and parses the leaf values of `cpu.max`, `memory.max`, `memory.swap.max`, and `pids.max`. The result preserves unlimited values as `None`, includes the controller list, enumerates controls that remain unknown, and always sets `attested=False`.

The inspector does not establish that the process is actually attached to the inspected cgroup, that controllers are enabled for the subtree, that child processes cannot migrate, or that the kernel enforces the requested resource limits. It does not inspect I/O limits, pressure, delegation, or writable control-file exposure. Missing or inaccessible required controls cause collection to fail rather than being treated as safe. The caller must bind the membership to an independently verified host process identity before any future verifier can use these observations.

### Acceptance test protocol

The canary suite must run only on a dedicated disposable test host with no owner secrets and no production credentials. Each test records its exact policy/image/runtime digests and expected denial. At minimum, test host sentinel access, source write attempts, symlink traversal, host socket/device access, host/loopback/link-local/metadata egress, namespace entry, capability escalation, seccomp-denied syscalls, LSM denials, cgroup CPU/memory/PID limits, disk/output quotas, cancellation, daemon restart, and complete cleanup. A test that cannot run is inconclusive, not a pass.

The verifier implementation and canary suite require independent security review. Until then, all capability declarations remain untrusted and `validate_runtime_capabilities` must continue rejecting execution.

## 8. Residual risks and release decision


Containers share a host kernel; kernel vulnerabilities and runtime escapes remain possible. Rootless operation and defense-in-depth reduce risk but do not eliminate it. A microVM may provide a stronger boundary at additional operational cost, but it too requires hardening and validation.

Until the acceptance gates are met, Yuki must not execute untrusted generated code on the host. The developer workflow may continue to analyze source, prepare diffs, recommend tests, and request review, but execution remains unavailable for untrusted workloads.

**Release decision:** sandboxed developer execution is blocked. Do not mark this capability complete based only on an adapter, a policy object, or a container launch succeeding.

### Combined Linux diagnostic evidence envelope

`core/linux_sandbox_evidence.py` combines the existing process snapshot and cgroup-v2 leaf observations into a frozen schema-version-1 report. It binds the observations to the same reported cgroup membership, records wall-clock start/end and monotonic collection duration, rejects missing or ambiguous membership and unexpected attestation flags, and deduplicates explicit unknown controls.

This is a sequential diagnostic envelope, not an atomic snapshot or trusted host attestation. Both roots are caller-supplied paths; the process may exit, be reused, or migrate cgroups between reads; controller enablement and effective enforcement remain unverified. The report always has `evidence_class="diagnostic_only"`, `attested=False`, and `verified=False`. It must never authorize execution.

### Linux mountinfo diagnostic observer

`core/linux_mount_evidence.py` parses bounded `/proc/<pid>/mountinfo` records and exposes mount IDs, parent IDs, device identifiers, decoded root/mount paths, per-mount options, optional propagation fields, filesystem/source metadata, and the read-only flags reported in mount and superblock options. It rejects malformed field counts, duplicate mount IDs/options, invalid device identifiers, malformed octal escapes, oversized tables, symlinked procfs entries, and non-regular mountinfo files.

These are procfs-reported observations only. A reported `ro` flag does not prove effective write denial; the procfs root is caller-selected, namespace identity is not baseline-compared, and mounts can change after collection. The observer does not authorize execution and always returns `attested=False`.

### Linux namespace identity comparison

`core/linux_namespace_comparison.py` compares the observed user, PID, mount, IPC, and network namespace identities from two process snapshots. It explicitly classifies equal identities as shared namespaces and differing identities as distinct namespace identifiers. It rejects incomplete or duplicate namespace records and identical process identities.

The supplied baseline is not inherently trusted: a caller-selected PID and procfs root do not prove that the baseline is the host. Distinct inode labels do not prove effective isolation, correct UID/GID mappings, or resistance to namespace entry. The comparison is diagnostic only and always reports `attested=False` and `verified=False`; it cannot authorize execution.

### Linux user-namespace ID-map observer

`core/linux_userns_evidence.py` records bounded UID/GID mapping ranges and the optional `setgroups` policy from a process procfs entry. It validates numeric bounds, nonzero lengths, inside/outside overlap, map line counts, process start-time stability, and rejects symlinked mapping files. This provides useful diagnostics about identity translation.

The collector remains diagnostic only: its procfs root and process identity are caller supplied, mappings do not establish the host-side authority or effective privilege boundary, and observations are not atomic with other collectors. It always reports `attested=False` and `verified=False`; it must not be used to authorize execution.

### Linux LSM diagnostic observer

`core/linux_lsm_evidence.py` records the kernel's reported active LSM names, a process's current security context, the AppArmor profile/mode when identifiable, and SELinux's global enforcing flag when available. Inputs are bounded, ASCII-validated, and opened without following a final-component symlink. PID start time is checked before and after collection.

These observations do not prove that the reported policy is complete, loaded correctly, or denies a malicious workload. SELinux's enforcing flag is global; an AppArmor label is not a behavioral policy test. Caller-selected procfs/sysfs roots and non-atomic observations remain untrusted. Missing kernel files are recorded as unavailable, not treated as evidence of safety. The report is diagnostic-only and always has `attested=False` and `verified=False`.

### Linux network-namespace diagnostic observer

`core/linux_network_evidence.py` reads bounded `/proc/<pid>/net` interface counters, IPv4 routes, and IPv4 TCP listener tables. It validates interface names and counters, route masks/metrics, socket endpoints and table shape, enforces count/size limits, rejects symlinked records, and checks process start time before and after collection.

This is a snapshot of kernel-reported tables, not a connectivity test or egress policy verifier. It does not inspect IPv6 routes/listeners, UDP, Unix sockets, raw sockets, firewall rules, DNS/proxy behavior, loopback reachability, or host-service access. An absent IPv4 default route does not prove network isolation. Caller-selected procfs roots and non-atomic observations remain untrusted; the result is always diagnostic-only with `attested=False` and `verified=False`.

### IPv6 route-table diagnostics

The Linux network observer now reads `/proc/<pid>/net/ipv6_route` when available. It validates the fixed-width hexadecimal destination/source/next-hop fields, prefix lengths (0–128), metrics, flags, interface names, and route count. It records raw kernel hexadecimal addresses rather than guessing their byte-order presentation. The snapshot exposes IPv6 routes and whether an UP-flagged default route is reported.

A missing IPv6 route file is recorded as unavailable; it is not interpreted as proof IPv6 is disabled. An IPv6 default route is not proof of reachability, and absence of one is not proof of isolation. IPv6 listeners, neighbor discovery, firewall rules, policy routing, sockets, and actual egress behavior remain separate checks. The collector remains diagnostic-only, never attested or verified.

### Expanded Linux socket-table diagnostics

The Linux network observer additionally reads available `tcp6`, `udp`, `udp6`, and `unix` procfs tables. It reports TCP6 listeners, UDP local endpoints, and Unix socket type/state/inode/path metadata with bounded parsing. IPv6 addresses remain in raw kernel hexadecimal form; normalization is deferred until byte-order handling is validated against supported Linux architectures. Missing optional tables are not interpreted as proof that a protocol is disabled. Socket metadata is diagnostic only and does not prove cross-namespace reachability or isolation.


# Yuki isolated execution threat model

**Status:** design baseline; implementation and independent security validation are outstanding.  
**Scope:** generated code, repository tests, build steps, and other untrusted developer workloads.

## 1. Security objectives

Yuki must be able to prepare, inspect, and—only after explicit authorization—execute bounded developer workloads without granting those workloads the permissions of the Yuki process or the owner account.

The execution boundary must provide:

- Isolation from the host OS, owner files, credentials, and unrelated processes.
- No network access by default, including metadata-service and loopback access outside the sandbox.
- Read-only source inputs and a separate bounded writable scratch/output area.
- Enforced CPU, memory, process-count, file-size, disk, and wall-clock limits.
- A pinned, reviewed runtime image and deterministic invocation contract.
- Explicit approval bound to the exact workload, source digest, image digest, policy, and target.
- Bounded output, structured audit events, cancellation, cleanup, and reproducible result metadata.
- No fallback to host execution if the isolation backend is missing, misconfigured, or unhealthy.

## 2. Assets and trust boundaries

### Assets to protect

1. Owner credentials, API tokens, SSH keys, browser profiles, and OS credential stores.
2. Personal files, project files outside the selected workspace, and private application data.
3. Host integrity, availability, network identity, and other running processes.
4. Yuki's approval state, task queue, audit ledger, and trusted configuration.
5. Repository integrity, release artifacts, signing keys, and deployment credentials.
6. Confidential source code and generated outputs.

### Trust zones

| Zone | Trust level | Rule |
|---|---|---|
| Owner approval interface | Trusted only after authenticated confirmation | Approval is explicit, scoped, and digest-bound |
| Yuki control plane | Trusted computing base | Owns policy, identity, approvals, dispatch, and audit |
| Source snapshot / proposed patch | Untrusted input | Validate and mount read-only |
| Sandbox workload | Untrusted | Assume arbitrary code execution and compromise |
| Sandbox output | Untrusted | Treat as data; validate before import |
| Host OS and runtime | Trusted computing base | Harden, patch, minimize, and monitor |
| External network / registries | Untrusted | Pin artifacts and verify provenance |

A container is not automatically a sufficient security boundary. The selected runtime, kernel, configuration, host privileges, and mount topology all affect the actual isolation guarantee.

## 3. Threat actors and abuse cases

- **Malicious or compromised dependency:** executes install hooks, test discovery hooks, or import-time code to read secrets or persist on the host.
- **Prompt-injected repository content:** attempts to convince an agent to expose credentials, expand mounts, enable networking, or bypass approvals.
- **Compromised model/provider output:** emits hostile code, paths, commands, or output designed to exploit a runner.
- **Malicious test workload:** reads host files, probes metadata endpoints, forks processes, consumes resources, tampers with neighboring tasks, or exfiltrates data.
- **Compromised sandbox image or registry artifact:** introduces a backdoor into every execution.
- **Confused-deputy or approval replay:** reuses an approval for different code, target, image, policy, or workspace state.
- **Runtime failure / cleanup race:** leaves a workload running after cancellation, or returns output from a stale execution.
- **Output parser attack:** uses huge, malformed, binary, or terminal-control output to corrupt logs or downstream consumers.

## 4. Required controls

### Control plane and authorization

- Authenticate the owner through the configured trusted-principal mechanism; an actor ID string alone is not authentication.
- Bind approval to a canonical execution manifest containing source snapshot digest, selected test target, runtime image digest, policy version, resource limits, and output policy.
- Re-authorize immediately before dispatch; reject expired, replayed, or mismatched approvals.
- Keep agent planning and sandbox execution separate. A specialist cannot grant itself permissions or approve its own workload.
- Do not pass secrets into the workload environment, filesystem, mounts, command arguments, or logs.
- Do not expose the container runtime socket, host PID namespace, host network namespace, or privileged mode.

### Runtime isolation

- Prefer a rootless OCI runtime with user namespaces and enforced seccomp plus AppArmor/SELinux where supported; consider a microVM boundary for higher-risk workloads.
- Never run as host root. Drop all Linux capabilities; use no-new-privileges.
- Use a private PID, mount, IPC, and network namespace. Network must be disabled by default and enforced outside the workload, not merely by convention.
- Do not mount the host home directory, host procfs, writable sysfs, devices, Docker/Podman sockets, credential stores, or arbitrary host paths.
- Mount the selected source snapshot read-only. Provide a separate size-limited scratch/output mount.
- Use an immutable image referenced by digest, not a mutable tag. Verify image provenance and maintain an allow-list.
- Use cgroups v2 or equivalent hard limits for memory, CPU, PIDs, and I/O; enforce wall-clock timeout and bounded output/disk quotas.
- Use ephemeral instances and destroy them after completion, timeout, cancellation, or error.
- If a required control is unavailable, reject execution. Never silently weaken the policy.

### Input, output, and lifecycle

- Resolve and validate paths before constructing the execution manifest; reject traversal, symlinks, special files, and paths outside the selected snapshot.
- Do not accept arbitrary shell strings from model output. Use a fixed entrypoint and structured arguments.
- Cap stdout, stderr, artifacts, file count, and total output size. Record truncation explicitly.
- Treat all artifacts and logs as untrusted. Scan/validate before they enter the main workspace or trigger another tool.
- Cancellation must terminate the complete sandbox process tree and verify teardown.
- Record execution ID, actor, approval ID, manifest digest, source/image/policy digests, timestamps, exit status, timeout/cancellation state, resource usage, and output digests. Never log secret values.
- Importing artifacts into the main workspace is a separate operation requiring a diff review and fresh digest-bound approval.

## 5. Existing Yuki behavior and known gaps

- ApprovedTestRunner is a host subprocess runner. It uses a fixed Python module invocation, allow-list, approval callback, timeout, and audit callback, but its child process still executes with the host user's permissions. It is suitable only for trusted code and is not a sandbox.
- run_approved_regression_candidate rejects this host runner. It must remain fail-closed until a separately implemented and validated sandbox backend exists.
- The existing workspace proposal, diff, impact, and regression planning layers are preparation/review components; they do not provide isolation.
- `core/sandbox_policy.py` defines restrictive policy values. `core/sandbox_runtime.py` builds Docker argv and validates a capability declaration, but the argv builder does not launch Docker or probe the daemon. The capability record is metadata and is not proof of enforcement.
- The Docker argv builder now requires a sha256-pinned image, disables pulling at run time, bounds arguments, rejects symlink/root/comma-containing workspace paths, disables networking, drops capabilities, sets no-new-privileges, and constrains memory, swap, CPU, and PIDs. It still does not prove the daemon is rootless or that host-side controls are active.
- `hackback/sandbox.py` is a separate opt-in Docker runner and is not integrated with the regression-plan adapter. Its writable workspace mount and daemon trust assumptions require additional review; use only on a disposable host with a dedicated workspace containing no secrets.
- A container image alone, a subprocess timeout, a cleared environment, or a path allow-list does not prove sandbox isolation.
- No production sandbox backend is claimed by this document.

## 6. Sandbox backend acceptance gates

A backend is not eligible for regression workflow integration until all gates pass:

1. **Capability attestation:** reports runtime type/version, rootless status, namespaces, seccomp, mandatory access control, cgroup limits, network policy, and mount policy. Missing required capabilities fail closed.
2. **Manifest integrity:** approval binds the canonical manifest and all relevant digests; any mutation invalidates approval.
3. **Filesystem tests:** workload cannot read sentinel files outside the snapshot, follow symlinks into host paths, write source mounts, or access host sockets/devices.
4. **Network tests:** outbound, DNS, loopback-to-host, link-local, and cloud metadata access are blocked by default.
5. **Privilege tests:** workload cannot gain host root, capabilities, host namespaces, or access runtime control sockets.
6. **Resource tests:** CPU, memory, process, disk, output, and timeout limits are enforced under adversarial workloads.
7. **Lifecycle tests:** cancellation, timeout, crash, and daemon restart leave no running workload or writable mount behind.
8. **Output tests:** malformed, oversized, binary, and terminal-control output is safely bounded and represented.
9. **Audit tests:** denied, started, completed, failed, timed-out, cancelled, and cleanup-failure outcomes are attributable and tamper-evident within the supported audit model.
10. **Integration tests:** regression execution accepts only the concrete sandbox backend; host runner and backend spoofing remain rejected.
11. **Operational review:** supported OS/runtime matrix, patch cadence, image update process, incident response, and rollback are documented.
12. **Independent review:** security review of runtime configuration and adversarial tests is completed before production enablement.

## 7. Docker diagnostics probe: evidence limits and host-verification design

The bounded `core.docker_probe` command is an operator diagnostic, not an attestation mechanism.

### What the probe establishes

- A fixed Docker CLI argument vector was launched from an explicitly supplied executable path.
- The executable and its path components passed the current ownership, mode, symlink, and canonical-path checks immediately before process creation.
- The selected endpoint was a non-symlink Unix socket and was not world-writable at the time it was inspected.
- The CLI returned bounded UTF-8 JSON within the configured deadline and exit-status requirements.
- Parsed Docker daemon fields are **daemon-reported claims** only.

These observations do not establish that the executable remained unchanged between validation and execution, that the socket endpoint remained unchanged, that the daemon is uncompromised, or that any isolation control is active. The endpoint can be replaced after inspection; the executable path can also be subject to filesystem races. The current probe does not pin an executable file descriptor or verify a signed binary identity. Do not use this diagnostic as an authorization input.

### Evidence classes

A future verifier must keep three classes separate:

1. **Self-reported metadata:** Docker CLI/daemon output, runtime configuration, version strings, and declared capabilities. Useful for diagnostics; never sufficient for trust.
2. **Host-observed state:** observations collected by a narrowly privileged host verifier independent of the daemon response, bound to the exact runtime/container process identity and lifecycle. Examples include kernel namespace identities, cgroup membership and limits, mount-table state, active LSM profile/enforcement state, and process credentials.
3. **Behavioral acceptance tests:** controlled canary workloads that attempt prohibited reads/writes, namespace access, network egress, privilege changes, resource exhaustion, and persistence. Results must be tied to the exact image digest, policy digest, runtime instance, and test suite revision.

No single class is sufficient. Host-observed state can be incomplete or misinterpreted; behavioral tests sample behavior and cannot prove absence of every escape; self-reported metadata remains untrusted.

### Required host-verifier protocol

Before implementation can authorize execution, define a separate host-side verifier with these properties:

- It runs outside the workload and outside the model/provider process, under a dedicated least-privilege service identity.
- It accepts a one-time unpredictable nonce and a canonical execution manifest digest; it does not accept free-form claims from a specialist or container.
- It obtains the exact container/runtime ID from the trusted launch supervisor, then independently resolves the host PID and verifies process start time to prevent PID-reuse confusion.
- It collects kernel-backed namespace, UID/GID mapping, cgroup v2, mount, network, seccomp, LSM, capability, and runtime-socket exposure evidence from host interfaces. Unsupported or inaccessible observations are reported as unknown, never inferred as safe.
- It verifies the actual cgroup controls and effective mount/network policy, not merely requested CLI flags or daemon configuration.
- It binds every observation to nonce, manifest digest, runtime/container ID, process start identity, verifier version, host boot identity, and observation time.
- It emits a bounded, versioned evidence envelope with explicit source, collection method, observed value, limitations, and failure status. No caller-provided boolean may set `verified`, `attested`, or equivalent trust state.
- It fails closed on stale, partial, contradictory, replayed, or unverifiable evidence. Evidence expires when the container identity, policy, manifest, host boot, or relevant runtime state changes.
- It does not itself launch workloads, approve plans, grant permissions, or import artifacts. Those remain separate authorization and lifecycle responsibilities.

### Initial Linux process-observation implementation

`core/linux_host_evidence.py` now provides a bounded, read-only procfs snapshot parser for a supplied PID. It records the process start-time token twice to detect PID changes during collection, reads namespace-link identities, selected UID/GID and privilege fields, and cgroup-v2 membership. It rejects malformed or duplicate security fields, missing namespace links, unsafe cgroup paths, non-ASCII or oversized procfs files, and a symlink/non-directory procfs root.

This is a diagnostic parser, not a trusted verifier. The procfs root is injectable for deterministic tests and is not independently proven to be the host's real procfs mount. Namespace inode values are not compared with a trusted baseline; cgroup membership is not checked against controller files or effective limits; the collector does not inspect mounts, network policy, LSM state, seccomp filter contents, devices, sockets, or cleanup. Its output always has `attested=False` and enumerates controls that remain unknown. Do not use this snapshot to authorize execution.

### Initial cgroup-v2 limit observer

`core/cgroup_evidence.py` adds a separate read-only inspector for the cgroup-v2 membership reported by the process snapshot. It validates a canonical absolute membership path, rejects symlinked cgroup directories and control files, bounds control-file reads, validates controller names and parses the leaf values of `cpu.max`, `memory.max`, `memory.swap.max`, and `pids.max`. The result preserves unlimited values as `None`, includes the controller list, enumerates controls that remain unknown, and always sets `attested=False`.

The inspector does not establish that the process is actually attached to the inspected cgroup, that controllers are enabled for the subtree, that child processes cannot migrate, or that the kernel enforces the requested resource limits. It does not inspect I/O limits, pressure, delegation, or writable control-file exposure. Missing or inaccessible required controls cause collection to fail rather than being treated as safe. The caller must bind the membership to an independently verified host process identity before any future verifier can use these observations.

### Acceptance test protocol

The canary suite must run only on a dedicated disposable test host with no owner secrets and no production credentials. Each test records its exact policy/image/runtime digests and expected denial. At minimum, test host sentinel access, source write attempts, symlink traversal, host socket/device access, host/loopback/link-local/metadata egress, namespace entry, capability escalation, seccomp-denied syscalls, LSM denials, cgroup CPU/memory/PID limits, disk/output quotas, cancellation, daemon restart, and complete cleanup. A test that cannot run is inconclusive, not a pass.

The verifier implementation and canary suite require independent security review. Until then, all capability declarations remain untrusted and `validate_runtime_capabilities` must continue rejecting execution.

## 8. Residual risks and release decision


Containers share a host kernel; kernel vulnerabilities and runtime escapes remain possible. Rootless operation and defense-in-depth reduce risk but do not eliminate it. A microVM may provide a stronger boundary at additional operational cost, but it too requires hardening and validation.

Until the acceptance gates are met, Yuki must not execute untrusted generated code on the host. The developer workflow may continue to analyze source, prepare diffs, recommend tests, and request review, but execution remains unavailable for untrusted workloads.

**Release decision:** sandboxed developer execution is blocked. Do not mark this capability complete based only on an adapter, a policy object, or a container launch succeeding.

### Combined Linux diagnostic evidence envelope

`core/linux_sandbox_evidence.py` combines the existing process snapshot and cgroup-v2 leaf observations into a frozen schema-version-1 report. It binds the observations to the same reported cgroup membership, records wall-clock start/end and monotonic collection duration, rejects missing or ambiguous membership and unexpected attestation flags, and deduplicates explicit unknown controls.

This is a sequential diagnostic envelope, not an atomic snapshot or trusted host attestation. Both roots are caller-supplied paths; the process may exit, be reused, or migrate cgroups between reads; controller enablement and effective enforcement remain unverified. The report always has `evidence_class="diagnostic_only"`, `attested=False`, and `verified=False`. It must never authorize execution.

### Linux mountinfo diagnostic observer

`core/linux_mount_evidence.py` parses bounded `/proc/<pid>/mountinfo` records and exposes mount IDs, parent IDs, device identifiers, decoded root/mount paths, per-mount options, optional propagation fields, filesystem/source metadata, and the read-only flags reported in mount and superblock options. It rejects malformed field counts, duplicate mount IDs/options, invalid device identifiers, malformed octal escapes, oversized tables, symlinked procfs entries, and non-regular mountinfo files.

These are procfs-reported observations only. A reported `ro` flag does not prove effective write denial; the procfs root is caller-selected, namespace identity is not baseline-compared, and mounts can change after collection. The observer does not authorize execution and always returns `attested=False`.

### Linux namespace identity comparison

`core/linux_namespace_comparison.py` compares the observed user, PID, mount, IPC, and network namespace identities from two process snapshots. It explicitly classifies equal identities as shared namespaces and differing identities as distinct namespace identifiers. It rejects incomplete or duplicate namespace records and identical process identities.

The supplied baseline is not inherently trusted: a caller-selected PID and procfs root do not prove that the baseline is the host. Distinct inode labels do not prove effective isolation, correct UID/GID mappings, or resistance to namespace entry. The comparison is diagnostic only and always reports `attested=False` and `verified=False`; it cannot authorize execution.

### Linux user-namespace ID-map observer

`core/linux_userns_evidence.py` records bounded UID/GID mapping ranges and the optional `setgroups` policy from a process procfs entry. It validates numeric bounds, nonzero lengths, inside/outside overlap, map line counts, process start-time stability, and rejects symlinked mapping files. This provides useful diagnostics about identity translation.

The collector remains diagnostic only: its procfs root and process identity are caller supplied, mappings do not establish the host-side authority or effective privilege boundary, and observations are not atomic with other collectors. It always reports `attested=False` and `verified=False`; it must not be used to authorize execution.

### Linux LSM diagnostic observer

`core/linux_lsm_evidence.py` records the kernel's reported active LSM names, a process's current security context, the AppArmor profile/mode when identifiable, and SELinux's global enforcing flag when available. Inputs are bounded, ASCII-validated, and opened without following a final-component symlink. PID start time is checked before and after collection.

These observations do not prove that the reported policy is complete, loaded correctly, or denies a malicious workload. SELinux's enforcing flag is global; an AppArmor label is not a behavioral policy test. Caller-selected procfs/sysfs roots and non-atomic observations remain untrusted. Missing kernel files are recorded as unavailable, not treated as evidence of safety. The report is diagnostic-only and always has `attested=False` and `verified=False`.

### Linux network-namespace diagnostic observer

`core/linux_network_evidence.py` reads bounded `/proc/<pid>/net` interface counters, IPv4 routes, and IPv4 TCP listener tables. It validates interface names and counters, route masks/metrics, socket endpoints and table shape, enforces count/size limits, rejects symlinked records, and checks process start time before and after collection.

This is a snapshot of kernel-reported tables, not a connectivity test or egress policy verifier. It does not inspect IPv6 routes/listeners, UDP, Unix sockets, raw sockets, firewall rules, DNS/proxy behavior, loopback reachability, or host-service access. An absent IPv4 default route does not prove network isolation. Caller-selected procfs roots and non-atomic observations remain untrusted; the result is always diagnostic-only with `attested=False` and `verified=False`.

### IPv6 route-table diagnostics

The Linux network observer now reads `/proc/<pid>/net/ipv6_route` when available. It validates the fixed-width hexadecimal destination/source/next-hop fields, prefix lengths (0–128), metrics, flags, interface names, and route count. It records raw kernel hexadecimal addresses rather than guessing their byte-order presentation. The snapshot exposes IPv6 routes and whether an UP-flagged default route is reported.

A missing IPv6 route file is recorded as unavailable; it is not interpreted as proof IPv6 is disabled. An IPv6 default route is not proof of reachability, and absence of one is not proof of isolation. IPv6 listeners, neighbor discovery, firewall rules, policy routing, sockets, and actual egress behavior remain separate checks. The collector remains diagnostic-only, never attested or verified.

### Expanded Linux socket-table diagnostics

The Linux network observer additionally reads available `tcp6`, `udp`, `udp6`, and `unix` procfs tables. It reports TCP6 listeners, UDP local endpoints, and Unix socket type/state/inode/path metadata with bounded parsing. IPv6 addresses remain in raw kernel hexadecimal form; normalization is deferred until byte-order handling is validated against supported Linux architectures. Missing optional tables are not interpreted as proof that a protocol is disabled. Socket metadata is diagnostic only and does not prove cross-namespace reachability or isolation.


### Canonical execution manifest foundation

`core.sandbox_manifest` defines an immutable canonical JSON representation for a proposed sandbox workload. Its SHA-256 digest covers the source snapshot digest, immutable image reference, policy version, target, exact argv tuple and every validated sandbox policy field. A minimal approval-binding value can be compared against that digest so a change to source, command, image, target or resource/network policy invalidates the prior binding.

This is a manifest-integrity primitive only. It does not authenticate the actor, establish approval expiry or single-use storage, verify that the source snapshot was hashed correctly, attest the runtime, launch a worker or authorize artifact import. Those remain separate control-plane and host-verifier responsibilities. Do not treat possession of an actor ID or a matching digest as proof of authenticated approval. No sandbox execution is enabled by this work.


### Nonce- and manifest-bound evidence envelope with durable replay protection

`core.sandbox_evidence` defines a short-lived unpredictable challenge bound to one execution ID and exact canonical manifest digest. A host-side verifier can return a bounded canonical HMAC-SHA256 envelope containing issuer identity, runtime/container ID, host boot identity, PID plus process-start token, observation timestamp and explicit control observations. The control-plane verifier checks trusted issuer keys, signature, challenge/manifest binding, freshness, required-control completeness and positive enforcement observations.

Replay protection is now injected through `SQLiteSandboxNonceStore`, which atomically consumes each nonce under a SQLite write transaction and persists consumption across verifier restarts on one host. The verifier requires a nonce-store implementation; it no longer silently falls back to a process-local cache. SQLite remains single-host. Multi-host deployments must inject a shared atomic nonce service. Expired nonce rows are pruned during later consumes.

This is still a protocol/control-plane verification primitive, **not an implemented privileged host verifier or runtime attestation service**. The signing helper is safe only inside a separately hardened host service whose key is unavailable to Yuki workers, generated workloads, model processes and ordinary application code. If an untrusted process can access the HMAC key, it can forge evidence. Issuer-key provisioning/rotation, authenticated challenge transport, host-side process/container identity collection, evidence persistence and independent adversarial validation remain outstanding. A valid HMAC proves only that a configured key holder signed the payload; it does not prove that the collector observed the real host or that kernel enforcement is effective. The report deliberately has no `attested` or `verified` boolean. No sandbox execution is enabled by this work.


### Linux host-side sandbox policy observation service (diagnostic-only)

`core.linux_host_verifier.inspect_linux_sandbox_process` composes the existing bounded procfs and cgroup-v2 readers and compares available observations with a validated `SandboxPolicy`. It reports effective UID, no-new-privileges, seccomp filter mode, effective capability mask, CPU quota, memory maximum, swap maximum and process-count maximum as explicit pass/fail observations. Missing cgroup-v2 membership or malformed/unavailable required files fail closed.

The result always has `eligible_for_execution=False` and `signed_evidence=False`. It does not call the evidence signing helper. It explicitly retains unknowns for trusted host mount identity, namespace baseline, rootless runtime identity, mount topology, network reachability, LSM profile enforcement, cgroup delegation/descendant coverage, immutable runtime image identity and process-tree teardown. Procfs/cgroup roots supplied to this function are paths, not proof that the service is reading authentic host mounts. This module is an operator/host diagnostic and policy-comparison layer—not the privileged verifier, not attestation and not an execution authorization point.

Before any signing integration, deploy the collector in a separately hardened host service, establish trusted mount roots and runtime/container identity, inspect mount/network/LSM/runtime socket exposure, validate cgroup controller enablement and descendants, bind observations to the exact runtime instance and independently review adversarial tests. Do not expose signing keys to this module's caller or to agent workers.
