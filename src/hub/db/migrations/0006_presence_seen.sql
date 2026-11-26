ALTER TABLE agents ADD COLUMN seen_ms INTEGER;
UPDATE agents SET seen_ms = presence_ms;
