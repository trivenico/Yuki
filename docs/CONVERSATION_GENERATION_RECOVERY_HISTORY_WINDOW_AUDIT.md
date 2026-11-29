# Conversation Generation Recovery: History-Window Correlation Audit

**Finding:** Recovery could leave durable generation records permanently marked `running` when their user message was older than the most recent 200 conversation messages.

**Severity:** Low (P3)  
**Scope:** `core/conversation_service.py`, `core/conversation_store.py`

## Evidence

During recovery, the service loaded at most 200 recent messages and searched that page for each generation's `user_message_id`. The store's history API intentionally returns only the latest `limit` messages when no sequence cursor is supplied.

When an assistant response had already been committed but the process stopped before `finish_generation`, the generation remained `running`. If more than 200 messages were subsequently appended (for example by another supported store-level workflow), recovery could no longer find the original user message. It then skipped both reconciliation and terminal status update. Repeated recovery attempts repeated the same bounded scan and left the stale record indefinitely.

This is an operational lifecycle/integrity issue: it does not expose another owner's messages or cause model/tool work to be replayed, but it can leave generation status permanently inaccurate and pollute interrupted-run monitoring.

## Remediation

- Added `ConversationStore.get_message(owner_id, conversation_id, message_id)`, an owner-scoped direct lookup by stable message ID.
- Updated generation recovery to use that lookup rather than scanning a bounded recent-history page.
- Kept the subsequent-message check sequence-based and bounded to one message.
- Added store coverage proving an old message can be fetched after 205 later messages, including owner isolation.
- Added service regression coverage proving a generation with a saved assistant response is reconciled after its original user message falls outside the latest-200 window, and that the saved answer is replayed without invoking the model again.

## Validation limits

The regression tests were added to the PR branch. They have not been executed locally in this audit pass. GitHub Actions results must be checked separately; this report does not claim that the tests or CI have passed.
