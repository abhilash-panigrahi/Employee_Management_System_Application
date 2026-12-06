"""SQLite storage layer.

Uses modern SQLite features: STRICT tables (3.37+), foreign keys, CHECK constraints,
WAL journaling. If the optional `pysqlite3-binary` package is installed (Linux), it is
used automatically so you can run a newer SQLite than the one bundled with Python.
"""
import os
from contextlib import contextmanager
from datetime import date, timedelta

try:  # newest SQLite if available
    import pysqlite3 as sqlite3  # type: ignore
except ImportError:
    import sqlite3

from .security import hash_password

DB_PATH = os.getenv("ERMS_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "erms.db"))
SQLITE_VERSION = sqlite3.sqlite_version
MIN_SQLITE = (3, 37, 0)  # STRICT tables

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('admin','manager','employee'))
) STRICT;

CREATE TABLE IF NOT EXISTS employees (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
    full_name   TEXT NOT NULL,
    email       TEXT NOT NULL UNIQUE COLLATE NOCASE,
    phone       TEXT,
    department  TEXT,
    designation TEXT,
    manager_id  INTEGER REFERENCES employees(id) ON DELETE SET NULL,
    hire_date   TEXT,
    bio         TEXT
) STRICT;

CREATE TABLE IF NOT EXISTS employee_skills (
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    skill       TEXT NOT NULL COLLATE NOCASE,
    proficiency INTEGER NOT NULL DEFAULT 3 CHECK (proficiency BETWEEN 1 AND 5),
    PRIMARY KEY (employee_id, skill)
) STRICT;

CREATE TABLE IF NOT EXISTS projects (
    id             INTEGER PRIMARY KEY,
    name           TEXT NOT NULL UNIQUE COLLATE NOCASE,
    description    TEXT NOT NULL DEFAULT '',
    start_date     TEXT NOT NULL,
    end_date       TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'Planned'
                   CHECK (status IN ('Planned','Active','On Hold','Completed')),
    progress       INTEGER NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100),
    required_roles TEXT NOT NULL DEFAULT '[]',
    created_by     INTEGER REFERENCES users(id) ON DELETE SET NULL,
    CHECK (end_date >= start_date)
) STRICT;

CREATE TABLE IF NOT EXISTS assignments (
    id             INTEGER PRIMARY KEY,
    project_id     INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    employee_id    INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    role           TEXT NOT NULL,
    allocation_pct INTEGER NOT NULL CHECK (allocation_pct BETWEEN 1 AND 100),
    start_date     TEXT NOT NULL,
    end_date       TEXT NOT NULL,
    UNIQUE (project_id, employee_id),
    CHECK (end_date >= start_date)
) STRICT;

CREATE TABLE IF NOT EXISTS attendance (
    id          INTEGER PRIMARY KEY,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    work_date   TEXT NOT NULL,
    check_in    TEXT NOT NULL,
    check_out   TEXT,
    hours       REAL,
    UNIQUE (employee_id, work_date)
) STRICT;

CREATE TABLE IF NOT EXISTS leaves (
    id             INTEGER PRIMARY KEY,
    employee_id    INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    leave_type     TEXT NOT NULL CHECK (leave_type IN ('Annual','Sick','Casual','Unpaid')),
    start_date     TEXT NOT NULL,
    end_date       TEXT NOT NULL,
    reason         TEXT NOT NULL DEFAULT '',
    status         TEXT NOT NULL DEFAULT 'Pending'
                   CHECK (status IN ('Pending','Approved','Rejected','Cancelled')),
    applied_at     TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    reviewed_by    TEXT,
    review_comment TEXT,
    reviewed_at    TEXT,
    CHECK (end_date >= start_date)
) STRICT;

CREATE TABLE IF NOT EXISTS reviews (
    id          INTEGER PRIMARY KEY,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    period      TEXT NOT NULL,
    rating      INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
    feedback    TEXT NOT NULL DEFAULT '',
    reviewed_by TEXT NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now','localtime'))
) STRICT;

CREATE INDEX IF NOT EXISTS idx_assign_emp   ON assignments(employee_id, end_date);
CREATE INDEX IF NOT EXISTS idx_attend_date  ON attendance(work_date);
CREATE INDEX IF NOT EXISTS idx_leaves_emp   ON leaves(employee_id, status);
CREATE INDEX IF NOT EXISTS idx_reviews_emp  ON reviews(employee_id);
CREATE INDEX IF NOT EXISTS idx_emp_manager  ON employees(manager_id);
"""


def connect():
    if tuple(int(x) for x in SQLITE_VERSION.split(".")[:3]) < MIN_SQLITE:
        raise RuntimeError(f"SQLite {SQLITE_VERSION} is too old; 3.37+ is required (STRICT tables). "
                           "Upgrade Python or `pip install pysqlite3-binary`.")
    # isolation_level=None -> autocommit; multi-statement work uses tx() below.
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


@contextmanager
def tx(conn):
    """Atomic transaction: commits on success, rolls back on any exception."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def init_db():
    conn = connect()
    try:
        conn.executescript(SCHEMA)
        if not conn.execute("SELECT 1 FROM users WHERE role = 'admin'").fetchone():
            username = os.getenv("ERMS_ADMIN_USER", "admin")
            password = os.getenv("ERMS_ADMIN_PASSWORD", "Admin@123")
            conn.execute("INSERT INTO users(username, password_hash, role) VALUES (?,?,'admin')",
                         (username, hash_password(password)))
            print(f"[ERMS] Created admin account '{username}'. Change the password for production use.")
        if os.getenv("ERMS_DEMO", "0") == "1":
            seed_demo(conn)
    finally:
        conn.close()


DEMO_PEOPLE = [
    ("manager1", "Manager@123", "manager", "Maya Rao", "maya@example.com", "Engineering",
     "Engineering Manager", {"Python": 5, "Project Management": 4}),
    ("alice", "Employee@123", "employee", "Alice Kumar", "alice@example.com", "Engineering",
     "Backend Developer", {"Python": 4, "FastAPI": 4, "SQL": 4}),
    ("bob", "Employee@123", "employee", "Bob Singh", "bob@example.com", "Engineering",
     "Frontend Developer", {"Streamlit": 3, "JavaScript": 4, "React": 4}),
    ("carol", "Employee@123", "employee", "Carol Joseph", "carol@example.com", "QA",
     "QA Engineer", {"Testing": 5, "Selenium": 4, "Python": 3}),
]


def seed_demo(conn):
    if conn.execute("SELECT 1 FROM employees LIMIT 1").fetchone():
        return
    manager_emp_id = None
    emp_ids = {}
    with tx(conn):
        for username, pw, role, name, email, dept, desig, skills in DEMO_PEOPLE:
            uid = conn.execute("INSERT INTO users(username,password_hash,role) VALUES (?,?,?)",
                               (username, hash_password(pw), role)).lastrowid
            eid = conn.execute(
                "INSERT INTO employees(user_id,full_name,email,department,designation,manager_id,hire_date)"
                " VALUES (?,?,?,?,?,?,?)",
                (uid, name, email, dept, desig, manager_emp_id, date.today().isoformat())).lastrowid
            manager_emp_id = manager_emp_id or eid
            emp_ids[username] = eid
            conn.executemany("INSERT INTO employee_skills VALUES (?,?,?)",
                             [(eid, s, p) for s, p in skills.items()])
        today = date.today()
        pid = conn.execute(
            "INSERT INTO projects(name,description,start_date,end_date,status,progress,required_roles)"
            " VALUES (?,?,?,?,?,?,?)",
            ("Onboarding Portal", "Internal portal to digitise employee onboarding.",
             today.isoformat(), (today + timedelta(days=90)).isoformat(), "Active", 20,
             '["Backend Developer","Frontend Developer","QA Engineer"]')).lastrowid
        conn.execute("INSERT INTO assignments(project_id,employee_id,role,allocation_pct,start_date,end_date)"
                     " VALUES (?,?,?,?,?,?)",
                     (pid, emp_ids["alice"], "Backend Developer", 60,
                      today.isoformat(), (today + timedelta(days=90)).isoformat()))
    print("[ERMS] Demo data loaded (manager1/Manager@123, alice|bob|carol / Employee@123).")
