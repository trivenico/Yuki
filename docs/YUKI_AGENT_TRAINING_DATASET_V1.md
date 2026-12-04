# Yuki agent training dataset v1

This workflow creates an auditable, consent-aware JSONL dataset for supervised
fine-tuning. It is deliberately separate from conversation history and from
runtime memory. Do not export raw user conversations into training data.

## Record contract

Each JSONL line must be an object with:

- `record_id`: stable unique identifier.
- `category`: short task category such as `planning`, `coding`, or `security_review`.
- `leakage_group`: stable group for related examples; all examples in a group
  receive the same deterministic split.
- `provenance`: `owner_authored`, `licensed`, or `explicitly_consented`.
- `consent_status`: must be `approved`.
- `license_id`: identified license or documented owner-authored basis.
- `license_status`: must be `approved` after a rights review.
- `privacy_classification`: `public` or `sanitized`.
- `redaction_status`: must be `complete`.
- `review_status`: must be `approved`.
- `messages`: bounded chat messages with `system`, `user`, or `assistant`
  roles and plain-text content.

Unknown or missing eligibility metadata fails closed. The validator rejects
several common credential formats, but it is not a comprehensive PII, secrets,
copyright, or legal-consent detector. A human must review source rights and
redaction before marking a record eligible.

## Validate locally

```python
from pathlib import Path
from knowledge.training_dataset import validate_training_jsonl

dataset = validate_training_jsonl(Path("yuki_training.jsonl").read_bytes())
print(dataset.counts)
print(dataset.source_sha256)
print(dataset.manifest_sha256)
```

The validator sorts records, hashes content and eligibility metadata, and
assigns splits by leakage group using a stable SHA-256 bucket. The 80/10/10
ratios are expected proportions, not guaranteed minimum counts for small
datasets. Inspect counts and add enough independent groups before training.
Never move examples between splits to improve reported test performance.

## First experiment

1. Start with 100-300 human-reviewed examples authored for Yuki.
2. Validate eligibility and inspect split counts locally.
3. Preserve the JSONL, source hash, manifest hash, model revision, tokenizer
   revision, training configuration, and output artifact hash together.
4. Run a baseline evaluation before training.
5. Smoke-test model loading and one training batch in the selected GPU runtime.
6. Run a one-epoch LoRA/QLoRA pilot only after the smoke test succeeds.
7. Evaluate on the untouched test split and Yuki's security/tool-use suite.
8. Register the adapter as a candidate. Human review is mandatory; never
   auto-activate or deploy from the notebook.

## Kaggle privacy boundary

Use a private Kaggle dataset/notebook. Upload only the curated, approved JSONL
and non-sensitive manifest. Never upload secrets, raw conversations, private
workspace documents, credentials, or restricted personal data. Use Kaggle
Secrets for any required credentials; do not commit tokens to Git.
