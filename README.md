# Employee Resource Management System

**Stack:** Python · FastAPI (backend) · SQLite (storage) · Streamlit (frontend)

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# Terminal 1 - backend (http://localhost:8000/docs for the interactive API docs)
ERMS_DEMO=1 uvicorn backend.main:app --reload          # Windows PowerShell: $env:ERMS_DEMO=1; uvicorn ...

# Terminal 2 - frontend (http://localhost:8501)
streamlit run frontend/app.py
```

`ERMS_DEMO=1` loads sample data on first run (omit it for an empty system).

| Account | Username | Password |
|---|---|---|
| Admin | `admin` | `Admin@123` |
| Manager (demo) | `manager1` | `Manager@123` |
| Employees (demo) | `alice`, `bob`, `carol` | `Employee@123` |

The admin is created automatically on first start; override with `ERMS_ADMIN_USER` / `ERMS_ADMIN_PASSWORD`.

## Configuration (environment variables)

| Variable | Default | Purpose |
|---|---|---|
| `ERMS_DB` | `backend/erms.db` | SQLite file path |
| `ERMS_SECRET_KEY` | dev value | JWT signing key - **set this in production** |
| `ERMS_TOKEN_HOURS` | `8` | Login session length |
| `ERMS_API_URL` | `http://localhost:8000` | Backend URL used by Streamlit |
| `ERMS_DEMO` | `0` | `1` = seed demo data |

## SQLite version

The app uses Python's built-in `sqlite3`, with modern SQLite features: **STRICT tables**, foreign keys with cascades,
CHECK constraints, and WAL journaling. It needs SQLite **3.37+** and refuses to start otherwise.
Check what you are running at `GET /health` (returns `sqlite_version`).
To use a newer SQLite than your Python bundles, `pip install pysqlite3-binary` (Linux) - it is picked up automatically.
Using Python 3.12+ from python.org on Windows/macOS already ships a recent SQLite.

## Roles

- **Admin** - authenticates on its own tab; manages employees, deletes projects, runs reports. Has no employee profile.
- **Manager** - also acts as the *project manager*: creates/staffs projects, approves leave, reviews performance, sees availability.
- **Employee** - self-registers; manages own profile, skills, attendance, leave; sees own projects, reviews and team.

## User story coverage

| # | Story | Where |
|---|---|---|
| 1 | Register & login | Login page → *Register* tab · `POST /auth/register`, `/auth/login` |
| 2 | Admin authentication | *Admin login* tab (rejects non-admin accounts) |
| 3 | View/edit profile & skills | *My Profile* · `PUT /employees/{id}`, `/employees/{id}/skills` |
| 4 | Add employee | *Manage Employees → Add* · `POST /employees` |
| 5 | List all employees | *Employees* · `GET /employees` |
| 6 | Assign to project (skills + availability) | *Projects → Staff & track* · `POST /projects/{id}/assignments` (blocks >100% allocation) |
| 7 | View my project details | *My Projects* |
| 8 | Create project (description, timeline, roles) | *Projects → Create project* |
| 9 | Edit / delete employee | *Manage Employees → Edit / delete* |
| 10 | Attendance | *Attendance* - check in / check out, hours computed |
| 11 | Apply for leave & track status | *My Leave* (overlap check, cancel pending) |
| 12 | Approve / reject leave | *Leave Approvals* (cannot review your own) |
| 13 | Performance review | *Performance Reviews* (manager) · *My Reviews* (employee) |
| 14 | Team structure | *Team Structure* - manager, peers, reports, org chart |
| 15 | Project status tracking | *Projects → Staff & track* - status + progress % |
| 16 | Search by skills | *Employees* and the assign form - `Python, SQL` + min proficiency + min availability |
| 17 | Reports | *Reports* (admin) - attendance, leave, allocations, CSV download (`?format=csv` on the API) |
| 18 | Availability dashboard | *Availability Dashboard* - allocated vs. free %, on-leave-today |

## Project layout

```
backend/   database.py (schema, tx helper, seeding) · security.py (hashing, JWT) · main.py (REST API)
frontend/  app.py (Streamlit UI)
```
