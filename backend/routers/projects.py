"""M3 - Projects, assignments and availability dashboard (stories 6, 7, 8, 15, 18)."""
import json
from datetime import date
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, model_validator

from backend.database import sqlite3, tx
from backend.deps import DB, MANAGERS, Admin, CurrentUser, Manager, need_emp   # from M1
from backend.services import search_employees                                  # from M2

router = APIRouter(tags=["projects"])

ProjectStatus = Literal["Planned", "Active", "On Hold", "Completed"]


# ----------------------------- request models ----------------------------- #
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


# -------------------------------- helpers --------------------------------- #
def _project(row) -> dict:
    d = dict(row)
    d["required_roles"] = json.loads(d["required_roles"])
    return d


def get_project(db, pid: int) -> dict:
    row = db.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone()
    if not row:
        raise HTTPException(404, "Project not found")
    return _project(row)


def ensure_employee(db, emp_id: int) -> None:
    if not db.execute("SELECT 1 FROM employees WHERE id = ?", (emp_id,)).fetchone():
        raise HTTPException(404, f"Employee {emp_id} not found")


# --------------------------- projects (6, 7, 15) --------------------------- #
@router.post("/projects", status_code=201)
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


@router.get("/projects")
def list_projects(db: DB, user: CurrentUser, status: Optional[ProjectStatus] = None,
                  mine: bool = False):
    """Employees always get only their own projects (R8).
    Managers/admin get all, or only theirs with ?mine=true. Optional ?status= filter."""
    team_size = "(SELECT COUNT(*) FROM assignments x WHERE x.project_id = p.id) AS team_size"
    sql = (f"SELECT p.*, a.role AS my_role, a.allocation_pct AS my_allocation, {team_size} "
           "FROM projects p LEFT JOIN assignments a ON a.project_id = p.id AND a.employee_id = ?")
    params: list = [user["employee_id"] or -1]
    where = []
    if user["role"] not in MANAGERS or mine:
        where.append("a.employee_id IS NOT NULL")
    if status:
        where.append("p.status = ?")
        params.append(status)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY p.start_date DESC, p.id DESC"
    return [_project(r) for r in db.execute(sql, params).fetchall()]


@router.get("/projects/{pid}")
def project_detail(pid: int, db: DB, user: CurrentUser):
    p = get_project(db, pid)
    if user["role"] not in MANAGERS:                                   # R8
        mine = db.execute("SELECT 1 FROM assignments WHERE project_id = ? AND employee_id = ?",
                          (pid, need_emp(user))).fetchone()
        if not mine:
            raise HTTPException(403, "You are not assigned to this project")
    p["team"] = [dict(r) for r in db.execute(
        "SELECT a.employee_id, e.full_name, e.designation, a.role, a.allocation_pct, "
        "a.start_date, a.end_date FROM assignments a JOIN employees e ON e.id = a.employee_id "
        "WHERE a.project_id = ? ORDER BY e.full_name", (pid,))]
    return p


@router.put("/projects/{pid}")
def update_project(pid: int, body: ProjectUpdate, db: DB, user: Manager):
    current = get_project(db, pid)
    data = body.model_dump(mode="json", exclude_unset=True)
    data = {k: v for k, v in data.items() if v is not None}            # ignore nulls
    merged = {**current, **data}
    if merged["end_date"] < merged["start_date"]:
        raise HTTPException(400, "end_date must be on or after start_date")
    if merged["status"] == "Completed":                                # R7
        data["progress"] = 100
    if "required_roles" in data:
        data["required_roles"] = json.dumps([r.strip() for r in data["required_roles"] if r.strip()])
    if data:
        try:  # keys come from the Pydantic model, never from user-supplied names
            db.execute(f"UPDATE projects SET {', '.join(f'{k} = ?' for k in data)} WHERE id = ?",
                       [*data.values(), pid])
        except sqlite3.IntegrityError:
            raise HTTPException(409, "A project with that name already exists")
    return get_project(db, pid)


@router.delete("/projects/{pid}")
def delete_project(pid: int, db: DB, user: Admin):
    get_project(db, pid)
    db.execute("DELETE FROM projects WHERE id = ?", (pid,))
    return {"deleted": pid}


# ------------------------ assignments (8, rule R6) ------------------------- #
@router.post("/projects/{pid}/assignments", status_code=201)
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
            "SELECT COALESCE(SUM(a.allocation_pct), 0) FROM assignments a "
            "JOIN projects p ON p.id = a.project_id "
            "WHERE a.employee_id = ? AND p.status <> 'Completed' "
            "AND a.start_date <= ? AND a.end_date >= ?",
            (body.employee_id, end, start)).fetchone()[0]
        if used + body.allocation_pct > 100:
            raise HTTPException(409, f"Employee has only {100 - used}% availability in that period")
        try:
            db.execute("INSERT INTO assignments(project_id, employee_id, role, allocation_pct,"
                       " start_date, end_date) VALUES (?,?,?,?,?,?)",
                       (pid, body.employee_id, body.role, body.allocation_pct, start, end))
        except sqlite3.IntegrityError:
            raise HTTPException(409, "Employee is already assigned to this project")
    return project_detail(pid, db, user)


@router.delete("/projects/{pid}/assignments/{emp_id}")
def unassign_employee(pid: int, emp_id: int, db: DB, user: Manager):
    cur = db.execute("DELETE FROM assignments WHERE project_id = ? AND employee_id = ?",
                     (pid, emp_id))
    if cur.rowcount == 0:
        raise HTTPException(404, "Assignment not found")
    return {"removed": emp_id}


# ----------------------- availability dashboard (18) ----------------------- #
@router.get("/dashboard/availability")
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