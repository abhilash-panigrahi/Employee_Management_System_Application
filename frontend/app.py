"""Employee Resource Management System - Streamlit frontend.

Run:  streamlit run frontend/app.py      (backend must be running)
"""
import os
from datetime import date, timedelta

import pandas as pd
import requests
import streamlit as st

API_URL = os.getenv("ERMS_API_URL", "http://localhost:8000")
LEAVE_TYPES = ["Annual", "Sick", "Casual", "Unpaid"]
STATUSES = ["Planned", "Active", "On Hold", "Completed"]

st.set_page_config(page_title="Employee Resource Management", page_icon="👥", layout="wide")


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def api(method, path, **kwargs):
    """Call the backend. Returns parsed JSON / bytes, or None after showing an error."""
    token = st.session_state.get("token")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        r = requests.request(method, f"{API_URL}{path}", headers=headers, timeout=20, **kwargs)
    except requests.RequestException:
        st.error(f"Cannot reach the API at {API_URL}. Is the backend running?")
        return None
    if r.status_code == 401 and token:
        st.session_state.clear()
        st.session_state["_flash"] = "Your session expired. Please sign in again."
        st.rerun()
    if not r.ok:
        try:
            detail = r.json().get("detail", r.text)
        except ValueError:
            detail = r.text
        if isinstance(detail, list):  # validation errors
            detail = "; ".join(f"{'.'.join(map(str, d['loc'][1:]))}: {d['msg']}" for d in detail)
        st.error(detail)
        return None
    return r.json() if "application/json" in r.headers.get("content-type", "") else r.content


def act(method, path, success, **kwargs):
    """Mutating call: on success remember a toast message and refresh the page."""
    result = api(method, path, **kwargs)
    if result is not None:
        st.session_state["_flash"] = success
        st.rerun()
    return result


def table(rows, columns=None):
    if not rows:
        st.info("No records found.")
        return
    df = pd.DataFrame(rows)
    if columns:
        df = df[[c for c in columns if c in df.columns]]
    st.dataframe(df, hide_index=True)


def csv_list(text):
    return [x.strip() for x in text.split(",") if x.strip()]


def me_user():
    return st.session_state["user"]


# --------------------------------------------------------------------------- #
# Login / registration (stories 1, 2)
# --------------------------------------------------------------------------- #
def do_login(username, password, admin_tab):
    data = api("POST", "/auth/login", json={"username": username, "password": password})
    if data is None:
        return
    if admin_tab and data["role"] != "admin":
        st.error("This account is not an administrator. Use the Employee / Manager tab.")
        return
    if not admin_tab and data["role"] == "admin":
        st.error("Administrators must sign in from the Admin tab.")
        return
    st.session_state["token"] = data["access_token"]
    st.session_state["user"] = {k: data[k] for k in ("username", "role", "employee_id")}
    st.rerun()


def login_page():
    st.title("👥 Employee Resource Management System")
    t_emp, t_admin, t_reg = st.tabs(["Employee / Manager login", "Admin login", "Register"])
    with t_emp, st.form("login_emp"):
        u, p = st.text_input("Username"), st.text_input("Password", type="password")
        if st.form_submit_button("Sign in", type="primary"):
            do_login(u, p, admin_tab=False)
    with t_admin, st.form("login_admin"):
        u, p = st.text_input("Admin username"), st.text_input("Admin password", type="password")
        if st.form_submit_button("Sign in as admin", type="primary"):
            do_login(u, p, admin_tab=True)
    with t_reg, st.form("register"):
        c1, c2 = st.columns(2)
        name, email = c1.text_input("Full name"), c2.text_input("Email")
        user, pw = c1.text_input("Choose a username"), c2.text_input("Password (min 8 chars)", type="password")
        pw2 = st.text_input("Confirm password", type="password")
        if st.form_submit_button("Create account"):
            if pw != pw2:
                st.error("Passwords do not match.")
            elif api("POST", "/auth/register", json={"username": user, "password": pw,
                                                      "full_name": name, "email": email}) is not None:
                st.success("Account created. Switch to the login tab to sign in.")


# --------------------------------------------------------------------------- #
# Employee pages (stories 3, 7, 10, 11, 13, 14)
# --------------------------------------------------------------------------- #
def page_profile():
    st.header("My Profile")
    me = api("GET", "/me")
    if me is None:
        return
    c1, c2, c3 = st.columns(3)
    c1.metric("Department", me.get("department") or "—")
    c2.metric("Designation", me.get("designation") or "—")
    c3.metric("Current availability", f"{me['available_pct']}%")
    with st.form("profile"):
        a, b = st.columns(2)
        name = a.text_input("Full name", me["full_name"])
        email = b.text_input("Email", me["email"])
        phone = a.text_input("Phone", me.get("phone") or "")
        reports_to = b.text_input("Reports to", me.get("manager_name") or "—", disabled=True)
        bio = st.text_area("About me", me.get("bio") or "")
        if st.form_submit_button("Save profile", type="primary"):
            act("PUT", f"/employees/{me['id']}", "Profile updated",
                json={"full_name": name, "email": email, "phone": phone, "bio": bio})

    st.subheader("My skills")
    st.caption("Add or edit rows (proficiency 1 = beginner, 5 = expert), then save.")
    skills_df = pd.DataFrame(me["skills"], columns=["skill", "proficiency"])
    edited = st.data_editor(
        skills_df, num_rows="dynamic", key="skills_editor",
        column_config={"proficiency": st.column_config.NumberColumn(min_value=1, max_value=5, step=1, default=3)})
    if st.button("Save skills"):
        payload = [{"skill": str(r["skill"]).strip(),
                    "proficiency": int(r["proficiency"]) if pd.notna(r["proficiency"]) else 3}
                   for _, r in edited.iterrows() if pd.notna(r["skill"]) and str(r["skill"]).strip()]
        act("PUT", f"/employees/{me['id']}/skills", "Skills updated", json=payload)


def page_my_projects():
    st.header("My Projects")
    projects = api("GET", "/projects")
    if projects is None:
        return
    if not projects:
        st.info("You are not assigned to any project yet.")
        return
    choice = st.selectbox("Project", projects, format_func=lambda p: f"{p['name']} ({p['status']})")
    p = api("GET", f"/projects/{choice['id']}")
    if p is None:
        return
    c1, c2, c3 = st.columns(3)
    c1.metric("Status", p["status"])
    c2.metric("My role", choice.get("my_role", "—"))
    c3.metric("My allocation", f"{choice.get('my_allocation', 0)}%")
    st.caption(f"Timeline: {p['start_date']} → {p['end_date']}")
    st.progress(p["progress"] / 100, text=f"Progress: {p['progress']}%")
    st.write(p["description"] or "_No description provided._")
    if p["required_roles"]:
        st.caption("Roles needed on this project: " + ", ".join(p["required_roles"]))
    st.subheader("Project team")
    table(p["team"], ["full_name", "designation", "role", "allocation_pct", "start_date", "end_date"])


def page_attendance():
    st.header("Attendance")
    rows = api("GET", "/attendance/me")
    if rows is None:
        return
    today = next((r for r in rows if r["work_date"] == date.today().isoformat()), None)
    if today is None:
        st.info("You have not checked in today.")
    elif today["check_out"] is None:
        st.success(f"Checked in at {today['check_in']}")
    else:
        st.success(f"Done for today: {today['check_in']} → {today['check_out']} ({today['hours']} h)")
    c1, c2, _ = st.columns([1, 1, 4])
    if c1.button("Check in", type="primary", disabled=today is not None):
        act("POST", "/attendance/check-in", "Checked in")
    if c2.button("Check out", disabled=today is None or today["check_out"] is not None):
        act("POST", "/attendance/check-out", "Checked out")
    st.subheader("Last 30 days")
    st.metric("Hours worked", round(sum(r["hours"] or 0 for r in rows), 2))
    table(rows, ["work_date", "check_in", "check_out", "hours"])


def page_leaves():
    st.header("My Leave")
    with st.form("apply_leave"):
        c1, c2, c3 = st.columns(3)
        ltype = c1.selectbox("Leave type", LEAVE_TYPES)
        start = c2.date_input("From", date.today())
        end = c3.date_input("To", date.today())
        reason = st.text_area("Reason")
        if st.form_submit_button("Apply for leave", type="primary"):
            act("POST", "/leaves", "Leave request submitted",
                json={"leave_type": ltype, "start_date": str(start), "end_date": str(end), "reason": reason})
    leaves = api("GET", "/leaves/me")
    if leaves is None:
        return
    st.subheader("My requests")
    table(leaves, ["id", "leave_type", "start_date", "end_date", "days", "status", "reason",
                   "reviewed_by", "review_comment"])
    pending = [l for l in leaves if l["status"] == "Pending"]
    if pending:
        sel = st.selectbox("Cancel a pending request", pending,
                           format_func=lambda l: f"#{l['id']} · {l['start_date']} → {l['end_date']}")
        if st.button("Cancel request"):
            act("DELETE", f"/leaves/{sel['id']}", "Request cancelled")


def page_my_reviews():
    st.header("My Performance Reviews")
    reviews = api("GET", f"/reviews/employee/{me_user()['employee_id']}")
    if reviews is None:
        return
    if reviews:
        st.metric("Average rating", f"{sum(r['rating'] for r in reviews) / len(reviews):.1f} / 5")
    for r in reviews:
        with st.container(border=True):
            st.markdown(f"**{r['period']}** · {'⭐' * r['rating']} · by {r['reviewed_by']} on {r['created_at'][:10]}")
            st.write(r["feedback"] or "_No written feedback._")
    if not reviews:
        st.info("No reviews yet.")


def page_team():
    st.header("Team Structure")
    emp_id = me_user()["employee_id"]
    if emp_id:
        mine = api("GET", "/team/me")
        if mine is not None:
            mgr = mine["manager"]
            st.metric("I report to", mgr["full_name"] if mgr else "No supervisor assigned")
            if mgr:
                st.caption(f"{mgr['designation'] or ''} · {mgr['email']}")
            c1, c2 = st.columns(2)
            with c1:
                st.subheader("Peers")
                table(mine["peers"], ["full_name", "designation", "email"])
            with c2:
                st.subheader("Direct reports")
                table(mine["direct_reports"], ["full_name", "designation", "email"])
    st.subheader("Organisation chart")
    emps = api("GET", "/team/hierarchy")
    if not emps:
        return

    def esc(s):
        return str(s or "").replace('"', "'")

    dot = ['digraph { rankdir=TB; node [shape=box, style="rounded,filled", fillcolor="#eef3ff", '
           'color="#6b7fd7", fontname="Helvetica"];']
    for e in emps:
        highlight = ', fillcolor="#ffe9a8"' if e["id"] == emp_id else ""
        dot.append(f'n{e["id"]} [label="{esc(e["full_name"])}\\n{esc(e["designation"])}"{highlight}];')
        if e["manager_id"]:
            dot.append(f'n{e["manager_id"]} -> n{e["id"]};')
    st.graphviz_chart("\n".join(dot) + "}")


# --------------------------------------------------------------------------- #
# Manager pages (stories 5, 6, 8, 12, 13, 15, 16, 18)
# --------------------------------------------------------------------------- #
EMP_COLS = ["id", "full_name", "email", "department", "designation", "skills_summary",
            "allocation_pct", "available_pct", "on_leave_today"]


def page_availability():
    st.header("Resource Availability Dashboard")
    d = api("GET", "/dashboard/availability")
    if d is None:
        return
    s = d["summary"]
    cols = st.columns(5)
    for col, (label, key) in zip(cols, [("Employees", "total"), ("Fully available", "fully_available"),
                                         ("Partially available", "partially_available"),
                                         ("Fully allocated", "fully_allocated"), ("On leave today", "on_leave_today")]):
        col.metric(label, s[key])
    if d["employees"]:
        chart = pd.DataFrame(d["employees"]).set_index("full_name")[["allocation_pct", "available_pct"]]
        st.bar_chart(chart.rename(columns={"allocation_pct": "Allocated %", "available_pct": "Available %"}))
    min_av = st.slider("Show employees with at least this much availability (%)", 0, 100, 0, step=10)
    table([e for e in d["employees"] if e["available_pct"] >= min_av],
          ["full_name", "department", "designation", "allocation_pct", "available_pct",
           "on_leave_today", "skills_summary"])


def page_employees():
    st.header("Employees")
    with st.expander("Search & filters", expanded=True):
        c1, c2, c3 = st.columns(3)
        q = c1.text_input("Name or email")
        dept = c2.text_input("Department")
        skills = c3.text_input("Skills (comma-separated, all required)", placeholder="Python, SQL")
        c4, c5 = st.columns(2)
        min_prof = c4.slider("Minimum skill proficiency", 1, 5, 1)
        min_av = c5.slider("Minimum availability (%)", 0, 100, 0, step=10)
    rows = api("GET", "/employees", params={"q": q or None, "department": dept or None, "skill": skills or None,
                                            "min_proficiency": min_prof, "min_available": min_av})
    if rows is None:
        return
    st.caption(f"{len(rows)} employee(s) found")
    table(rows, EMP_COLS)
    if rows:
        sel = st.selectbox("View details", rows, format_func=lambda e: f"{e['full_name']} (#{e['id']})")
        d = api("GET", f"/employees/{sel['id']}")
        if d:
            c1, c2 = st.columns(2)
            c1.write(f"**Email:** {d['email']}  \n**Phone:** {d.get('phone') or '—'}  \n"
                     f"**Reports to:** {d.get('manager_name') or '—'}  \n**Hired:** {d.get('hire_date') or '—'}")
            c2.write("**Skills**")
            c2.dataframe(pd.DataFrame(d["skills"], columns=["skill", "proficiency"]), hide_index=True)


def page_projects():
    st.header("Projects")
    projects = api("GET", "/projects")
    if projects is None:
        return
    tab_all, tab_new, tab_manage = st.tabs(["All projects", "Create project", "Staff & track"])

    with tab_all:
        table(projects, ["id", "name", "status", "progress", "start_date", "end_date", "team_size", "required_roles"])

    with tab_new, st.form("new_project"):
        name = st.text_input("Project name")
        desc = st.text_area("Description")
        c1, c2, c3 = st.columns(3)
        start = c1.date_input("Start date", date.today())
        end = c2.date_input("End date", date.today() + timedelta(days=90))
        status = c3.selectbox("Status", STATUSES)
        roles = st.text_input("Required roles (comma-separated)", placeholder="Backend Developer, QA Engineer")
        if st.form_submit_button("Create project", type="primary"):
            act("POST", "/projects", "Project created",
                json={"name": name, "description": desc, "start_date": str(start), "end_date": str(end),
                      "status": status, "required_roles": csv_list(roles)})

    with tab_manage:
        if not projects:
            st.info("Create a project first.")
            return
        choice = st.selectbox("Project", projects, format_func=lambda p: f"{p['name']} ({p['status']})")
        pid = choice["id"]
        p = api("GET", f"/projects/{pid}")
        if p is None:
            return
        st.caption(f"{p['start_date']} → {p['end_date']} · Roles needed: {', '.join(p['required_roles']) or '—'}")
        st.write(p["description"] or "_No description._")

        st.subheader("Update status & progress")
        with st.form(f"status_{pid}"):
            c1, c2 = st.columns(2)
            new_status = c1.selectbox("Status", STATUSES, index=STATUSES.index(p["status"]))
            progress = c2.slider("Progress (%)", 0, 100, p["progress"])
            if st.form_submit_button("Save"):
                act("PUT", f"/projects/{pid}", "Project updated", json={"status": new_status, "progress": progress})

        st.subheader("Current team")
        table(p["team"], ["full_name", "designation", "role", "allocation_pct", "start_date", "end_date"])
        if p["team"]:
            c1, c2 = st.columns([3, 1])
            member = c1.selectbox("Remove a team member", p["team"], format_func=lambda m: m["full_name"])
            if c2.button("Remove", key=f"rm_{pid}"):
                act("DELETE", f"/projects/{pid}/assignments/{member['employee_id']}", "Team member removed")

        if p["status"] != "Completed":
            st.subheader("Assign an employee")
            c1, c2 = st.columns([3, 1])
            skills = c1.text_input("Find by skills (comma-separated)", key=f"sk_{pid}", placeholder="Python, SQL")
            min_av = c2.slider("Min. availability %", 0, 100, 10, step=10, key=f"av_{pid}")
            cands = api("GET", "/employees", params={"skill": skills or None, "min_available": min_av})
            table(cands, ["id", "full_name", "designation", "skills_summary", "available_pct", "on_leave_today"])
            if cands:
                with st.form(f"assign_{pid}"):
                    emp = st.selectbox("Employee", cands,
                                       format_func=lambda e: f"{e['full_name']} — {e['available_pct']}% free")
                    c1, c2 = st.columns(2)
                    role = c1.text_input("Role on project", p["required_roles"][0] if p["required_roles"] else "")
                    alloc = c2.slider("Allocation (%)", 5, 100, 50, step=5)
                    if st.form_submit_button("Assign to project", type="primary"):
                        act("POST", f"/projects/{pid}/assignments", f"{emp['full_name']} assigned",
                            json={"employee_id": emp["id"], "role": role, "allocation_pct": alloc})

        if me_user()["role"] == "admin":
            with st.expander("Danger zone"):
                if st.checkbox(f"I want to permanently delete '{p['name']}'", key=f"delchk_{pid}") and \
                        st.button("Delete project", key=f"del_{pid}"):
                    act("DELETE", f"/projects/{pid}", "Project deleted")


def page_leave_approvals():
    st.header("Leave Approvals")
    status = st.selectbox("Show", ["Pending", "Approved", "Rejected", "Cancelled", "All"])
    rows = api("GET", "/leaves", params={"status": None if status == "All" else status})
    if rows is None:
        return
    table(rows, ["id", "full_name", "leave_type", "start_date", "end_date", "days", "reason", "status",
                 "reviewed_by", "review_comment"])
    if status == "Pending" and rows:
        st.subheader("Review a request")
        sel = st.selectbox("Request", rows, format_func=lambda l: (
            f"#{l['id']} · {l['full_name']} · {l['leave_type']} · {l['start_date']} → {l['end_date']}"))
        comment = st.text_input("Comment (optional)")
        c1, c2, _ = st.columns([1, 1, 4])
        if c1.button("Approve", type="primary"):
            act("POST", f"/leaves/{sel['id']}/decision", "Leave approved",
                json={"decision": "Approved", "comment": comment})
        if c2.button("Reject"):
            act("POST", f"/leaves/{sel['id']}/decision", "Leave rejected",
                json={"decision": "Rejected", "comment": comment})
    st.caption("Your own leave requests are not shown here; another manager or an admin reviews them.")


def page_reviews():
    st.header("Performance Reviews")
    emps = api("GET", "/employees")
    if not emps:
        return
    emps = [e for e in emps if e["id"] != me_user()["employee_id"]]
    sel = st.selectbox("Employee", emps, format_func=lambda e: f"{e['full_name']} — {e['designation'] or 'n/a'}")
    if sel is None:
        return
    with st.form("review"):
        c1, c2 = st.columns(2)
        period = c1.text_input("Review period", f"{date.today().year}-Q{(date.today().month - 1) // 3 + 1}")
        rating = c2.slider("Rating (1 = needs improvement, 5 = outstanding)", 1, 5, 3)
        feedback = st.text_area("Feedback & growth areas")
        if st.form_submit_button("Submit review", type="primary"):
            act("POST", "/reviews", "Review submitted",
                json={"employee_id": sel["id"], "period": period, "rating": rating, "feedback": feedback})
    st.subheader(f"Past reviews for {sel['full_name']}")
    table(api("GET", f"/reviews/employee/{sel['id']}"), ["period", "rating", "feedback", "reviewed_by", "created_at"])


# --------------------------------------------------------------------------- #
# Admin pages (stories 4, 9, 17)
# --------------------------------------------------------------------------- #
def manager_picker(emps, label="Reports to", current_id=None):
    options = [None] + emps
    index = next((i for i, e in enumerate(options) if e and e["id"] == current_id), 0)
    return st.selectbox(label, options, index=index,
                        format_func=lambda e: "— none —" if e is None else f"{e['full_name']} (#{e['id']})")


def page_manage_employees():
    st.header("Manage Employees")
    emps = api("GET", "/employees")
    if emps is None:
        return
    tab_add, tab_edit = st.tabs(["Add employee", "Edit / delete"])

    with tab_add, st.form("add_emp", clear_on_submit=True):
        c1, c2 = st.columns(2)
        name, email = c1.text_input("Full name"), c2.text_input("Email")
        user, pw = c1.text_input("Username"), c2.text_input("Temporary password", type="password")
        dept, desig = c1.text_input("Department"), c2.text_input("Designation")
        phone, role = c1.text_input("Phone"), c2.selectbox("Role", ["employee", "manager"])
        hire = c1.date_input("Hire date", date.today())
        mgr = manager_picker(emps)
        if st.form_submit_button("Add employee", type="primary"):
            act("POST", "/employees", f"{name} added",
                json={"username": user, "password": pw, "full_name": name, "email": email, "phone": phone or None,
                      "department": dept or None, "designation": desig or None, "role": role,
                      "manager_id": mgr["id"] if mgr else None, "hire_date": str(hire)})

    with tab_edit:
        if not emps:
            st.info("No employees yet.")
            return
        table(emps, ["id", "full_name", "email", "role", "department", "designation", "manager_name"])
        sel = st.selectbox("Select employee", emps, format_func=lambda e: f"{e['full_name']} (#{e['id']})")
        d = api("GET", f"/employees/{sel['id']}")
        if d is None:
            return
        with st.form(f"edit_{d['id']}"):
            c1, c2 = st.columns(2)
            name, email = c1.text_input("Full name", d["full_name"]), c2.text_input("Email", d["email"])
            dept, desig = c1.text_input("Department", d.get("department") or ""), c2.text_input("Designation", d.get("designation") or "")
            phone = c1.text_input("Phone", d.get("phone") or "")
            role = c2.selectbox("Role", ["employee", "manager"], index=0 if d["role"] == "employee" else 1)
            hire = c1.date_input("Hire date", date.fromisoformat(d["hire_date"]) if d.get("hire_date") else None)
            mgr = manager_picker([e for e in emps if e["id"] != d["id"]], current_id=d.get("manager_id"))
            if st.form_submit_button("Save changes", type="primary"):
                act("PUT", f"/employees/{d['id']}", "Employee updated",
                    json={"full_name": name, "email": email, "department": dept or None, "designation": desig or None,
                          "phone": phone or None, "role": role, "manager_id": mgr["id"] if mgr else None,
                          "hire_date": str(hire) if hire else None})
        with st.expander("Danger zone"):
            st.warning("Deleting an employee also removes their login, attendance, leave, reviews and assignments.")
            if st.checkbox(f"I want to permanently delete {d['full_name']}", key=f"chk_{d['id']}") and \
                    st.button("Delete employee", key=f"delemp_{d['id']}"):
                act("DELETE", f"/employees/{d['id']}", "Employee deleted")


def page_reports():
    st.header("Reports")
    kind = st.selectbox("Report", ["Attendance summary", "Leave records", "Project allocations"])
    path = {"Attendance summary": "/reports/attendance", "Leave records": "/reports/leaves",
            "Project allocations": "/reports/allocations"}[kind]
    c1, c2 = st.columns(2)
    start = c1.date_input("From", date.today().replace(day=1))
    end = c2.date_input("To", date.today())
    rows = api("GET", path, params={"start": str(start), "end": str(end)})
    if rows is None:
        return
    table(rows)
    if rows:
        st.download_button("Download CSV", pd.DataFrame(rows).to_csv(index=False).encode(),
                           file_name=f"{path.split('/')[-1]}_{start}_{end}.csv", mime="text/csv")


# --------------------------------------------------------------------------- #
# Navigation
# --------------------------------------------------------------------------- #
def main():
    if msg := st.session_state.pop("_flash", None):
        st.toast(msg)
    if "token" not in st.session_state:
        login_page()
        return
    user = me_user()
    pages = {}
    if user["employee_id"]:  # admins have no employee profile
        pages |= {"My Profile": page_profile, "My Projects": page_my_projects, "Attendance": page_attendance,
                  "My Leave": page_leaves, "My Reviews": page_my_reviews}
    pages["Team Structure"] = page_team
    if user["role"] in ("admin", "manager"):
        pages |= {"Availability Dashboard": page_availability, "Employees": page_employees,
                  "Projects": page_projects, "Leave Approvals": page_leave_approvals,
                  "Performance Reviews": page_reviews}
    if user["role"] == "admin":
        pages |= {"Manage Employees": page_manage_employees, "Reports": page_reports}
    with st.sidebar:
        st.markdown(f"### 👥 ERMS\n**{user['username']}** · {user['role'].title()}")
        choice = st.radio("Navigate", list(pages), label_visibility="collapsed")
        if st.button("Sign out"):
            st.session_state.clear()
            st.rerun()
    pages[choice]()


main()
