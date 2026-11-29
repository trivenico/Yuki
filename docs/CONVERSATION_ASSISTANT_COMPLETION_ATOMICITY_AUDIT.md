# Conversation Assistant Completion: Atomic Terminal-State Audit

**Finding:** The service previously committed an assistant message and then finalized its generation row in a separate database transaction, ignoring the boolean result of `finish_generation()`.

**Severity:** Medium (P2)  
**Scope:** `core/conversation_service.py`, `core/conversation_store.py`

## Impact

A database error between the two writes could leave a durable assistant response paired with a generation still marked `running`. A competing or otherwise unexpected terminal transition could also cause `finish_generation()` to return false while the service still returned a successful result. Recovery could eventually reconcile some of these rows, but the service did not guarantee that a successful response and its terminal status were committed together.

This is a durable lifecycle-consistency issue. It does not by itself replay model/tool side effects, but it can misreport generation state and leave stale running records.

## Remediation

Added `ConversationStore.append_assistant_and_finish_generation()`. It:
- Verifies the owner-scoped conversation and running generation.
- Validates the requested terminal status (`completed`, `failed`, or `cancelled`).
- Checks the current lease token for a new assistant write when one is supplied.
- Claims the expected conversation version and inserts the assistant message.
- Conditionally transitions the generation from `running` to its terminal status.
- Commits both changes together; any failed condition or database error rolls back both.

Updated `ConversationService` to use this atomic operation rather than separate `append_message()` and `finish_generation()` calls. A missing/competing terminal transition now raises a conflict instead of being silently ignored.

A regression test injects a database trigger failure during the status update and verifies that the assistant message insert is rolled back and the generation remains running. It then retries without the injected failure and verifies both writes commit. A service-level test verifies completed requests leave no running generation.

## Validation limits

The source and regression tests have been committed to PR #1346. They have not been executed locally in this pass. GitHub Actions results are checked separately; this report does not claim tests or CI have passed.
