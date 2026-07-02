-- 0003_add_ticket_data_to_tickets.sql
BEGIN TRANSACTION;

ALTER TABLE tickets ADD COLUMN responsible TEXT DEFAULT '';
ALTER TABLE tickets ADD COLUMN description TEXT DEFAULT '';
ALTER TABLE tickets ADD COLUMN filament TEXT DEFAULT '';
ALTER TABLE tickets ADD COLUMN infill_density TEXT DEFAULT '';
ALTER TABLE tickets ADD COLUMN infill_pattern TEXT DEFAULT '';
ALTER TABLE tickets ADD COLUMN layer_height TEXT DEFAULT '';
ALTER TABLE tickets ADD COLUMN top_and_bottom_fill_pattern TEXT DEFAULT '';

COMMIT;
