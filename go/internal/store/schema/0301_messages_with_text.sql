-- The messages whose text the hub still keeps, oldest first, for forgetting it.
CREATE INDEX messages_with_text ON messages(sent_ms) WHERE json_extract(body, '$.text') <> '';
