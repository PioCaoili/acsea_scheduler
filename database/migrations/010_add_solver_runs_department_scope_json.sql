ALTER TABLE solver_runs
  ADD COLUMN department_scope_json TEXT NULL AFTER department_id;