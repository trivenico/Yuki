-- Yuki cloud-consent grant store.
-- Applied only by the dedicated migration executor. Runtime roles receive
-- narrowly scoped DML grants through the deployment role-provisioning process.
CREATE TABLE IF NOT EXISTS yuki_cloud_consent_grants (
    grant_hash TEXT PRIMARY KEY,
    owner_hash TEXT NOT NULL,
    task_hash TEXT NOT NULL,
    classification TEXT NOT NULL CHECK (classification = 'public'),
    prompt_digest TEXT NOT NULL CHECK (prompt_digest ~ '^[0-9a-f]{64}$'),
    destination_digest TEXT NOT NULL CHECK (destination_digest ~ '^[0-9a-f]{64}$'),
    expires_at TIMESTAMPTZ NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('active', 'consumed', 'revoked')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    consumed_at TIMESTAMPTZ,
    CHECK ((state = 'consumed') = (consumed_at IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS yuki_cloud_consent_owner_idx
    ON yuki_cloud_consent_grants(owner_hash, state, expires_at);
