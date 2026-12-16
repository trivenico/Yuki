# Production release gate

Yuki's production release gate is intentionally conservative. The command

```bash
python main.py release gate
```

prints a read-only inventory of required release evidence and exits with status
3 while the gate remains blocked. It does not start providers, workers, tools,
network probes, or model inference.

## Evidence requirements

1. Exact-head CI and supported-platform acceptance.
2. Independent security review and remediation.
3. Authentication, authorization, owner isolation, and session lifecycle.
4. Data deletion, retention, backup, and restore.
5. Secrets, encryption, key rotation, and recovery.
6. Knowledge workspace, source trust, and parser verification.
7. Tool and skill governance, approvals, revocation, and audit.
8. Least-privilege specialist worker supervision and recovery.
9. Independent sandbox isolation acceptance.
10. Observability, incident response, and runbooks.
11. Reproducible builds, SBOM, artifact signing, and provenance.
12. Fresh install, upgrade, migration, rollback, and restore acceptance.

## Important limitation

The inventory deliberately marks every requirement `not_verified`. It does
not accept user-editable flags, infer completion from configuration or source
files, or treat partial CI as release evidence. An authorized release process
must independently verify evidence for the exact immutable release commit.
This CLI is a checklist, not a cryptographic attestation or deployment gate.

Do not interpret an empty blocker list or a future green checklist as ASI/AGI
evidence. Capability evaluations and production release acceptance are separate
processes. Yuki's ASI direction remains a long-term research ambition, not a
current capability claim.
