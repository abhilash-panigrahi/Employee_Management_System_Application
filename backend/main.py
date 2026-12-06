"""Employee Resource Management System - FastAPI backend.

Roles: admin (system administrator, no employee profile), manager (also acts as
project manager), employee. Run:  uvicorn backend.main:app --reload
"""
import csv
import io
import json
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from typing import Annotated, Literal, Optional

import jwt
from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, model_validator

from .database import SQLITE_VERSION, connect, init_db, sqlite3, tx
from .security import create_token, decode_token, hash_password, verify_password


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title="Employee Resource Management System", version="1.0.0", lifespan=lifespan)

# --------------------------------------------------------------------------- #
# Dependencies
# --------------------------------------------------------------------------- #
MANAGERS = ("admin", "manager")
TODAY = "date('now','localtime')"
bearer = HTTPBearer(auto_error=False)


def get_db():
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


DB = Annotated[sqlite3.Connection, Depends(get_db)]


def current_user(db: DB, creds: Annotated[Optional[HTTPAuthorizationCredentials], Depends(bearer)]) -> dict:
    if creds is None:
        raise HTTPException(401, "Not authenticated")
    try:
        uid = int(decode_token(creds.credentials)["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        raise HTTPException(401, "Invalid or expired token")
    row = db.execute(
        "SELECT u.id AS user_id, u.username, u.role, e.id AS employee_id "
        "FROM users u LEFT JOIN employees e ON e.user_id = u.id WHERE u.id = ?", (uid,)).fetchone()
    if not row:
        raise HTTPException(401, "Account no longer exists")
    return dict(row)


def require(*roles: str):
    def checker(user: Annotated[dict, Depends(current_user)]) -> dict:
        if user["role"] not in roles:
            raise HTTPException(403, "You do not have permission to do this")
        return user
    return checker


CurrentUser = Annotated[dict, Depends(current_user)]
Manager = Annotated[dict, Depends(require(*MANAGERS))]
Admin = Annotated[dict, Depends(require("admin"))]


def need_emp(user: dict) -> int:
    if not user["employee_id"]:
        raise HTTPException(400, "This account has no employee profile")
    return user["employee_id"]


def can_access(user: dict, emp_id: int) -> bool:
    return user["role"] in MANAGERS or user["employee_id"] == emp_id


# --------------------------------------------------------------------------- #
# Schemas
# --------------------------------------------------------------------------- #
EMAIL = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
ProjectStatus = Literal["Planned", "Active", "On Hold", "Completed"]


class LoginIn(BaseModel):
    username: str
    password: str


class RegisterIn(BaseModel):
    username: str = Field(min_length=3, max_length=40, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=1, max_length=100)
    email: str = Field(pattern=EMAIL)


class EmployeeCreate(RegisterIn):
    phone: Optional[str] = None
    department: Optional[str] = None
    designation: Optional[str] = None
    manager_id: Optional[int] = None
    hire_date: Optional[date] = None
    role: Literal["manager", "employee"] = "employee"


class EmployeeUpdate(BaseModel):
    full_name: Optional[str] = Field(None, min_length=1, max_length=100)
    email: Optional[str] = Field(None, pattern=EMAIL)
    phone: Optional[str] = None
    bio: Optional[str] = None
    department: Optional[str] = None
    designation: Optional[str] = None
    manager_id: Optional[int] = None
    hire_date: Optional[date] = None
    role: Optional[Literal["manager", "employee"]] = None


SELF_FIELDS = {"full_name", "email", "phone", "bio"}


class SkillIn(BaseModel):
    skill: str = Field(min_length=1, max_length=60)
    proficiency: int = Field(3, ge=1, le=5)


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    start_date: date
    end_date: date
    status: ProjectStatus = "Planned"
    progress: int = Field(0, ge=0, le=100)
    required_roles: list[str] = []

    @model_validator(mode="after")
    def _dates(self):
        if self.end_date < self.start_date:
            raise ValueError("end_date must be on or after start_date")
        return self


class ProjectUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=120)
    description: Optional[str] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    status: Optional[ProjectStatus] = None
    progress: Optional[int] = Field(None, ge=0, le=100)
    required_roles: Optional[list[str]] = None


class AssignIn(BaseModel):
    employee_id: int
    role: str = Field(min_length=1, max_length=80)
    allocation_pct: int = Field(100, ge=1, le=100)
    start_date: Optional[date] = None
    end_date: Optional[date] = None


class LeaveIn(BaseModel):
    leave_type: Literal["Annual", "Sick", "Casual", "Unpaid"]
    start_date: date
    end_date: date
    reason: str = ""

    @model_validator(mode="after")
    def _dates(self):
        if self.end_date < self.start_date:
            raise ValueError("end_date must be on or after start_date")
        return self


class DecisionIn(BaseModel):
    decision: Literal["Approved", "Rejected"]
    comment: str = ""


class ReviewIn(BaseModel):
    employee_id: int
    period: str = Field(min_length=1, max_length=40)
    rating: int = Field(ge=1, le=5)
    feedback: str = ""


# --------------------------------------------------------------------------- #
# Shared helpers / SQL
# --------------------------------------------------------------------------- #
EMP_LIST_SQL = f"""
SELECT e.id, e.user_id, u.username, u.role, e.full_name, e.email, e.phone, e.department,
       e.designation, e.manager_id, m.full_name AS manager_name, e.hire_date, e.bio,
       COALESCE((SELECT SUM(a.allocation_pct) FROM assignments a
                 WHERE a.employee_id = e.id AND a.end_date >= {TODAY}
                   AND (SELECT status FROM projects p WHERE p.id = a.project_id) <> 'Completed'), 0)
           AS allocation_pct,
       EXISTS (SELECT 1 FROM leaves l WHERE l.employee_id = e.id AND l.status = 'Approved'
               AND {TODAY} BETWEEN l.start_date AND l.end_date) AS on_leave_today,
       (SELECT group_concat(s.skill || ' (' || s.proficiency || ')', ', ')
          FROM employee_skills s WHERE s.employee_id = e.id) AS skills_summary
FROM employees e
JOIN users u ON u.id = e.user_id
LEFT JOIN employees m ON m.id = e.manager_id
WHERE 1 = 1"""


def _fmt_emp(row) -> dict:
    d = dict(row)
    d["on_leave_today"] = bool(d["on_leave_today"])
    d["available_pct"] = max(0, 100 - d["allocation_pct"])
    return d


def employee_detail(db, emp_id: int) -> dict:
    row = db.execute(EMP_LIST_SQL + " AND e.id = ?", (emp_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Employee not found")
    d = _fmt_emp(row)
    d["skills"] = [dict(r) for r in db.execute(
        "SELECT skill, proficiency FROM employee_skills WHERE employee_id = ? "
        "ORDER BY skill COLLATE NOCASE", (emp_id,))]
    return d


def search_employees(db, q=None, department=None, skill=None, min_proficiency=1, min_available=0) -> list[dict]:
    sql, params = EMP_LIST_SQL, []
    if q:
        sql += " AND (e.full_name LIKE ? OR e.email LIKE ?)"
        params += [f"%{q}%"] * 2
    if department:
        sql += " AND e.department LIKE ?"
        params.append(f"%{department}%")
    for s in filter(None, (x.strip() for x in (skill or "").split(","))):  # every skill must match
        sql += (" AND EXISTS (SELECT 1 FROM employee_skills s WHERE s.employee_id = e.id"
                " AND s.skill LIKE ? AND s.proficiency >= ?)")
        params += [f"%{s}%", min_proficiency]
    rows = [_fmt_emp(r) for r in db.execute(sql + " ORDER BY e.full_name", params)]
    return [r for r in rows if r["available_pct"] >= min_available]


def ensure_employee(db, emp_id: int) -> None:
    if not db.execute("SELECT 1 FROM employees WHERE id = ?", (emp_id,)).fetchone():
        raise HTTPException(404, f"Employee {emp_id} not found")


def would_create_cycle(db, emp_id: int, new_manager_id: int) -> bool:
    cur = new_manager_id
    while cur is not None:
        if cur == emp_id:
            return True
        r = db.execute("SELECT manager_id FROM employees WHERE id = ?", (cur,)).fetchone()
        cur = r["manager_id"] if r else None
    return False


def create_employee(db, data: dict, role: str) -> int:
    if data.get("manager_id") is not None:
        ensure_employee(db, data["manager_id"])
    try:
        with tx(db):
            uid = db.execute("INSERT INTO users(username, password_hash, role) VALUES (?,?,?)",
                             (data["username"], hash_password(data["password"]), role)).lastrowid
            return db.execute(
                "INSERT INTO employees(user_id, full_name, email, phone, department, designation,"
                " manager_id, hire_date) VALUES (?,?,?,?,?,?,?,?)",
                (uid, data["full_name"], data["email"], data.get("phone"), data.get("department"),
                 data.get("designation"), data.get("manager_id"), data.get("hire_date"))).lastrowid
    except sqlite3.IntegrityError:
        raise HTTPException(409, "Username or email is already in use")


def date_range(start: Optional[date], end: Optional[date]) -> tuple[str, str]:
    return ((start or date.today() - timedelta(days=30)).isoformat(), (end or date.today()).isoformat())


def respond(rows: list[dict], fmt: str, name: str):
    if fmt == "csv":
        buf = io.StringIO()
        if rows:
            writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        return Response(buf.getvalue(), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})
    return rows


# --------------------------------------------------------------------------- #
# Health & auth (stories 1, 2)
# --------------------------------------------------------------------------- #
@app.get("/health")
def health():
    return {"status": "ok", "sqlite_version": SQLITE_VERSION}


@app.post("/auth/register", status_code=201)
def register(body: RegisterIn, db: DB):
    """Story 1: employee self-registration (always creates the 'employee' role)."""
    emp_id = create_employee(db, body.model_dump(), "employee")
    return {"employee_id": emp_id, "message": "Registration successful. You can now sign in."}


@app.post("/auth/login")
def login(body: LoginIn, db: DB):
    """Stories 1 & 2: employee / manager / admin login."""
    row = db.execute(
        "SELECT u.id, u.username, u.role, u.password_hash, e.id AS employee_id "
        "FROM users u LEFT JOIN employees e ON e.user_id = u.id WHERE u.username = ?",
        (body.username,)).fetchone()
    if not row or not verify_password(body.password, row["password_hash"]):
        raise HTTPException(401, "Invalid username or password")
    return {"access_token": create_token(row["id"], row["role"]), "token_type": "bearer",
            "role": row["role"], "username": row["username"], "employee_id": row["employee_id"]}


@app.get("/me")
def me(db: DB, user: CurrentUser):
    out = {k: user[k] for k in ("user_id", "username", "role", "employee_id")}
    if user["employee_id"]:
        out.update(employee_detail(db, user["employee_id"]))
    return out


# --------------------------------------------------------------------------- #
# Employees (stories 3, 4, 5, 9, 16)
# --------------------------------------------------------------------------- #
@app.get("/employees")
def list_employees(db: DB, user: Manager, q: Optional[str] = None, department: Optional[str] = None,
                   skill: Optional[str] = Query(None, description="comma-separated; all must match"),
                   min_proficiency: int = Query(1, ge=1, le=5), min_available: int = Query(0, ge=0, le=100)):
    return search_employees(db, q, department, skill, min_proficiency, min_available)


@app.post("/employees", status_code=201)
def add_employee(body: EmployeeCreate, db: DB, user: Admin):
    data = body.model_dump(mode="json")
    return employee_detail(db, create_employee(db, data, data["role"]))


@app.get("/employees/{emp_id}")
def get_employee(emp_id: int, db: DB, user: CurrentUser):
    if not can_access(user, emp_id):
        raise HTTPException(403, "You can only view your own profile")
    return employee_detail(db, emp_id)


@app.put("/employees/{emp_id}")
def update_employee(emp_id: int, body: EmployeeUpdate, db: DB, user: CurrentUser):
    is_admin = user["role"] == "admin"
    if not is_admin and user["employee_id"] != emp_id:
        raise HTTPException(403, "You can only edit your own profile")
    ensure_employee(db, emp_id)
    data = body.model_dump(mode="json", exclude_unset=True)
    if not is_admin and (extra := set(data) - SELF_FIELDS):
        raise HTTPException(403, f"Only an admin can change: {', '.join(sorted(extra))}")
    role = data.pop("role", None)
    if data.get("manager_id") is not None:
        ensure_employee(db, data["manager_id"])
        if would_create_cycle(db, emp_id, data["manager_id"]):
            raise HTTPException(400, "That reporting line would create a loop")
    try:
        with tx(db):
            if data:  # keys come from the Pydantic model, never from user-supplied names
                db.execute(f"UPDATE employees SET {', '.join(f'{k} = ?' for k in data)} WHERE id = ?",
                           [*data.values(), emp_id])
            if role:
                db.execute("UPDATE users SET role = ? WHERE id = (SELECT user_id FROM employees WHERE id = ?)",
                           (role, emp_id))
    except sqlite3.IntegrityError:
        raise HTTPException(409, "That email is already in use")
    return employee_detail(db, emp_id)


@app.put("/employees/{emp_id}/skills")
def set_skills(emp_id: int, skills: list[SkillIn], db: DB, user: CurrentUser):
    if user["role"] != "admin" and user["employee_id"] != emp_id:
        raise HTTPException(403, "You can only edit your own skills")
    ensure_employee(db, emp_id)
    unique = {s.skill.strip().lower(): (s.skill.strip(), s.proficiency) for s in skills if s.skill.strip()}
    with tx(db):
        db.execute("DELETE FROM employee_skills WHERE employee_id = ?", (emp_id,))
        db.executemany("INSERT INTO employee_skills(employee_id, skill, proficiency) VALUES (?,?,?)",
                       [(emp_id, n, p) for n, p in unique.values()])
    return employee_detail(db, emp_id)["skills"]


@app.delete("/employees/{emp_id}")
def delete_employee(emp_id: int, db: DB, user: Admin):
    ensure_employee(db, emp_id)
    with tx(db):  # deleting the user cascades to the employee and all their records
        db.execute("DELETE FROM users WHERE id = (SELECT user_id FROM employees WHERE id = ?)", (emp_id,))
    return {"deleted": emp_id}


# --------------------------------------------------------------------------- #
# Team structure (story 14)
# --------------------------------------------------------------------------- #
@app.get("/team/hierarchy")
def hierarchy(db: DB, user: CurrentUser):
    return [dict(r) for r in db.execute(
        "SELECT id, full_name, designation, department, manager_id FROM employees ORDER BY full_name")]


@app.get("/team/me")
def my_team(db: DB, user: CurrentUser):
    eid = need_emp(user)
    cols = "id, full_name, designation, department, email"
    mgr_id = db.execute("SELECT manager_id FROM employees WHERE id = ?", (eid,)).fetchone()["manager_id"]
    manager = db.execute(f"SELECT {cols} FROM employees WHERE id = ?", (mgr_id,)).fetchone() if mgr_id else None
    peers = db.execute(f"SELECT {cols} FROM employees WHERE manager_id = ? AND id <> ?",
                       (mgr_id, eid)).fetchall() if mgr_id else []
    reports = db.execute(f"SELECT {cols} FROM employees WHERE manager_id = ?", (eid,)).fetchall()
    return {"manager": dict(manager) if manager else None,
            "peers": [dict(r) for r in peers], "direct_reports": [dict(r) for r in reports]}


# --------------------------------------------------------------------------- #
# Projects & assignments (stories 6, 7, 8, 15)
# --------------------------------------------------------------------------- #
def _project(row) -> dict:
    d = dict(row)
    d["required_roles"] = json.loads(d["required_roles"])
    return d


def get_project(db, pid: int) -> dict:
    row = db.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone()
    if not row:
        raise HTTPException(404, "Project not found")
    return _project(row)


@app.post("/projects", status_code=201)
def create_project(body: ProjectIn, db: DB, user: Manager):
    progress = 100 if body.status == "Completed" else body.progress
    try:
        pid = db.execute(
            "INSERT INTO projects(name, description, start_date, end_date, status, progress,"
            " required_roles, created_by) VALUES (?,?,?,?,?,?,?,?)",
            (body.name, body.description, body.start_date.isoformat(), body.end_date.isoformat(),
             body.status, progress, json.dumps([r.strip() for r in body.required_roles if r.strip()]),
             user["user_id"])).lastrowid
    except sqlite3.IntegrityError:
        raise HTTPException(409, "A project with that name already exists")
    return get_project(db, pid)


@app.get("/projects")
def list_projects(db: DB, user: CurrentUser):
    team_size = "(SELECT COUNT(*) FROM assignments x WHERE x.project_id = p.id) AS team_size"
    if user["role"] in MANAGERS:
        rows = db.execute(f"SELECT p.*, {team_size} FROM projects p ORDER BY p.start_date DESC").fetchall()
    else:
        rows = db.execute(
            f"SELECT p.*, a.role AS my_role, a.allocation_pct AS my_allocation, {team_size} "
            "FROM projects p JOIN assignments a ON a.project_id = p.id AND a.employee_id = ? "
            "ORDER BY p.start_date DESC", (need_emp(user),)).fetchall()
    return [_project(r) for r in rows]


@app.get("/projects/{pid}")
def project_detail(pid: int, db: DB, user: CurrentUser):
    p = get_project(db, pid)
    if user["role"] not in MANAGERS:
        mine = db.execute("SELECT 1 FROM assignments WHERE project_id = ? AND employee_id = ?",
                          (pid, need_emp(user))).fetchone()
        if not mine:
            raise HTTPException(403, "You are not assigned to this project")
    p["team"] = [dict(r) for r in db.execute(
        "SELECT a.employee_id, e.full_name, e.designation, a.role, a.allocation_pct, a.start_date, a.end_date "
        "FROM assignments a JOIN employees e ON e.id = a.employee_id WHERE a.project_id = ? "
        "ORDER BY e.full_name", (pid,))]
    return p


@app.put("/projects/{pid}")
def update_project(pid: int, body: ProjectUpdate, db: DB, user: Manager):
    current = get_project(db, pid)
    data = body.model_dump(mode="json", exclude_unset=True)
    merged = {**current, **data}
    if merged["end_date"] < merged["start_date"]:
        raise HTTPException(400, "end_date must be on or after start_date")
    if merged["status"] == "Completed":
        data["progress"] = 100
    if "required_roles" in data:
        data["required_roles"] = json.dumps([r.strip() for r in data["required_roles"] if r.strip()])
    if data:
        try:
            db.execute(f"UPDATE projects SET {', '.join(f'{k} = ?' for k in data)} WHERE id = ?",
                       [*data.values(), pid])
        except sqlite3.IntegrityError:
            raise HTTPException(409, "A project with that name already exists")
    return get_project(db, pid)


@app.delete("/projects/{pid}")
def delete_project(pid: int, db: DB, user: Admin):
    get_project(db, pid)
    db.execute("DELETE FROM projects WHERE id = ?", (pid,))
    return {"deleted": pid}


@app.post("/projects/{pid}/assignments", status_code=201)
def assign_employee(pid: int, body: AssignIn, db: DB, user: Manager):
    p = get_project(db, pid)
    if p["status"] == "Completed":
        raise HTTPException(409, "Cannot staff a completed project")
    ensure_employee(db, body.employee_id)
    start = (body.start_date or date.fromisoformat(p["start_date"])).isoformat()
    end = (body.end_date or date.fromisoformat(p["end_date"])).isoformat()
    if end < start:
        raise HTTPException(400, "end_date must be on or after start_date")
    with tx(db):
        used = db.execute(
            "SELECT COALESCE(SUM(a.allocation_pct), 0) FROM assignments a JOIN projects p ON p.id = a.project_id "
            "WHERE a.employee_id = ? AND p.status <> 'Completed' AND a.start_date <= ? AND a.end_date >= ?",
            (body.employee_id, end, start)).fetchone()[0]
        if used + body.allocation_pct > 100:
            raise HTTPException(409, f"Employee has only {100 - used}% availability in that period")
        try:
            db.execute("INSERT INTO assignments(project_id, employee_id, role, allocation_pct, start_date, end_date)"
                       " VALUES (?,?,?,?,?,?)", (pid, body.employee_id, body.role, body.allocation_pct, start, end))
        except sqlite3.IntegrityError:
            raise HTTPException(409, "Employee is already assigned to this project")
    return project_detail(pid, db, user)


@app.delete("/projects/{pid}/assignments/{emp_id}")
def unassign_employee(pid: int, emp_id: int, db: DB, user: Manager):
    cur = db.execute("DELETE FROM assignments WHERE project_id = ? AND employee_id = ?", (pid, emp_id))
    if cur.rowcount == 0:
        raise HTTPException(404, "Assignment not found")
    return {"removed": emp_id}


# --------------------------------------------------------------------------- #
# Attendance (story 10)
# --------------------------------------------------------------------------- #
def attendance_rows(db, emp_id, start: str, end: str) -> list[dict]:
    return [dict(r) for r in db.execute(
        "SELECT a.id, a.employee_id, e.full_name, a.work_date, a.check_in, a.check_out, a.hours "
        "FROM attendance a JOIN employees e ON e.id = a.employee_id "
        "WHERE (? IS NULL OR a.employee_id = ?) AND a.work_date BETWEEN ? AND ? "
        "ORDER BY a.work_date DESC, e.full_name", (emp_id, emp_id, start, end))]


@app.post("/attendance/check-in", status_code=201)
def check_in(db: DB, user: CurrentUser):
    eid, now = need_emp(user), datetime.now().replace(microsecond=0)
    try:
        db.execute("INSERT INTO attendance(employee_id, work_date, check_in) VALUES (?,?,?)",
                   (eid, now.date().isoformat(), now.isoformat(sep=" ")))
    except sqlite3.IntegrityError:
        raise HTTPException(409, "You have already checked in today")
    return {"work_date": now.date().isoformat(), "check_in": now.isoformat(sep=" ")}


@app.post("/attendance/check-out")
def check_out(db: DB, user: CurrentUser):
    eid, now = need_emp(user), datetime.now().replace(microsecond=0)
    row = db.execute("SELECT * FROM attendance WHERE employee_id = ? AND work_date = ?",
                     (eid, now.date().isoformat())).fetchone()
    if not row:
        raise HTTPException(409, "Check in first")
    if row["check_out"]:
        raise HTTPException(409, "You have already checked out today")
    hours = round((now - datetime.fromisoformat(row["check_in"])).total_seconds() / 3600, 2)
    db.execute("UPDATE attendance SET check_out = ?, hours = ? WHERE id = ?",
               (now.isoformat(sep=" "), hours, row["id"]))
    return {"work_date": row["work_date"], "check_out": now.isoformat(sep=" "), "hours": hours}


@app.get("/attendance/me")
def my_attendance(db: DB, user: CurrentUser, start: Optional[date] = None, end: Optional[date] = None):
    return attendance_rows(db, need_emp(user), *date_range(start, end))


@app.get("/attendance")
def all_attendance(db: DB, user: Manager, employee_id: Optional[int] = None,
                   start: Optional[date] = None, end: Optional[date] = None):
    return attendance_rows(db, employee_id, *date_range(start, end))


# --------------------------------------------------------------------------- #
# Leave (stories 11, 12)
# --------------------------------------------------------------------------- #
LEAVE_SQL = """
SELECT l.id, l.employee_id, e.full_name, l.leave_type, l.start_date, l.end_date,
       CAST(julianday(l.end_date) - julianday(l.start_date) + 1 AS INTEGER) AS days,
       l.reason, l.status, l.applied_at, l.reviewed_by, l.review_comment, l.reviewed_at
FROM leaves l JOIN employees e ON e.id = l.employee_id WHERE 1 = 1"""


@app.post("/leaves", status_code=201)
def apply_leave(body: LeaveIn, db: DB, user: CurrentUser):
    eid = need_emp(user)
    with tx(db):
        clash = db.execute("SELECT 1 FROM leaves WHERE employee_id = ? AND status IN ('Pending','Approved')"
                           " AND start_date <= ? AND end_date >= ?",
                           (eid, body.end_date.isoformat(), body.start_date.isoformat())).fetchone()
        if clash:
            raise HTTPException(409, "You already have a pending/approved leave overlapping these dates")
        lid = db.execute("INSERT INTO leaves(employee_id, leave_type, start_date, end_date, reason)"
                         " VALUES (?,?,?,?,?)", (eid, body.leave_type, body.start_date.isoformat(),
                                                 body.end_date.isoformat(), body.reason)).lastrowid
    return dict(db.execute(LEAVE_SQL + " AND l.id = ?", (lid,)).fetchone())


@app.get("/leaves/me")
def my_leaves(db: DB, user: CurrentUser):
    return [dict(r) for r in db.execute(LEAVE_SQL + " AND l.employee_id = ? ORDER BY l.start_date DESC",
                                        (need_emp(user),))]


@app.get("/leaves")
def list_leaves(db: DB, user: Manager, status: Optional[Literal["Pending", "Approved", "Rejected", "Cancelled"]] = None):
    """Approval queue. Your own requests are excluded - someone else must review them."""
    sql, params = LEAVE_SQL + " AND l.employee_id <> ?", [user["employee_id"] or -1]
    if status:
        sql += " AND l.status = ?"
        params.append(status)
    return [dict(r) for r in db.execute(sql + " ORDER BY l.start_date", params)]


@app.post("/leaves/{lid}/decision")
def decide_leave(lid: int, body: DecisionIn, db: DB, user: Manager):
    row = db.execute("SELECT employee_id, status FROM leaves WHERE id = ?", (lid,)).fetchone()
    if not row:
        raise HTTPException(404, "Leave request not found")
    if row["employee_id"] == user["employee_id"]:
        raise HTTPException(403, "You cannot review your own leave request")
    if row["status"] != "Pending":
        raise HTTPException(409, f"Request is already {row['status']}")
    db.execute("UPDATE leaves SET status = ?, reviewed_by = ?, review_comment = ?,"
               " reviewed_at = datetime('now','localtime') WHERE id = ? AND status = 'Pending'",
               (body.decision, user["username"], body.comment, lid))
    return dict(db.execute(LEAVE_SQL + " AND l.id = ?", (lid,)).fetchone())


@app.delete("/leaves/{lid}")
def cancel_leave(lid: int, db: DB, user: CurrentUser):
    cur = db.execute("UPDATE leaves SET status = 'Cancelled' WHERE id = ? AND employee_id = ? AND status = 'Pending'",
                     (lid, need_emp(user)))
    if cur.rowcount == 0:
        raise HTTPException(404, "No pending leave request with that id")
    return {"cancelled": lid}


# --------------------------------------------------------------------------- #
# Performance reviews (story 13)
# --------------------------------------------------------------------------- #
@app.post("/reviews", status_code=201)
def add_review(body: ReviewIn, db: DB, user: Manager):
    ensure_employee(db, body.employee_id)
    if body.employee_id == user["employee_id"]:
        raise HTTPException(403, "You cannot review yourself")
    rid = db.execute("INSERT INTO reviews(employee_id, period, rating, feedback, reviewed_by) VALUES (?,?,?,?,?)",
                     (body.employee_id, body.period, body.rating, body.feedback, user["username"])).lastrowid
    return dict(db.execute("SELECT * FROM reviews WHERE id = ?", (rid,)).fetchone())


@app.get("/reviews/employee/{emp_id}")
def employee_reviews(emp_id: int, db: DB, user: CurrentUser):
    if not can_access(user, emp_id):
        raise HTTPException(403, "You can only view your own reviews")
    return [dict(r) for r in db.execute("SELECT * FROM reviews WHERE employee_id = ? ORDER BY created_at DESC, id DESC",
                                        (emp_id,))]


# --------------------------------------------------------------------------- #
# Availability dashboard (story 18)
# --------------------------------------------------------------------------- #
@app.get("/dashboard/availability")
def availability(db: DB, user: Manager):
    rows = sorted(search_employees(db), key=lambda r: (-r["available_pct"], r["full_name"]))
    summary = {
        "total": len(rows),
        "fully_available": sum(r["available_pct"] == 100 for r in rows),
        "partially_available": sum(0 < r["available_pct"] < 100 for r in rows),
        "fully_allocated": sum(r["available_pct"] == 0 for r in rows),
        "on_leave_today": sum(r["on_leave_today"] for r in rows),
    }
    return {"summary": summary, "employees": rows}


# --------------------------------------------------------------------------- #
# Reports (story 17) - add ?format=csv to download
# --------------------------------------------------------------------------- #
@app.get("/reports/attendance")
def report_attendance(db: DB, user: Admin, start: Optional[date] = None, end: Optional[date] = None,
                      format: Literal["json", "csv"] = "json"):
    s, e = date_range(start, end)
    rows = [dict(r) for r in db.execute(
        "SELECT e.id AS employee_id, e.full_name, e.department, COUNT(a.id) AS days_present,"
        " ROUND(COALESCE(SUM(a.hours), 0), 2) AS total_hours,"
        " ROUND(COALESCE(AVG(a.hours), 0), 2) AS avg_hours_per_day "
        "FROM employees e LEFT JOIN attendance a ON a.employee_id = e.id AND a.work_date BETWEEN ? AND ? "
        "GROUP BY e.id ORDER BY e.full_name", (s, e))]
    return respond(rows, format, "attendance_report")


@app.get("/reports/leaves")
def report_leaves(db: DB, user: Admin, start: Optional[date] = None, end: Optional[date] = None,
                  format: Literal["json", "csv"] = "json"):
    s, e = date_range(start, end)
    rows = [dict(r) for r in db.execute(
        LEAVE_SQL + " AND l.start_date <= ? AND l.end_date >= ? ORDER BY l.start_date", (e, s))]
    return respond(rows, format, "leave_report")


@app.get("/reports/allocations")
def report_allocations(db: DB, user: Admin, start: Optional[date] = None, end: Optional[date] = None,
                       format: Literal["json", "csv"] = "json"):
    s, e = date_range(start, end)
    rows = [dict(r) for r in db.execute(
        "SELECT e.full_name AS employee, e.department, p.name AS project, p.status AS project_status,"
        " a.role, a.allocation_pct, a.start_date, a.end_date "
        "FROM assignments a JOIN employees e ON e.id = a.employee_id JOIN projects p ON p.id = a.project_id "
        "WHERE a.start_date <= ? AND a.end_date >= ? ORDER BY e.full_name, p.name", (e, s))]
    return respond(rows, format, "allocation_report")
