ALTER TABLE public.conversations ADD COLUMN version INTEGER NOT NULL DEFAULT 0;
ALTER TABLE public.conversations ADD COLUMN archived BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE public.conversations ADD CONSTRAINT ck_conversations_version CHECK(version >= 0);