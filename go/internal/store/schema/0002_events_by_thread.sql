-- One thread's events (a task's last claim, a message whose text is forgotten) by thread, not by scanning the log.
CREATE INDEX events_by_thread ON events(thread, id) WHERE thread IS NOT NULL;
