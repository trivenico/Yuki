# Production release gate

Run `python main.py release gate` to print a read-only inventory of required
release evidence. The command exits with status 3 while the gate is blocked.
It does not start providers, workers, tools, network probes, or model inference.

The fourteen requirements cover exact-head CI and supported platforms; independent
security review; authentication and authorization; data deletion, retention,
backup and restore; secrets and key lifecycle; Knowledge Core workspace/source
trust; tool and skill governance; worker supervision; authenticated reservation-backed inference admission; reproducible intelligence capability evaluation; sandbox isolation;
observability and incident response; software supply-chain integrity; and
fresh-install, upgrade, migration, rollback and restore acceptance.

The inference-admission requirement remains blocked until the host-authorized pre-claim coordinator, durable idempotent reservation journal, exact fencing-generation binding, crash/cancellation/revocation reconciliation, and concurrency acceptance are implemented and verified. The intelligence-evaluation requirement remains blocked until versioned held-out evaluations, baselines, provenance, regression checks, calibration, resource/latency measurements, and human-reviewed promotion evidence exist.

Every requirement is deliberately marked `not_verified`. The inventory does
not accept user-editable flags or infer completion from configuration, source
files, partial CI, or benchmark scores. An authorized release process must
independently verify evidence for the exact immutable release commit. This is
a checklist, not a cryptographic attestation or deployment gate.

Yuki's AGI/ASI direction is a product capability target, not merely a research
topic. It is intended to shape measurable capabilities in general reasoning,
learning from consented interaction and task outcomes, long-term memory,
planning, problem solving, creativity, decision quality, and efficient
computation. Those capabilities must be evaluated independently and reported
with evidence; no AGI or ASI achievement is claimed today. Production release
acceptance remains a separate gate covering security, reliability, privacy,
operations, and deployment readiness.
