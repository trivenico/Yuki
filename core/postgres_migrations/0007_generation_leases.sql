CREATE TABLE public.conversation_generation_leases (
 conversation_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, lease_token TEXT NOT NULL,
 expires_at DOUBLE PRECISION NOT NULL
);