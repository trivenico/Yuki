# Mathematical foundations for Yuki intelligence

**Status:** engineering design and evaluation plan, not a claim of AGI/ASI.

Yuki should use mathematical methods where they improve observable system behavior. These methods complement capable language models; they do not independently create general or superhuman intelligence.

## 1. Linear algebra: representation, retrieval and ranking

Use vector representations for semantic retrieval and structured feature vectors for ranking.

For normalized vectors, cosine similarity is:

\[
s(x,y)=\frac{x^\top y}{\|x\|_2\|y\|_2}
\]

Implementation requirements:
- Keep embedding model, dimensions, normalization, chunking and index version in metadata. Never compare vectors from incompatible spaces.
- Combine semantic similarity with symbolic filters such as owner, workspace ACL, freshness, source type and skill preconditions. ACL filters must run before content is exposed.
- Use bounded top-k retrieval, deduplication and source provenance. Re-ranking must not override access controls.
- Benchmark recall@k, precision@k, nDCG, latency and memory use against a lexical baseline.
- Treat embedding output as untrusted retrieval hints, not executable instructions.

Potential components: core/retrieval, knowledge, vector-index adapters and an offline evaluation suite. Keep storage/provider adapters replaceable.

## 2. Probability: uncertainty, calibration and evidence

Represent uncertain decisions explicitly instead of turning model confidence language into a numeric probability.

For a binary event, calibration means that among predictions near probability p, approximately p of those outcomes should occur. Measure with Brier score:

\[
\operatorname{BS}=\frac{1}{N}\sum_{i=1}^{N}(p_i-y_i)^2
\]

And expected calibration error (ECE) over defined probability bins.

Implementation requirements:
- Separate model-reported confidence, empirical calibrated probability, evidence strength and policy decision.
- Track provenance and freshness for evidence; conflicting sources should increase uncertainty.
- Use abstention or ask for clarification when confidence is below a task-specific threshold or the evidence is incomplete.
- Calibrate per task family using held-out outcomes; do not reuse evaluation data for calibration.
- Do not infer factual correctness from fluent explanations or repeated model agreement.

Potential components: evaluation/calibration.py, decision/evidence records and task-specific thresholds. Thresholds should be versioned and reviewed.

## 3. Optimization: planning, scheduling and resource allocation

Formulate planning as constrained optimization only where the objective and constraints can be measured.

A bounded plan selector can minimize:

\[
\min_{z\in\mathcal{F}}\;\alpha\,C(z)+\beta\,L(z)+\gamma\,R(z)
\]

where C is estimated cost, L is latency, R is risk, and the feasible set F encodes permissions, dependencies, deadlines, resource limits and owner constraints.

Implementation requirements:
- Keep authorization and safety constraints hard; never trade them away for lower cost or latency.
- Apply budgets for tokens, wall time, tool calls, concurrency, storage and retries.
- Use deterministic scheduling baselines first (priority, deadline, fairness, capacity); introduce more complex solvers only when benchmarks show improvement.
- Use bounded retries and checkpointing. Side-effecting tasks with unknown outcomes must not be replayed automatically.
- Record predicted versus actual cost, latency, success and resource consumption.

Potential components: core/planning, automation/scheduling, cost estimators and offline simulation tests.

## 4. Evaluation and promotion

Every mathematical component must have:
- A simple baseline and a held-out benchmark.
- Reproducible datasets/splits, metric definitions and versioned parameters.
- Tests for adversarial inputs, privacy boundaries, data leakage and failure behavior.
- p50/p95 latency, memory, CPU and cost measurements under representative load.
- Human review before a new model, index, threshold, solver or policy is promoted.

Do not silently learn from private conversations or update production model weights. User feedback may create consent-gated candidate preferences or skill revisions; promotion remains an offline, reviewed, reversible process.

## 5. Suggested implementation sequence

1. Establish task-specific benchmark datasets and baseline metrics.
2. Add provenance-aware lexical + vector retrieval with strict owner/workspace filtering.
3. Add probability calibration and explicit abstention to selected decision-support tasks.
4. Add deterministic budget/deadline scheduling, then benchmark constrained optimization.
5. Integrate each component behind stable interfaces and the canonical runtime; keep main.py as the lightweight dispatcher.
6. Gate release on cross-platform tests, privacy/security review and measured quality/performance improvements.

A mathematically sophisticated component is not automatically useful. Adopt it only when it improves measured task quality, reliability, latency or cost without weakening privacy or authorization.
