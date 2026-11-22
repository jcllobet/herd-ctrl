CREATE TABLE network_version (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    version INTEGER NOT NULL
);
INSERT INTO network_version(id, version) VALUES (1, 0);

CREATE TRIGGER members_inserted AFTER INSERT ON members BEGIN UPDATE network_version SET version = version + 1; END;
CREATE TRIGGER members_updated AFTER UPDATE ON members BEGIN UPDATE network_version SET version = version + 1; END;
CREATE TRIGGER members_deleted AFTER DELETE ON members BEGIN UPDATE network_version SET version = version + 1; END;
CREATE TRIGGER member_repos_inserted AFTER INSERT ON member_repos BEGIN UPDATE network_version SET version = version + 1; END;
CREATE TRIGGER member_repos_updated AFTER UPDATE ON member_repos BEGIN UPDATE network_version SET version = version + 1; END;
CREATE TRIGGER member_repos_deleted AFTER DELETE ON member_repos BEGIN UPDATE network_version SET version = version + 1; END;
