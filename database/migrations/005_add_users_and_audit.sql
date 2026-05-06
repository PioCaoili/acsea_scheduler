-- Migration 005: Add users table, triggered_by_user_id on solver_runs, audit columns
-- This migration adds multi-user authentication support.

-- ============================================================================
-- USERS TABLE
-- ============================================================================
CREATE TABLE IF NOT EXISTS users (
  user_id INT AUTO_INCREMENT PRIMARY KEY,
  username VARCHAR(50) NOT NULL UNIQUE,
  password_hash VARCHAR(255) NOT NULL,
  display_name VARCHAR(100) NOT NULL,
  role ENUM('admin', 'chair') NOT NULL DEFAULT 'chair',
  department_group VARCHAR(20) NULL COMMENT 'Maps to chairMode: ece-cpe, ce-arch, bio, math. NULL for admins.',
  is_active TINYINT(1) NOT NULL DEFAULT 1,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  INDEX idx_role (role),
  INDEX idx_active (is_active)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- SOLVER_RUNS: add triggered_by_user_id
-- ============================================================================
-- Safe: only adds if column does not exist (MySQL 8+)
SET @col_exists = (
  SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'solver_runs'
    AND COLUMN_NAME = 'triggered_by_user_id'
);
SET @sql = IF(@col_exists = 0,
  'ALTER TABLE solver_runs ADD COLUMN triggered_by_user_id INT NULL AFTER error_message, ADD INDEX idx_triggered_by (triggered_by_user_id)',
  'SELECT 1'
);
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- Add FK if column was just created (ignore if already exists)
-- We skip FK here to avoid errors if users table didn't exist when solver_runs was created.
-- The application layer enforces referential integrity.

-- ============================================================================
-- AUDIT COLUMNS on key tables (nullable, backward-compatible)
-- ============================================================================

-- course_offerings
SET @col_exists = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'course_offerings' AND COLUMN_NAME = 'updated_by_user_id');
SET @sql = IF(@col_exists = 0, 'ALTER TABLE course_offerings ADD COLUMN updated_by_user_id INT NULL', 'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

-- professors
SET @col_exists = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'professors' AND COLUMN_NAME = 'updated_by_user_id');
SET @sql = IF(@col_exists = 0, 'ALTER TABLE professors ADD COLUMN updated_by_user_id INT NULL', 'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

-- courses
SET @col_exists = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'courses' AND COLUMN_NAME = 'updated_by_user_id');
SET @sql = IF(@col_exists = 0, 'ALTER TABLE courses ADD COLUMN updated_by_user_id INT NULL', 'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

-- rooms
SET @col_exists = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'rooms' AND COLUMN_NAME = 'updated_by_user_id');
SET @sql = IF(@col_exists = 0, 'ALTER TABLE rooms ADD COLUMN updated_by_user_id INT NULL', 'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;
