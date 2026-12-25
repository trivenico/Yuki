# Production release gate

Run `python main.py release gate` to print a read-only inventory of required
release evidence. The command exits with status 3 while the gate is blocked.
It does not start providers, workers, tools, network probes, or model inference.

The twelve requirements cover exact-head CI and supported platforms; independent
security review; authentication and authorization; data deletion, retention,
backup and restore; secrets and key lifecycle; Knowledge Core workspace/source
trust; tool and skill governance; worker supervision; sandbox isolation;
observability and incident response; software supply-chain integrity; and
fresh-install, upgrade, migration, rollback and restore acceptance.

Every requirement is deliberately marked `not_verified`. The inventory does
not accept user-editable flags or infer completion from configuration, source
files, partial CI, or benchmark scores. An authorized release process must
independently verify evidence for the exact immutable release commit. This is
a checklist, not a cryptographic attestation or deployment gate.

Capability evaluation and production release acceptance are separate. Yuki's
ASI direction remains a long-term research ambition, not a current capability
claim.
