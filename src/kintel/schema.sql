-- Times are naive UTC text. first_seen is when a row entered the store.

-- Forum topics that are pinned or were active recently. author_username is NULL where Kaggle gives none.
-- Posts from before new_from were already old when the topic entered the store, so no later report holds them.
-- thread_fetched_at is NULL while the thread still has to be read.
CREATE TABLE IF NOT EXISTS topics (
    id                   INTEGER PRIMARY KEY,
    comp                 TEXT NOT NULL,
    title                TEXT,
    author_name          TEXT,
    author_username      TEXT,
    post_date            TEXT,
    last_comment_date    TEXT,
    comment_count        INTEGER,
    is_sticky            INTEGER,
    first_seen           TEXT NOT NULL,
    new_from             TEXT NOT NULL DEFAULT '',
    thread_fetched_at    TEXT,
    thread_comment_count INTEGER
);

-- Messages of the threads read. parent_id is NULL for an opening post and for a top-level comment.
-- extracted is 1 once a model has read the message, even when it held no claim.
CREATE TABLE IF NOT EXISTS messages (
    id              INTEGER PRIMARY KEY,
    topic_id        INTEGER NOT NULL REFERENCES topics(id),
    parent_id       INTEGER,
    author_name     TEXT,
    author_username TEXT,
    post_date       TEXT,
    is_deleted      INTEGER NOT NULL DEFAULT 0,
    markdown        TEXT,
    first_seen      TEXT NOT NULL,
    extracted       INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS messages_topic ON messages(topic_id);

CREATE TABLE IF NOT EXISTS claims (
    id          INTEGER PRIMARY KEY,
    comp        TEXT NOT NULL,
    message_id  INTEGER NOT NULL REFERENCES messages(id),
    author_name TEXT,
    stated_at   TEXT,
    kind        TEXT NOT NULL,
    technique   TEXT,
    effect      TEXT,
    cv          REAL,
    lb          REAL,
    summary     TEXT NOT NULL,
    quote       TEXT NOT NULL
);

-- source_fetched_at is the last pull that worked. code_changed_at is the last pull that found different code.
CREATE TABLE IF NOT EXISTS notebooks (
    ref               TEXT PRIMARY KEY,
    title             TEXT,
    author_name       TEXT,
    author_username   TEXT,
    total_votes       INTEGER,
    last_run_time     TEXT,
    source_fetched_at TEXT,
    source_hash       TEXT,
    code_changed_at   TEXT,
    kernel_id         INTEGER,
    kernel_sources    TEXT,
    dataset_sources   TEXT,
    model_sources     TEXT
);

CREATE TABLE IF NOT EXISTS notebook_comps (
    comp       TEXT NOT NULL,
    ref        TEXT NOT NULL REFERENCES notebooks(ref),
    first_seen TEXT NOT NULL,
    PRIMARY KEY (comp, ref)
);

-- Hash and length of each block of code in a notebook's latest source. The code itself is not stored.
CREATE TABLE IF NOT EXISTS notebook_blocks (
    ref        TEXT NOT NULL REFERENCES notebooks(ref),
    block_hash TEXT NOT NULL,
    n_chars    INTEGER NOT NULL,
    PRIMARY KEY (ref, block_hash)
) WITHOUT ROWID;

-- share is how much of the notebook's code is also in its parent.
CREATE TABLE IF NOT EXISTS notebook_lineage (
    comp       TEXT NOT NULL,
    ref        TEXT NOT NULL,
    parent_ref TEXT,
    share      REAL NOT NULL,
    PRIMARY KEY (comp, ref)
);

-- Kaggle's order by best public score at each listing. best_score is NULL where no score was found. Old listings are
-- deleted.
CREATE TABLE IF NOT EXISTS notebook_score_ranks (
    comp       TEXT NOT NULL,
    listed_at  TEXT NOT NULL,
    rank       INTEGER NOT NULL,
    ref        TEXT NOT NULL,
    best_score REAL,
    PRIMARY KEY (comp, listed_at, rank)
);

-- One row per team and leaderboard download. Old downloads are deleted. rank is Kaggle's own position, and rank 0
-- is a benchmark.
CREATE TABLE IF NOT EXISTS lb_snapshots (
    comp             TEXT NOT NULL,
    snapshot_at      TEXT NOT NULL,
    team_id          INTEGER NOT NULL,
    team_name        TEXT,
    rank             INTEGER,
    score            REAL,
    submission_count INTEGER,
    PRIMARY KEY (comp, snapshot_at, team_id)
) WITHOUT ROWID;

-- Team members in the latest leaderboard download.
CREATE TABLE IF NOT EXISTS team_members (
    comp     TEXT NOT NULL,
    team_id  INTEGER NOT NULL,
    username TEXT NOT NULL,
    PRIMARY KEY (comp, team_id, username)
);

-- One row per finished session, and at most one pending session, whose done_at is NULL.
CREATE TABLE IF NOT EXISTS catchups (
    id      INTEGER PRIMARY KEY,
    comp    TEXT NOT NULL,
    since   TEXT NOT NULL,
    until   TEXT NOT NULL,
    done_at TEXT
);
