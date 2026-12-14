-- Remembers what the seeder has already handled.
CREATE TABLE seed_entries (
    key VARCHAR(300) NOT NULL,
    row_id INTEGER NOT NULL,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (key)
);
