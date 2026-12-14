# Yuki agent training dataset v1

This workflow validates a curated, auditable JSONL dataset for supervised fine-tuning. It is deliberately separate from conversation history and runtime memory. Never export raw user conversations by default.

## Record contract

Each JSONL record must contain exactly:

- `record_id`: stable unique identifier.
- `category`: bounded task category.
- `leakage_group`: stable grouping key; related examples receive the same deterministic split.
- `provenance`: `owner_authored`, `licensed`, or `explicitly_consented`.
- `consent_status`: must be `approved`.
- `license_id`: identified license or documented owner-authored basis.
- `license_status`: must be `approved` after rights review.
- `privacy_classification`: `public` or `sanitized`.
- `redaction_status`: must be `complete`.
- `review_status`: must be `approved`.
- `messages`: bounded plain-text messages with `system`, `user`, or `assistant` roles.

Unknown eligibility metadata fails closed. The validator detects several common credential formats but is not a comprehensive PII, secrets, copyright or legal-consent detector. Human reviewers remain responsible for source rights, consent evidence and redaction.

## Validate

```python
from pathlib import Path
from knowledge.training_dataset import validate_training_jsonl

dataset = validate_training_jsonl(Path("yuki_training.jsonl").read_bytes())
print(dataset.counts)
print(dataset.source_sha256)
print(dataset.manifest_sha256)
```

Records are normalized and sorted, then hashed with eligibility metadata. Splits use a stable SHA-256 bucket per leakage group. The 80/10/10 ratios are expected proportions, not minimum counts for small datasets. Inspect counts and use enough independent groups before training. Never move examples between splits to improve test performance.

## Safe pilot workflow

1. Start with a small, human-reviewed set of owner-authored examples.
2. Validate eligibility and inspect split counts locally.
3. Preserve JSONL, source hash, manifest hash, model revision, tokenizer revision, training configuration and output artifact hash.
4. Run baseline evaluation before training.
5. Smoke-test model loading and one training batch in the selected GPU runtime.
6. Run a bounded LoRA/QLoRA pilot only after smoke tests pass.
7. Evaluate on the untouched test split and Yuki's security/tool-use suite.
8. Register adapters as candidates. Human review is mandatory; never auto-activate or deploy from a notebook.

## Privacy and execution boundary

Use private datasets and notebooks. Upload only curated approved data and non-sensitive manifests. Never upload secrets, raw conversations, private workspace documents, credentials or restricted personal data. The validator does not launch training, download models, modify weights, merge adapters or deploy candidates. Those are separate privileged workflows requiring resource budgets, approvals, provenance and rollback.
