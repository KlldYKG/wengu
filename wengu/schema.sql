-- 温故 WenGu SQLite Schema（v1）
-- 设计原则：
--   1. 全部数据保存在本机单个 SQLite 文件中，零网络外发；
--   2. 日期字段一律为 ISO 日期 'YYYY-MM-DD'，时间戳为 UTC ISO 字符串；
--   3. 调度粒度：一张错题卡片对应一条 schedules 记录（共性卡以班级为粒度）。

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS classes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    grade      TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS students (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    class_id   INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    name       TEXT NOT NULL,
    student_no TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE (class_id, student_no)
);

CREATE TABLE IF NOT EXISTS knowledge_points (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    parent_id  INTEGER REFERENCES knowledge_points(id) ON DELETE CASCADE,
    path       TEXT NOT NULL UNIQUE,           -- 层级路径，如 数学/一元一次方程/移项与合并同类项
    sort_order INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS cards (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    class_id        INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    student_id      INTEGER REFERENCES students(id) ON DELETE CASCADE,  -- NULL = 班级共性错题
    stem            TEXT NOT NULL,
    answer          TEXT NOT NULL DEFAULT '',
    analysis        TEXT NOT NULL DEFAULT '',
    cause           TEXT NOT NULL CHECK (cause IN ('knowledge_gap', 'misread', 'calculation', 'expression')),
    difficulty      INTEGER NOT NULL DEFAULT 3 CHECK (difficulty BETWEEN 1 AND 5),
    status          TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
    mastery         INTEGER NOT NULL DEFAULT 0 CHECK (mastery BETWEEN 0 AND 100),
    source_draft_id INTEGER,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_cards_class ON cards(class_id);
CREATE INDEX IF NOT EXISTS idx_cards_student ON cards(student_id);

CREATE TABLE IF NOT EXISTS card_knowledge_points (
    card_id    INTEGER NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    point_id   INTEGER NOT NULL REFERENCES knowledge_points(id) ON DELETE RESTRICT,
    is_primary INTEGER NOT NULL DEFAULT 0 CHECK (is_primary IN (0, 1)),
    PRIMARY KEY (card_id, point_id)
);

CREATE TABLE IF NOT EXISTS ocr_batches (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    class_id      INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    source_image  TEXT NOT NULL,
    sha256        TEXT NOT NULL,
    engine        TEXT NOT NULL,
    segment_count INTEGER NOT NULL DEFAULT 0,
    skew_angle    REAL NOT NULL DEFAULT 0.0,
    created_at    TEXT NOT NULL,
    UNIQUE (sha256, engine)
);

CREATE TABLE IF NOT EXISTS ocr_drafts (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id          INTEGER NOT NULL REFERENCES ocr_batches(id) ON DELETE CASCADE,
    region_index      INTEGER NOT NULL,
    source_image      TEXT NOT NULL,
    crop_path         TEXT NOT NULL,
    bbox              TEXT NOT NULL,            -- JSON [x0, y0, x1, y1]
    ocr_text          TEXT NOT NULL DEFAULT '',
    ocr_confidence    REAL,
    engine            TEXT NOT NULL,
    status            TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'confirmed', 'rejected')),
    created_at        TEXT NOT NULL,
    reviewed_at       TEXT,
    confirmed_card_id INTEGER REFERENCES cards(id) ON DELETE SET NULL,
    UNIQUE (batch_id, region_index)
);

CREATE INDEX IF NOT EXISTS idx_ocr_drafts_status ON ocr_drafts(status);

CREATE TABLE IF NOT EXISTS schedules (
    card_id          INTEGER PRIMARY KEY REFERENCES cards(id) ON DELETE CASCADE,
    ease_factor      REAL NOT NULL,
    interval_days    INTEGER NOT NULL DEFAULT 0,
    repetitions      INTEGER NOT NULL DEFAULT 0,
    lapses           INTEGER NOT NULL DEFAULT 0,
    streak           INTEGER NOT NULL DEFAULT 0,
    due_date         TEXT NOT NULL,
    last_review_date TEXT,
    last_grade       TEXT CHECK (last_grade IN ('correct', 'incorrect')),
    last_quality     INTEGER,
    mastered         INTEGER NOT NULL DEFAULT 0 CHECK (mastered IN (0, 1)),
    total_reviews    INTEGER NOT NULL DEFAULT 0,
    updated_at       TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_schedules_due ON schedules(due_date);

CREATE TABLE IF NOT EXISTS papers (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    class_id       INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    kind           TEXT NOT NULL CHECK (kind IN ('common', 'personal')),
    student_id     INTEGER REFERENCES students(id) ON DELETE SET NULL,
    title          TEXT NOT NULL,
    paper_date     TEXT NOT NULL,
    question_count INTEGER NOT NULL,
    card_ids       TEXT NOT NULL,               -- JSON 数组，按卷面题号顺序
    pdf_path       TEXT NOT NULL,
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS paper_items (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    card_id  INTEGER NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    UNIQUE (paper_id, position)
);

CREATE TABLE IF NOT EXISTS reviews (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    card_id        INTEGER NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    reviewed_on    TEXT NOT NULL,               -- ISO 日期（由教师录入时指定）
    grade          TEXT NOT NULL CHECK (grade IN ('correct', 'incorrect')),
    quality        INTEGER NOT NULL,
    interval_after INTEGER NOT NULL,
    due_after      TEXT NOT NULL,
    ef_after       REAL NOT NULL,
    paper_id       INTEGER REFERENCES papers(id) ON DELETE SET NULL,
    created_at     TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_reviews_card ON reviews(card_id, reviewed_on);
CREATE INDEX IF NOT EXISTS idx_reviews_date ON reviews(reviewed_on);

-- 批量录入提交的批次快照：用于“撤销最近一次批量录入”（旧库打开时由 init_db 自动补建）
CREATE TABLE IF NOT EXISTS review_batches (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    reviewed_on TEXT NOT NULL,
    paper_id    INTEGER REFERENCES papers(id) ON DELETE SET NULL,
    entry_count INTEGER NOT NULL,
    created_at  TEXT NOT NULL,
    undone_at   TEXT,
    snapshot    TEXT NOT NULL                  -- JSON：每张卡的 review_id、复习前状态与提交后状态
);
