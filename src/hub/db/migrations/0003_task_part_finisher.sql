ALTER TABLE task_parts ADD COLUMN finished_by TEXT REFERENCES agents(id);
