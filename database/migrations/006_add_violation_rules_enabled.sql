-- Add enabled flag to violation_rules so constraints can be toggled on/off via UI.

ALTER TABLE violation_rules
  ADD COLUMN enabled TINYINT(1) NOT NULL DEFAULT 1;
