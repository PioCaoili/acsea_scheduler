ALTER TABLE solver_runs
  ADD COLUMN department_id VARCHAR(10) NULL AFTER semester;

ALTER TABLE solver_runs
  ADD CONSTRAINT fk_solver_runs_department
  FOREIGN KEY (department_id) REFERENCES departments(department_id)
  ON DELETE SET NULL;

CREATE INDEX idx_solver_run_department ON solver_runs (department_id);