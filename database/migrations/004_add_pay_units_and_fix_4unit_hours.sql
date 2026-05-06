-- 004_add_pay_units_and_fix_4unit_hours.sql
-- Adds courses.pay_units and normalizes 4-unit courses to 3h lecture + 3h lab.

ALTER TABLE courses
  ADD COLUMN IF NOT EXISTS pay_units INT NULL;

-- Backfill pay_units when missing.
UPDATE courses
SET pay_units = units
WHERE pay_units IS NULL;

-- Policy: 4-unit courses meet 6 contact-hours/week.
-- Represented as 3 lecture-hours + 3 lab-hours.
UPDATE courses
SET lecture_hours = 3,
    lab_hours = 3,
    is_lab = 1
WHERE units = 4;
