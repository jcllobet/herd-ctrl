-- The tasks an agent controls: an agent's load, what it holds, what it loses with access.
CREATE INDEX tasks_by_controller ON tasks(controller) WHERE controller IS NOT NULL;
