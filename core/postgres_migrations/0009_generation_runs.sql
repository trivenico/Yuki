CREATE TABLE public.conversation_generation_runs (
 generation_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, owner_id TEXT NOT NULL,
 request_id TEXT NOT NULL, user_message_id TEXT NOT NULL, status TEXT NOT NULL,
 checkpoint TEXT NOT NULL DEFAULT '{}', started_at TEXT NOT NULL, updated_at TEXT NOT NULL, finished_at TEXT
);