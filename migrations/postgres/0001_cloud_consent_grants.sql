-- Yuki cloud-consent grant store (PostgreSQL)
-- Apply with a migration role. The runtime role needs only SELECT/INSERT/UPDATE
-- on this table and does not need CREATE privileges.
CREATE TABLE IF NOT EXISTS yuki_cloud_consent_grants (
    grant_hash TEXT PRIMARY KEY,
    owner_hash TEXT NOT NULL,
    task_hash TEXT NOT NULL,
    classification TEXT NOT NULL CHECK (classification = 'public'),
    prompt_digest TEXT NOT NULL,
    destination_digest TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('active', 'consumed', 'revoked')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    consumed_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS yuki_cloud_consent_owner_idx
    ON yuki_cloud_consent_grants(owner_hash, state, expires_at);

-- Runtime access should be granted to a dedicated role by deployment-specific
-- SQL after creating that role; role names and ownership are environment-specific.
