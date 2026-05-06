-- Enforce a single Professor row per real person using employee_id.
--
-- IMPORTANT:
-- - This migration will FAIL if there are NULL/blank employee_id values or duplicates.
-- - Fix data first (assign correct employee_id, merge/delete duplicates), then re-run.
--
-- Suggested checks:
--   SELECT employee_id, COUNT(*)
--   FROM professors
--   GROUP BY employee_id
--   HAVING COUNT(*) > 1;
--
--   SELECT COUNT(*)
--   FROM professors
--   WHERE employee_id IS NULL OR TRIM(employee_id) = '';

-- 1) Ensure employee_id is not nullable
ALTER TABLE professors
  MODIFY employee_id VARCHAR(20) NOT NULL;

-- 2) Ensure unique index exists
ALTER TABLE professors
  ADD UNIQUE INDEX uq_professors_employee_id (employee_id);
