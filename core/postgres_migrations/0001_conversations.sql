CREATE TABLE public.conversations (
 conversation_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, title TEXT NOT NULL,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);