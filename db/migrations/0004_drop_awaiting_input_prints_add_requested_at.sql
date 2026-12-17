-- 0004_drop_awaiting_input_prints_add_requested_at.sql
-- Prints no longer use "awaiting_input" (tickets still do). The prints CHECK
-- constraint still allows it; the API rejects it instead of rebuilding the table.
-- requested_at: when the ticket was created in TDX, if the export says.
BEGIN TRANSACTION;

UPDATE prints SET status = 'to_do' WHERE status = 'awaiting_input';
ALTER TABLE tickets ADD COLUMN requested_at TEXT;

COMMIT;
