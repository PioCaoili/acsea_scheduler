-- Migration: Make course_offerings.course_id cascade on course delete
-- Purpose: When a course is deleted, delete dependent course_offerings automatically.
--
-- Notes (MySQL/InnoDB):
-- - Dropping a foreign key requires knowing its constraint name.
-- - This migration discovers the FK name from information_schema and recreates it.

SET @fk_name := (
  SELECT kcu.CONSTRAINT_NAME
  FROM information_schema.KEY_COLUMN_USAGE kcu
  WHERE kcu.TABLE_SCHEMA = DATABASE()
    AND kcu.TABLE_NAME = 'course_offerings'
    AND kcu.COLUMN_NAME = 'course_id'
    AND kcu.REFERENCED_TABLE_NAME = 'courses'
  LIMIT 1
);

-- Drop the existing FK if present
SET @drop_sql := IF(
  @fk_name IS NULL,
  'SELECT 1',
  CONCAT('ALTER TABLE course_offerings DROP FOREIGN KEY ', @fk_name)
);
PREPARE stmt FROM @drop_sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- Re-add with CASCADE
ALTER TABLE course_offerings
  ADD CONSTRAINT fk_course_offerings_course_id
  FOREIGN KEY (course_id) REFERENCES courses(course_id)
  ON DELETE CASCADE;
