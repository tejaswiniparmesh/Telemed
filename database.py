"""Database layer for TeleMed (SQLite - no server needed).

SQLite ships with Python, so the project runs with zero database setup.
All SQL lives in app.py and uses plain `?` placeholders, so moving to MySQL
later only means changing get_db() here.
"""
import os
import sqlite3

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DB_PATH = os.environ.get("TELEMED_DB", os.path.join(BASE_DIR, "telemed.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    role            TEXT NOT NULL CHECK (role IN ('doctor','patient')),
    name            TEXT NOT NULL,
    email           TEXT NOT NULL UNIQUE,
    password_hash   TEXT NOT NULL,
    phone           TEXT DEFAULT '',
    -- patient fields
    dob             TEXT DEFAULT '',
    gender          TEXT DEFAULT '',
    blood_group     TEXT DEFAULT '',
    address         TEXT DEFAULT '',
    emergency_contact TEXT DEFAULT '',
    -- doctor fields
    specialization  TEXT DEFAULT '',
    license_no      TEXT DEFAULT '',
    experience_years INTEGER DEFAULT 0,
    hospital        TEXT DEFAULT '',
    bio             TEXT DEFAULT '',
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    last_login      TEXT
);

CREATE TABLE IF NOT EXISTS records (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id  INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title       TEXT NOT NULL,
    category    TEXT NOT NULL DEFAULT 'Other',
    description TEXT DEFAULT '',
    file_name   TEXT NOT NULL,
    stored_name TEXT NOT NULL,
    uploaded_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS record_notes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id  INTEGER NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    doctor_id  INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    note       TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- one row per doctor/patient pair; status moves pending -> approved/rejected -> revoked
CREATE TABLE IF NOT EXISTS access_requests (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id   INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    doctor_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    status       TEXT NOT NULL CHECK (status IN ('pending','approved','rejected','revoked')),
    message      TEXT DEFAULT '',
    requested_at TEXT NOT NULL DEFAULT (datetime('now')),
    responded_at TEXT,
    UNIQUE (patient_id, doctor_id)
);

-- patient asks a doctor for a consultation; doctor accepts or declines
CREATE TABLE IF NOT EXISTS appointments (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    doctor_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    reason         TEXT NOT NULL,
    preferred_date TEXT DEFAULT '',
    preferred_time TEXT DEFAULT '',
    mode           TEXT NOT NULL DEFAULT 'video',      -- video / audio / chat
    share_records  INTEGER NOT NULL DEFAULT 0,         -- patient consents to share records if accepted
    status         TEXT NOT NULL DEFAULT 'pending'
                   CHECK (status IN ('pending','accepted','declined','cancelled')),
    doctor_note    TEXT DEFAULT '',
    requested_at   TEXT NOT NULL DEFAULT (datetime('now')),
    responded_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_appt_doc ON appointments (doctor_id, status);
CREATE INDEX IF NOT EXISTS idx_appt_pat ON appointments (patient_id, status);

CREATE TABLE IF NOT EXISTS access_logs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    doctor_id  INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    record_id  INTEGER,
    record_title TEXT,
    action     TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    sender_id   INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    receiver_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL DEFAULT 'text',      -- 'text' or 'call'
    body        TEXT NOT NULL,                     -- text, or JSON for call summaries
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    read_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_msg_pair ON messages (sender_id, receiver_id, id);

CREATE TABLE IF NOT EXISTS calls (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    caller_id   INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    callee_id   INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    type        TEXT NOT NULL CHECK (type IN ('audio','video')),
    status      TEXT NOT NULL DEFAULT 'ringing',   -- ringing/active/ended/declined/cancelled/missed
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    answered_at TEXT,
    ended_at    TEXT,
    caller_seen REAL,
    callee_seen REAL
);

-- WebRTC signalling messages (offer / answer / ICE candidates)
CREATE TABLE IF NOT EXISTS signals (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    call_id  INTEGER NOT NULL REFERENCES calls(id) ON DELETE CASCADE,
    to_user  INTEGER NOT NULL,
    kind     TEXT NOT NULL,
    payload  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sig ON signals (call_id, to_user, id);
"""


def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db():
    conn = get_db()
    conn.executescript(SCHEMA)
    # old versions let doctors send access requests; patients now start the process,
    # so any leftover doctor-initiated pending requests are closed.
    conn.execute("UPDATE access_requests SET status='rejected' WHERE status='pending'")
    conn.commit()
    conn.close()
