-- WI-6U13J-A follow-up: preserve legacy rows, require trusted ownership for new tasks.
-- Migration 0010's default would otherwise let new rows become permanently
-- legacy_unassigned under the immutable-ownership trigger.
ALTER TABLE workflow_runs
    ALTER COLUMN ownership_status DROP DEFAULT;

CREATE OR REPLACE FUNCTION yuki_require_owned_workflow_task_on_insert()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.ownership_status IS DISTINCT FROM 'owned'
       OR NEW.tenant_id IS NULL OR length(btrim(NEW.tenant_id)) = 0
       OR NEW.owner_principal_id IS NULL OR length(btrim(NEW.owner_principal_id)) = 0 THEN
        RAISE EXCEPTION 'new_workflow_task_requires_trusted_ownership'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER workflow_task_requires_ownership_on_insert
BEFORE INSERT ON workflow_runs
FOR EACH ROW EXECUTE FUNCTION yuki_require_owned_workflow_task_on_insert();
