"""M3 - Streamlit pages: My Projects, Projects, Availability Dashboard."""
import pandas as pd
import streamlit as st

STATUSES = ["Planned", "Active", "On Hold", "Completed"]


def _helpers():
    """Get api/act/table from the running app (M1: replace with `from helpers import ...`)."""
    import __main__ as main
    return main.api, main.act, main.table


# ---------------- My Projects (story 7) ----------------
def my_projects():
    api, act, table = _helpers()
    st.header("My Projects")
    projects = [p for p in (api("GET", "/projects") or []) if p.get("my_role")]
    if not projects:
        st.info("You are not assigned to any project yet.")
        return
    for p in projects:
        with st.expander(f"{p['name']} - {p['status']}"):
            c1, c2, c3 = st.columns(3)
            c1.metric("My role", p.get("my_role") or "-")
            c2.metric("My allocation", f"{p.get('my_allocation') or 0}%")
            c3.metric("Dates", f"{p['start_date']} to {p['end_date']}")
            st.progress(int(p["progress"]) / 100, text=f"Progress: {p['progress']}%")
            detail = api("GET", f"/projects/{p['id']}")
            if detail:
                if detail["description"]:
                    st.write(detail["description"])
                st.caption("Team")
                table(detail["team"], ["full_name", "role", "allocation_pct", "start_date", "end_date"])


# ---------------- Projects (stories 6, 8, 15) ----------------
def projects_page():
    api, act, table = _helpers()
    st.header("Projects")
    tab_all, tab_new, tab_staff = st.tabs(["All projects", "Create", "Staff & Track"])
    with tab_all:
        _tab_all(api, table)
    with tab_new:
        _tab_create(act)
    with tab_staff:
        _tab_staff(api, act, table)


def _tab_all(api, table):
    choice = st.selectbox("Status", ["All"] + STATUSES, key="all_status")
    rows = api("GET", "/projects") or []
    if choice != "All":
        rows = [r for r in rows if r["status"] == choice]
    table(rows, ["id", "name", "status", "progress", "start_date", "end_date", "team_size"])


def _tab_create(act):
    with st.form("new_project", clear_on_submit=True):
        name = st.text_input("Project name")
        desc = st.text_area("Description")
        c1, c2 = st.columns(2)
        start = c1.date_input("Start date")
        end = c2.date_input("End date")
        roles = st.text_input("Required roles (comma separated)",
                              placeholder="Developer, Tester, Designer")
        if st.form_submit_button("Create project"):
            act("POST", "/projects", f"Project '{name}' created.", json={
                "name": name, "description": desc,
                "start_date": start.isoformat(), "end_date": end.isoformat(),
                "required_roles": [r.strip() for r in roles.split(",") if r.strip()]})


def _tab_staff(api, act, table):
    projects = api("GET", "/projects") or []
    if not projects:
        st.info("Create a project first.")
        return
    labels = {f"{p['id']} - {p['name']}": p["id"] for p in projects}
    pid = labels[st.selectbox("Project", list(labels), key="staff_project")]
    detail = api("GET", f"/projects/{pid}")
    if not detail:
        return

    # status & progress (story 15)
    st.subheader("Status and progress")
    with st.form(f"track_{pid}"):
        status = st.selectbox("Status", STATUSES, index=STATUSES.index(detail["status"]))
        progress = st.slider("Progress %", 0, 100, int(detail["progress"]))
        if st.form_submit_button("Save"):
            act("PUT", f"/projects/{pid}", "Project updated.",
                json={"status": status, "progress": progress})
    st.progress(int(detail["progress"]) / 100, text=f"Current progress: {detail['progress']}%")

    # team
    st.subheader("Team")
    team = detail["team"]
    missing = set(detail["required_roles"]) - {m["role"] for m in team}
    if missing:
        st.warning("Unfilled roles: " + ", ".join(sorted(missing)))
    if team:
        table(team, ["full_name", "designation", "role", "allocation_pct", "start_date", "end_date"])
        members = {m["full_name"]: m["employee_id"] for m in team}
        c1, c2 = st.columns([3, 1])
        who = c1.selectbox("Remove member", list(members), key=f"rm_{pid}")
        c2.write("")
        if c2.button("Remove", key=f"rmbtn_{pid}"):
            act("DELETE", f"/projects/{pid}/assignments/{members[who]}", "Member removed.")
    else:
        st.caption("No one assigned yet.")

    # candidate search + assign (story 8)
    st.subheader("Find candidates and assign")
    c1, c2 = st.columns(2)
    skill = c1.text_input("Skills (comma separated)", key=f"skill_{pid}")
    min_av = c2.slider("Minimum availability %", 0, 100, 20, key=f"minav_{pid}")
    if st.button("Search candidates", key=f"search_{pid}"):
        params = {"min_available": min_av}
        if skill.strip():
            params["skill"] = skill
        st.session_state["candidates"] = api("GET", "/employees", params=params) or []

    cands = st.session_state.get("candidates", [])
    if cands:
        table(cands, ["id", "full_name", "department", "available_pct", "skills_summary"])
        options = {f"{c['full_name']} ({c['available_pct']}% free)": c["id"] for c in cands}
        with st.form(f"assign_{pid}"):
            who = st.selectbox("Employee", list(options))
            role = st.text_input("Role on this project",
                                 placeholder=(detail["required_roles"] or ["Developer"])[0])
            alloc = st.slider("Allocation %", 1, 100, 50)
            if st.form_submit_button("Assign"):
                st.session_state.pop("candidates", None)
                act("POST", f"/projects/{pid}/assignments", "Employee assigned.",
                    json={"employee_id": options[who], "role": role, "allocation_pct": alloc})


# ---------------- Availability Dashboard (story 18) ----------------
def availability_dashboard():
    api, act, table = _helpers()
    st.header("Availability Dashboard")
    data = api("GET", "/dashboard/availability")
    if not data:
        return
    s = data["summary"]
    labels = [("Total", "total"), ("Fully available", "fully_available"),
              ("Partially available", "partially_available"),
              ("Fully allocated", "fully_allocated"), ("On leave today", "on_leave_today")]
    for col, (label, key) in zip(st.columns(5), labels):
        col.metric(label, s[key])
    df = pd.DataFrame(data["employees"])
    if df.empty:
        st.info("No employees yet.")
        return
    st.subheader("Allocation by employee (%)")
    st.bar_chart(df.set_index("full_name")[["allocation_pct"]])
    table(data["employees"], ["full_name", "department", "allocation_pct", "available_pct", "on_leave_today"])