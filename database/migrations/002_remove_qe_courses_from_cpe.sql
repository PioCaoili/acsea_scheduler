-- Cleanup: remove ECE-specific QE* courses from the CPE department mapping.
-- This does NOT delete courses or offerings; it only fixes cross-listing in course_departments.

USE scheduling_system;

-- Ensure QE* courses are not mapped to CPE.
DELETE cd
FROM course_departments cd
JOIN courses c ON c.course_id = cd.course_id
WHERE cd.department_id = 'CPE'
  AND c.course_code LIKE 'QE%';

-- Ensure the remaining ECE mapping for QE* courses is marked primary.
UPDATE course_departments cd
JOIN courses c ON c.course_id = cd.course_id
SET cd.is_primary = 1
WHERE cd.department_id = 'ECE'
  AND c.course_code LIKE 'QE%';
