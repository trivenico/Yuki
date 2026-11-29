CREATE TABLE public.conversation_messages (
 message_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, sequence INTEGER NOT NULL,
 role TEXT NOT NULL, content TEXT NOT NULL, idempotency_key TEXT NOT NULL, created_at TEXT NOT NULL
);