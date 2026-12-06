"""M3 tests - projects, assignments, dashboard (stories 6, 7, 8, 15, 18)."""
import pytest
from fastapi.testclient import TestClient


# ---------------- fixtures (remove when M5's conftest.py provides them) ----------------
@pytest.fixture(scope="module")
def client(tmp_path_factory):
    import os
    os.environ["ERMS_DB"] = str(tmp_path_factory.mktemp("db") / "test.db")
    os.environ["ERMS_DEMO"] = "1"
    from backend.main import app
    with TestClient(app) as c:
        yield c


def _login(client, username, password):
    r = client.post("/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture(scope="module")
def manager_h(client):
    return _login(client, "manager1", "Manager@123")


@pytest.fixture(scope="module")
def employee_h(client):
    return _login(client, "alice", "Employee@123")


@pytest.fixture(scope="module")
def other_h(client):
    return _login(client, "bob", "Employee@123")


# ---------------- helpers ----------------
def emp_id(client, headers):
    return client.get("/me", headers=headers).json()["employee_id"]


def new_project(client, h, name, start="2026-01-01", end="2026-12-31", **extra):
    r = client.post("/projects", headers=h, json={
        "name": name, "description": "test", "start_date": start, "end_date": end, **extra})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def assign(client, h, pid, eid, pct, role="Developer"):
    return client.post(f"/projects/{pid}/assignments", headers=h,
                       json={"employee_id": eid, "role": role, "allocation_pct": pct})


# ---------------- tests ----------------
def test_over_allocation_blocked(client, manager_h, other_h):
    e = emp_id(client, other_h)
    p1 = new_project(client, manager_h, "Alloc A")
    p2 = new_project(client, manager_h, "Alloc B")
    assert assign(client, manager_h, p1, e, 60).status_code == 201
    r = assign(client, manager_h, p2, e, 60)
    assert r.status_code == 409
    assert "40%" in r.json()["detail"]


def test_duplicate_assignment(client, manager_h, other_h):
    e = emp_id(client, other_h)
    p = new_project(client, manager_h, "Dup", start="2030-01-01", end="2030-02-01")
    assert assign(client, manager_h, p, e, 20).status_code == 201
    assert assign(client, manager_h, p, e, 20).status_code == 409


def test_completed_project_cannot_be_staffed(client, manager_h, other_h):
    e = emp_id(client, other_h)
    p = new_project(client, manager_h, "Done already", start="2031-01-01", end="2031-02-01")
    client.put(f"/projects/{p}", headers=manager_h, json={"status": "Completed"})
    assert assign(client, manager_h, p, e, 10).status_code == 409


def test_completing_sets_progress_and_frees_capacity(client, manager_h, other_h):
    e = emp_id(client, other_h)
    p1 = new_project(client, manager_h, "Free A", start="2032-01-01", end="2032-12-31")
    p2 = new_project(client, manager_h, "Free B", start="2032-01-01", end="2032-12-31")
    assert assign(client, manager_h, p1, e, 80).status_code == 201
    r = client.put(f"/projects/{p1}", headers=manager_h,
                   json={"status": "Completed", "progress": 10})
    assert r.json()["progress"] == 100
    assert assign(client, manager_h, p2, e, 80).status_code == 201


def test_employee_sees_only_own_projects(client, manager_h, employee_h):
    e = emp_id(client, employee_h)
    mine = new_project(client, manager_h, "Mine", start="2033-01-01", end="2033-02-01")
    other = new_project(client, manager_h, "Not mine", start="2033-01-01", end="2033-02-01")
    assert assign(client, manager_h, mine, e, 10).status_code == 201
    ids = {p["id"] for p in client.get("/projects", headers=employee_h).json()}
    assert mine in ids and other not in ids
    assert client.get(f"/projects/{other}", headers=employee_h).status_code == 403
    assert client.get(f"/projects/{mine}", headers=employee_h).status_code == 200


def test_employee_cannot_create_project(client, employee_h):
    r = client.post("/projects", headers=employee_h, json={
        "name": "Nope", "start_date": "2026-01-01", "end_date": "2026-02-01"})
    assert r.status_code == 403


def test_duplicate_project_name(client, manager_h):
    new_project(client, manager_h, "Same name")
    r = client.post("/projects", headers=manager_h, json={
        "name": "Same name", "start_date": "2026-01-01", "end_date": "2026-02-01"})
    assert r.status_code == 409


def test_end_before_start_rejected(client, manager_h):
    r = client.post("/projects", headers=manager_h, json={
        "name": "Bad dates", "start_date": "2026-05-01", "end_date": "2026-01-01"})
    assert r.status_code == 422


def test_dashboard_counts_add_up(client, manager_h, employee_h):
    s = client.get("/dashboard/availability", headers=manager_h).json()["summary"]
    assert s["total"] == s["fully_available"] + s["partially_available"] + s["fully_allocated"]
    assert client.get("/dashboard/availability", headers=employee_h).status_code == 403