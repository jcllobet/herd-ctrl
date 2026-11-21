CREATE TABLE board_links (
    part TEXT PRIMARY KEY REFERENCES task_parts(id),
    board_task INTEGER NOT NULL UNIQUE,
    claim TEXT
);

CREATE TABLE board_cursor (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    event TEXT NOT NULL
);
