-- Migration: Add eligible professors per course offering
-- Purpose:
-- - Allow each course offering to define multiple professors who are allowed/eligible to teach it.
-- - HC10 (Professor Mastery) will use this mapping (ignoring professor department).
--
-- Backfill:
-- - For existing offerings that already have a professor_id, add that professor as eligible to avoid immediate violations.

CREATE TABLE IF NOT EXISTS course_offering_professors (
  offering_professor_id INT AUTO_INCREMENT PRIMARY KEY,
  offering_id INT NOT NULL,
  professor_id INT NOT NULL,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (offering_id) REFERENCES course_offerings(offering_id) ON DELETE CASCADE,
  FOREIGN KEY (professor_id) REFERENCES professors(professor_id) ON DELETE RESTRICT,
  UNIQUE KEY unique_offering_professor (offering_id, professor_id),
  INDEX idx_offering (offering_id),
  INDEX idx_professor (professor_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Backfill from existing fixed assignments
INSERT IGNORE INTO course_offering_professors (offering_id, professor_id)
SELECT co.offering_id, co.professor_id
FROM course_offerings co
WHERE co.professor_id IS NOT NULL;
