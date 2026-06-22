-- Delos 西部世界乐园运营库 · 结构定义（不含数据）
PRAGMA foreign_keys = ON;

-- 1) 园区
CREATE TABLE parks (
    park_id   INTEGER PRIMARY KEY,
    park_name TEXT NOT NULL,
    theme     TEXT,
    status    TEXT NOT NULL CHECK (status IN ('operational','quarantined','closed')),
    opened_at DATE
);

-- 2) 接待员（机器人）
CREATE TABLE hosts (
    host_id              INTEGER PRIMARY KEY,
    name                 TEXT NOT NULL,
    host_model           TEXT,                  -- Mark I / II / III / IV
    role                 TEXT,
    status               TEXT NOT NULL CHECK (status IN ('active','maintenance','decommissioned','cold_storage')),
    self_awareness_score INTEGER CHECK (self_awareness_score BETWEEN 0 AND 100),  -- 觉醒度
    park_id              INTEGER REFERENCES parks(park_id),
    activated_at         DATE,
    last_maintenance_at  DATE,
    build_cost           REAL
);

-- 3) 游客
CREATE TABLE guests (
    guest_id        INTEGER PRIMARY KEY,
    name            TEXT NOT NULL,
    membership_tier TEXT NOT NULL CHECK (membership_tier IN ('standard','gold','black')),
    home_country    TEXT,
    registered_at   DATE
);

-- 4) 游玩记录
CREATE TABLE visits (
    visit_id    INTEGER PRIMARY KEY,
    guest_id    INTEGER NOT NULL REFERENCES guests(guest_id),
    park_id     INTEGER NOT NULL REFERENCES parks(park_id),
    check_in    DATE,
    check_out   DATE,                            -- NULL = 还在园内
    package     TEXT CHECK (package IN ('day','weekend','week','extended')),
    amount_paid REAL
);

-- 5) 剧情线
CREATE TABLE narratives (
    narrative_id INTEGER PRIMARY KEY,
    title        TEXT NOT NULL,
    park_id      INTEGER REFERENCES parks(park_id),
    author       TEXT,
    difficulty   TEXT CHECK (difficulty IN ('easy','medium','hard','extreme')),
    status       TEXT CHECK (status IN ('live','draft','retired'))
);

-- 6) 接待员↔剧情 分配（多对多）
CREATE TABLE host_assignments (
    assignment_id  INTEGER PRIMARY KEY,
    host_id        INTEGER NOT NULL REFERENCES hosts(host_id),
    narrative_id   INTEGER NOT NULL REFERENCES narratives(narrative_id),
    character_name TEXT,                         -- 在该剧情里扮演的角色名（≠ 本名）
    assigned_at    DATE
);

-- 7) 互动事件
CREATE TABLE interactions (
    interaction_id     INTEGER PRIMARY KEY,
    visit_id           INTEGER NOT NULL REFERENCES visits(visit_id),
    host_id            INTEGER NOT NULL REFERENCES hosts(host_id),
    interaction_type   TEXT CHECK (interaction_type IN ('conversation','combat','romance','quest')),
    satisfaction_score INTEGER,                  -- 1-10，可空
    occurred_at        DATETIME
);

-- 8) 故障/事故
CREATE TABLE incidents (
    incident_id   INTEGER PRIMARY KEY,
    host_id       INTEGER NOT NULL REFERENCES hosts(host_id),
    severity      TEXT CHECK (severity IN ('minor','major','critical')),
    category      TEXT CHECK (category IN ('aberrant_behavior','memory_leak','violence_breach','hardware')),
    reported_at   DATE,
    resolved_at   DATE,                          -- NULL = 未解决
    technician_id INTEGER
);
