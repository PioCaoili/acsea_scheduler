-- Migration: Add snapshot columns to generated_schedules
-- Purpose: Preserve historical professor/course data at schedule generation time
-- This prevents old schedules from "changing" when course_offerings are edited.

-- Add snapshot columns (nullable for backward compatibility with existing data)
ALTER TABLE generated_schedules
    ADD COLUMN professor_id_snapshot INT NULL AFTER offering_id,
    ADD COLUMN professor_name_snapshot VARCHAR(200) NULL AFTER professor_id_snapshot,
    ADD COLUMN course_code_snapshot VARCHAR(20) NULL AFTER professor_name_snapshot,
    ADD COLUMN course_name_snapshot VARCHAR(200) NULL AFTER course_code_snapshot,
    ADD COLUMN section_id_snapshot VARCHAR(10) NULL AFTER course_name_snapshot;

-- Add index for querying by snapshot professor
CREATE INDEX idx_professor_snapshot ON generated_schedules(professor_id_snapshot);

-- Backfill existing records with current data (one-time migration)
UPDATE generated_schedules gs
JOIN course_offerings co ON gs.offering_id = co.offering_id
JOIN courses c ON co.course_id = c.course_id
JOIN professors p ON co.professor_id = p.professor_id
SET 
    gs.professor_id_snapshot = co.professor_id,
    gs.professor_name_snapshot = CONCAT(p.last_name, ', ', p.first_name),
    gs.course_code_snapshot = c.course_code,
    gs.course_name_snapshot = c.course_name,
    gs.section_id_snapshot = co.section_id
WHERE gs.professor_id_snapshot IS NULL;

-- Note: For offerings without a professor assigned, handle separately
UPDATE generated_schedules gs
JOIN course_offerings co ON gs.offering_id = co.offering_id
JOIN courses c ON co.course_id = c.course_id
SET 
    gs.course_code_snapshot = c.course_code,
    gs.course_name_snapshot = c.course_name,
    gs.section_id_snapshot = co.section_id
WHERE gs.course_code_snapshot IS NULL;
