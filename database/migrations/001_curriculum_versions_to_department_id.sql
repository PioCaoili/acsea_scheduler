-- Migrates old schema (course_offerings.curriculum_version_id) to new schema
-- (course_offerings.department_id) while preserving data.
-- Safe to re-run: uses information_schema checks.

USE scheduling_system;

-- 1) Add department_id column (nullable for backfill)
SET @col_department_exists := (
  SELECT COUNT(*)
  FROM information_schema.columns
  WHERE table_schema = DATABASE()
    AND table_name = 'course_offerings'
    AND column_name = 'department_id'
);

SET @sql := IF(
  @col_department_exists = 0,
  'ALTER TABLE course_offerings ADD COLUMN department_id VARCHAR(10) NULL AFTER lab_pattern',
  'SELECT 1'
);
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 2) Backfill department_id from curriculum_versions
SET @col_cv_exists := (
  SELECT COUNT(*)
  FROM information_schema.columns
  WHERE table_schema = DATABASE()
    AND table_name = 'course_offerings'
    AND column_name = 'curriculum_version_id'
);

SET @cv_table_exists := (
  SELECT COUNT(*)
  FROM information_schema.tables
  WHERE table_schema = DATABASE()
    AND table_name = 'curriculum_versions'
);

SET @sql := IF(
  @col_cv_exists = 1 AND @cv_table_exists = 1,
  'UPDATE course_offerings co\n   JOIN curriculum_versions cv\n     ON cv.curriculum_version_id = co.curriculum_version_id\n   SET co.department_id = cv.department_id\n WHERE co.department_id IS NULL',
  'SELECT 1'
);
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 3) Enforce NOT NULL on department_id
SET @col_department_exists := (
  SELECT COUNT(*)
  FROM information_schema.columns
  WHERE table_schema = DATABASE()
    AND table_name = 'course_offerings'
    AND column_name = 'department_id'
);

SET @sql := IF(
  @col_department_exists = 0,
  'SELECT 1',
  'ALTER TABLE course_offerings MODIFY COLUMN department_id VARCHAR(10) NOT NULL'
);
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 4) Add index + FK for department_id
SET @idx_department_exists := (
  SELECT COUNT(*)
  FROM information_schema.statistics
  WHERE table_schema = DATABASE()
    AND table_name = 'course_offerings'
    AND index_name = 'idx_department'
);

SET @sql := IF(
  @idx_department_exists = 0,
  'ALTER TABLE course_offerings ADD INDEX idx_department (department_id)',
  'SELECT 1'
);
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

SET @fk_department_exists := (
  SELECT COUNT(*)
  FROM information_schema.key_column_usage
  WHERE table_schema = DATABASE()
    AND table_name = 'course_offerings'
    AND column_name = 'department_id'
    AND referenced_table_name = 'departments'
);

SET @sql := IF(
  @fk_department_exists = 0,
  'ALTER TABLE course_offerings\n     ADD CONSTRAINT fk_course_offerings_department\n     FOREIGN KEY (department_id) REFERENCES departments(department_id)\n     ON DELETE RESTRICT',
  'SELECT 1'
);
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 5) Drop old curriculum_version_id FK, index, and column
SELECT CONSTRAINT_NAME INTO @fk_curriculum
FROM information_schema.key_column_usage
WHERE table_schema = DATABASE()
  AND table_name = 'course_offerings'
  AND column_name = 'curriculum_version_id'
  AND referenced_table_name = 'curriculum_versions'
LIMIT 1;

SET @sql := IF(
  @fk_curriculum IS NULL,
  'SELECT 1',
  CONCAT('ALTER TABLE course_offerings DROP FOREIGN KEY ', @fk_curriculum)
);
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

SET @idx_curriculum_exists := (
  SELECT COUNT(*)
  FROM information_schema.statistics
  WHERE table_schema = DATABASE()
    AND table_name = 'course_offerings'
    AND index_name = 'idx_curriculum'
);

SET @sql := IF(
  @idx_curriculum_exists = 0,
  'SELECT 1',
  'ALTER TABLE course_offerings DROP INDEX idx_curriculum'
);
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

SET @sql := IF(
  @col_cv_exists = 0,
  'SELECT 1',
  'ALTER TABLE course_offerings DROP COLUMN curriculum_version_id'
);
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 6) Drop curriculum_versions table (no longer used)
DROP TABLE IF EXISTS curriculum_versions;
