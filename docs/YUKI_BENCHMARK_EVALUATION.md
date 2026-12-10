# Yuki benchmark evaluation

Yuki's benchmark evaluator is a deterministic scoring boundary for outputs that have already been produced. It does not call providers, execute tools, train models, change routing, or promote releases.

## Current contract

- Input is a bounded sequence of benchmark observations with stable case IDs, categories, expected output, actual output, latency, cost, and an explicitly supplied safety-violation flag.
- Correctness currently means exact UTF-8 output equality. This is intentionally conservative and is not a semantic-quality metric.
- The report stores SHA-256 digests of expected and actual outputs, not the raw text or prompts.
- Aggregates include exact-match rate, mean latency, nearest-rank p95 latency, total cost, and safety-violation count/rate.
- Reports are canonical-digest bound and can be integrity checked with `validate_benchmark_report`.
- Input provenance is owner-supplied and unverified. The evaluator cannot independently verify timing, cost, model identity, safety labels, or that outputs came from the declared model.


## Retrieval evaluation

The retrieval benchmark measures Recall@k, Precision@k, MRR, NDCG@k, and hit
rate against owner-supplied relevant document IDs. Reports retain case IDs,
query SHA-256 digests, counts, and aggregate metrics; raw queries and document
IDs are omitted. The report's provenance remains
`owner_supplied_unverified` and `verified=false`: hashing proves report
integrity, not the truth of the relevance judgments or the identity of the
retriever that produced them.

Use `validate_retrieval_report(report)` before consuming a persisted or
transferred report. It validates schema, bounded counts, per-case recall and
precision, ranking-metric ranges, canonical case ordering, aggregate
consistency, provenance labels, and the canonical SHA-256 digest. This is an
integrity check, not a semantic evaluation or security certification.

## Limitations and next gates

No benchmark corpus, human grading, statistical confidence intervals, semantic judge, cross-model comparison, trend store, or release gate is implemented yet. Safety-violation labels are supplied by the benchmark harness and must not be interpreted as an automated security assessment. Do not promote models based on this report alone. Future comparisons must use the same immutable held-out cases, evaluator version, and scoring rubric, and require human review.
