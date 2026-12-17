# Memory correction and lifecycle contract

Owner memory has no implicit time-to-live: an old fact is not silently deleted
because it was not recently retrieved. Owners can explicitly correct or delete
entries. A correction preserves the original creation timestamp, records the
previous text with a correction timestamp, sets `updated_at`, and marks
provenance as `owner_corrected`. Correction history is bounded to the most
recent 20 changes per entry.

Confidence is optional owner-supplied metadata in the inclusive range 0..1;
it is not an automatically inferred probability. Updates validate all fields
before writing, and a missing memory ID is a no-op returning `None`.

Deletion remains explicit. Any future expiry policy must be separately
configurable, visible to the owner, and must not override legal holds or
backup/replica deletion obligations. Retrieval freshness may influence ranking,
but must never rewrite the underlying fact or claim truth.

## Structured contradiction detection

`core.memory_conflicts.detect_memory_conflicts` compares explicitly structured
claims using normalized subject + predicate keys. Different normalized values
are surfaced as unresolved conflicts. It deliberately does not infer claims
from prose, decide which value is true, rank by recency/confidence, mutate
memory, or discard either source. The owner-facing resolution workflow must
retain both claim IDs and record an explicit owner decision before any
supersession occurs. This detector is a conservative primitive, not a complete
natural-language contradiction engine.
