# Production Acceptance Gates

This document defines the release bar for Yuki. A feature being implemented,
a pull request being mergeable, or one workflow passing is not evidence that
the complete application is production-ready.

## Release rule

Do not label a build production-ready or expose a new execution surface to
public/production traffic until every mandatory gate below has evidence on the
same release candidate commit. Keep incomplete capabilities disabled by
default. A draft integration PR is not a release candidate.

## Mandatory gates

### 1. Reproducible build and installation
- [ ] Clean install succeeds from the documented lockfiles on supported
      operating systems and Python versions.
- [ ] Optional dependencies are actually optional; minimal installation and
      full-feature installation are both tested.
- [ ] Database migrations run from an empty database and upgrade from each
      supported prior schema.
- [ ] Startup fails closed on invalid secrets, unsafe filesystem permissions,
      missing production security configuration, or incompatible schema.
- [ ] Backup and restore are exercised, including encrypted owner data and
      encryption-key recovery.

### 2. Identity, authorization and isolation
- [ ] Authentication, session rotation/revocation, rate limits and login-abuse
      controls pass their security suites.
- [ ] Every owner-scoped API derives identity from the authenticated principal;
      request bodies and model output cannot select another owner.
- [ ] Cross-owner tests cover conversations, memory, learning, Knowledge,
      OAuth, artifacts, tasks, specialist state and audit records.
- [ ] Tool execution uses one central authorization gateway, least-privilege
      scopes, policy revisions and explicit approval for high-risk actions.
- [ ] No production route can bypass the canonical runtime or invoke a
      privileged adapter directly.

### 3. Memory, learning and privacy
- [ ] Memory and learning are opt-in, owner-scoped, encrypted where required,
      and independently revocable.
- [ ] Local preference capture, retrieval, model-training consent and any
      training/export consent remain distinct.
- [ ] Conversation/task content is not silently converted into model-training
      data. Learning signals are minimized, validated and provenance-tagged.
- [ ] Erasure fences block concurrent writes; all stores share the exact
      runtime-owned fence instance.
- [ ] Erasure tests cover memory, learning, Knowledge, OAuth local credentials,
      remote provider revocation, devices, artifacts and encryption keys.
- [ ] Deletion reports distinguish requested, in-progress, blocked, verified
      and completed stages. No stage is marked complete without adapter
      evidence.

### 4. Agents, tools and background workers
- [ ] Specialist manifests are signed/validated, versioned and allowlisted.
- [ ] Every worker has bounded inputs, timeouts, retries, resource limits,
      cancellation, audit evidence and a trusted workload identity.
- [ ] Maintenance supervisors are host-owned, explicitly enabled, single-leader
      where required, lease-fenced, restart-safe and gracefully stoppable.
- [ ] Worker recovery, lease takeover, duplicate delivery, provider outage and
      shutdown timeout tests pass.
- [ ] Sandboxed execution is isolated from the application host and secrets;
      a local subprocess is not accepted as a sandbox.

### 5. Reliability and operations
- [ ] Exact-release CI is green across the supported OS/Python matrix.
- [ ] Integration tests exercise the real composition root and persistent
      stores, not only isolated service mocks.
- [ ] Structured logs, metrics, traces and alerts omit credentials, prompts,
      raw private content and owner identifiers.
- [ ] Readiness/liveness, graceful shutdown, bounded queues, backpressure and
      dependency outage behavior are verified.
- [ ] Disaster recovery, data retention, incident response and security
      vulnerability handling are documented and rehearsed.

### 6. Performance and AI quality
- [ ] Representative workload benchmarks establish latency, throughput,
      memory and cost baselines before adding CUDA/C++, Triton, JAX, Rust or
      Mojo/MAX acceleration.
- [ ] Retrieval, planning, tool selection and specialist routing have
      regression datasets and measurable quality thresholds.
- [ ] Model/provider changes pass safety, factuality, refusal, prompt-injection
      and tool-authorization evaluations.
- [ ] Learning improvements are evaluated against held-out tasks and rollback
      criteria; recommendation systems never silently grant permissions or
      execute actions.
- [ ] Claims about AGI/ASI are not release criteria. Report demonstrated
      capabilities and measured limits instead.

## Release evidence packet

For each release candidate, attach:
1. Exact commit SHA and dependency/lockfile hashes.
2. Complete CI run links and test matrix results.
3. Migration, backup/restore and clean-install evidence.
4. Threat-model review and security test results.
5. Erasure lifecycle evidence for every registered adapter.
6. Performance and AI-quality benchmark reports.
7. Known limitations, disabled features, rollback plan and operator runbook.

## Current integration status

The active integration branch is still a draft engineering line. Passing
individual workflow jobs does not satisfy the gates above. In particular,
canonical production composition of the complete account-erasure lifecycle,
all-store erasure verification, clean-install/upgrade evidence and full
release-candidate CI remain release blockers until independently verified.
