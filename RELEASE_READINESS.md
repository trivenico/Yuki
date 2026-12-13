# Yuki Release Readiness Gates

This checklist defines the evidence required before calling a Yuki build usable by its intended audience. A pull request being open or mergeable is not release evidence. Mark a gate complete only after recording the relevant CI run, test report, review, or operational artifact.

## 1. Local installation and first run

- [ ] Supported Python versions are declared and exercised in CI.
- [ ] A clean virtual environment can install the project from the documented instructions.
- [ ] `python main.py doctor` completes without importing optional desktop, voice, or security dependencies unnecessarily.
- [ ] `python main.py setup` configures a provider without writing credentials to tracked files.
- [ ] `python main.py provider-test` verifies a real provider request and reports sanitized failures.
- [ ] Missing configuration and unavailable providers produce actionable, non-secret error messages.

## 2. Canonical application entrypoint

- [ ] `main.py` is the only documented application entrypoint and preserves CLI exit codes.
- [ ] No-argument startup selects the intended local terminal experience.
- [ ] Explicit CLI, web, and desktop commands dispatch without eagerly importing unrelated optional dependencies.
- [ ] Packaging entrypoints resolve to `main:main`.
- [ ] A clean-install smoke test exercises the packaged entrypoint, not only direct module imports.

## 3. Brain and specialist execution

- [ ] Brain plans persist across process restarts.
- [ ] Repeating a request with the same idempotency key does not create duplicate plans or tasks.
- [ ] Invalid plans, unknown specialists, dependency cycles, and malformed task inputs fail closed.
- [ ] Specialist concurrency, task count, prompt size, and execution time are bounded.
- [ ] Approval-required tasks cannot execute before an authorized approval.
- [ ] Cancellation, interruption, retry, and recovery preserve durable task state.
- [ ] Specialist outputs are treated as untrusted data and cannot grant permissions or authorize tools.
- [ ] Tests demonstrate the catalog definitions are routable; profile count alone is not evidence of capability.

## 4. Memory and privacy

- [ ] Memory retrieval is disabled unless the owner explicitly enables it.
- [ ] Memory is isolated by authenticated owner wherever multi-user surfaces are used.
- [ ] Consent storage corruption and retrieval failures fail closed.
- [ ] Memory provenance, correction, conflict, retention, and deletion behavior are tested.
- [ ] Logs and error messages do not expose secrets, private prompts, or stored memory content.

## 5. Security boundaries

- [ ] Tool execution is deny-by-default and each enabled tool has a narrow allow-list.
- [ ] Approval decisions are bound to the exact task contract and cannot be replayed for another task.
- [ ] API routes enforce authentication and owner authorization server-side.
- [ ] Web binding remains loopback-only unless an explicitly reviewed deployment configuration is used.
- [ ] Generated code and shell commands are never executed automatically.
- [ ] Dependency, secret, static-analysis, and security regression checks pass.
- [ ] Threat model and security review findings are recorded and resolved or accepted by an owner.

## 6. Lifecycle and reliability

- [ ] Startup failure closes every resource already acquired.
- [ ] Normal exit, EOF, interruption, and exceptions trigger deterministic shutdown.
- [ ] Shutdown is idempotent and failed cleanup can be retried safely.
- [ ] SQLite stores handle concurrent access and process restart scenarios.
- [ ] Backup and restore procedures are tested against a real workspace copy.
- [ ] Health/readiness output distinguishes unavailable optional capabilities from fatal startup failures.

## 7. Surface integration

- [ ] CLI, terminal, API/web, and desktop use the intended shared application services.
- [ ] Surface-specific authentication, session, and encrypted-storage boundaries remain intact.
- [ ] Each surface has startup, normal-operation, failure, and shutdown integration tests.
- [ ] Optional voice and external integrations are disabled by default and documented separately.

## 8. Release evidence

- [ ] Full automated test suite passes on supported operating systems and Python versions.
- [ ] CI has completed successfully for the exact release commit.
- [ ] A clean-machine installation and first-run walkthrough has been completed.
- [ ] Security review, dependency review, and backup/restore evidence are attached to the release.
- [ ] Known limitations, supported providers, and recovery instructions are documented.
- [ ] Release owner explicitly approves the release.

## Current project status

This file is a gate definition, not a claim that the gates have passed. During active development, keep individual PR validation results and unresolved blockers visible. Do not describe Yuki as production-ready until the applicable gates above have evidence.
