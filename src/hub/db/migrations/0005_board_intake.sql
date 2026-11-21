CREATE TABLE board_intake (
    board_task INTEGER PRIMARY KEY,
    part TEXT REFERENCES task_parts(id)
);

CREATE TABLE board_handovers (
    decision TEXT PRIMARY KEY REFERENCES decisions(id),
    part TEXT NOT NULL REFERENCES task_parts(id),
    giver TEXT NOT NULL,
    taker TEXT NOT NULL,
    why TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'asked'
);
