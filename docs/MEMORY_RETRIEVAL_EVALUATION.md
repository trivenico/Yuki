# Memory retrieval evaluation

Yuki's memory quality is a measurable product capability, not a claim inferred
from model size or a semantic-search dependency.

## Offline metric contract

`evaluation.memory_retrieval_metrics.retrieval_metrics` computes:

- **Precision@k**: relevant retrieved IDs divided by the requested cutoff.
- **Recall@k**: relevant retrieved IDs divided by all explicitly labelled relevant IDs.
- **Reciprocal rank**: inverse position of the first relevant result, or zero.
- **nDCG@k**: normalized discounted gain for binary relevance labels.

The evaluator rejects duplicate IDs, malformed labels, invalid cutoffs, and
candidate/relevance collections larger than 10,000 entries. It is deterministic
and has no model, network, database, or dataset dependency.

## Privacy and acceptance

Use synthetic or explicitly de-identified fixtures with owner-approved relevance
labels. Never upload private owner memory, conversation content, embeddings, or
retrieval traces to a benchmark service. Evaluate retrieval changes against a
fixed held-out fixture and compare precision, recall, reciprocal rank, and nDCG
with the previous release. A change must not silently alter stored memories or
override provenance, explicit owner corrections, or conflict-resolution policy.

This is an evaluation primitive only. It is not connected to production memory
retrieval and does not establish that semantic retrieval is enabled. Any future
embedding provider must be separately reviewed for local-only execution,
network denial, resource bounds, timeout/cancellation, owner isolation, and
deletion semantics before runtime integration.
