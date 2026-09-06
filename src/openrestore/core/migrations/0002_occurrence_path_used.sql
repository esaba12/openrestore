-- docs/10-reliability.md "Audit trail": every occurrence needs the fallback
-- path actually used, so "did it actually fire, and how" is answerable.
-- Nullable (and defaulted for existing rows) since occurrences created
-- before this migration, and 'missed'/'skipped' outcomes, never had a path.

ALTER TABLE occurrences ADD COLUMN path_used TEXT;
