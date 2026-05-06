-- 005_normalize_4unit_courses_to_3plus3.sql
-- Ensures all 4-unit courses follow the policy:
--   4 units => 3 lecture-hours + 3 lab-hours (6 contact-hours/week)
-- This migration is intentionally safe to re-run.

UPDATE courses
SET lecture_hours = 3,
    lab_hours = 3,
    is_lab = 1
WHERE units = 4
  AND (lecture_hours <> 3 OR lab_hours <> 3 OR is_lab <> 1);
