"""Graduation Projects Tracker: one plan for all teams, progress uploads,
and a daily digest with one-tap WhatsApp reminders."""
import urllib.parse
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

st.set_page_config(page_title="Graduation Projects Tracker", page_icon="🎓", layout="wide")


# ---------------------------------------------------------------- settings
def secret(key, default=None):
    """Read a value from .streamlit/secrets.toml (or Streamlit Cloud secrets)."""
    try:
        return st.secrets[key]
    except Exception:
        return default


TZ = ZoneInfo(secret("timezone", "Africa/Cairo"))
REMIND_DAYS = int(secret("remind_days", 3))        # "due soon" window in days
APP_URL = secret("app_url", "")                    # link students receive in reminders
SUPERVISOR = secret("supervisor_name", "Your supervisor")
ADMIN_PASSWORD = secret("admin_password", "admin")

DATA_DIR = Path(__file__).parent / "data"
TABLES = {
    "plan": ["task_id", "week", "task", "due_date", "description"],
    "projects": ["project_id", "project_name", "team", "access_code", "whatsapp_group"],
    "progress": ["project_id", "task_id", "status", "link", "note", "updated_at"],
}
STATUSES = ["Not started", "In progress", "Done"]
ICONS = {"Done": "✅", "Overdue": "🔴", "Due soon": "🟡", "Upcoming": "⚪", "No date": "⚪"}


def today():
    return datetime.now(TZ).date()


# ---------------------------------------------------------------- storage
def use_sheets():
    return secret("gcp_service_account") is not None and secret("sheet_url") is not None


@st.cache_resource
def get_spreadsheet():
    import gspread
    from google.oauth2.service_account import Credentials

    creds = Credentials.from_service_account_info(
        dict(st.secrets["gcp_service_account"]),
        scopes=["https://www.googleapis.com/auth/spreadsheets"],
    )
    return gspread.authorize(creds).open_by_url(st.secrets["sheet_url"])


@st.cache_data(ttl=60)
def load(name):
    """Load one table as strings (Google Sheets if configured, else local CSV)."""
    cols = TABLES[name]
    if use_sheets():
        rows = get_spreadsheet().worksheet(name).get_all_values()
        df = pd.DataFrame(rows[1:], columns=rows[0]) if rows else pd.DataFrame(columns=cols)
    else:
        path = DATA_DIR / f"{name}.csv"
        df = pd.read_csv(path, dtype=str, keep_default_na=False) if path.exists() else pd.DataFrame(columns=cols)
    return df.reindex(columns=cols).fillna("").astype(str)


def save(name, df):
    df = df.reindex(columns=TABLES[name]).fillna("").astype(str)
    if use_sheets():
        ws = get_spreadsheet().worksheet(name)
        ws.clear()
        ws.update(values=[df.columns.tolist()] + df.values.tolist(), range_name="A1")
    else:
        DATA_DIR.mkdir(exist_ok=True)
        df.to_csv(DATA_DIR / f"{name}.csv", index=False)
    load.clear()


def upsert_progress(project_id, task_id, status, link, note):
    load.clear()  # re-read first so updates made by the WhatsApp bot aren't overwritten
    prog = load("progress")
    prog = prog[~((prog["project_id"] == project_id) & (prog["task_id"] == task_id))]
    new = pd.DataFrame([{
        "project_id": project_id, "task_id": task_id, "status": status,
        "link": link.strip(), "note": note.strip(),
        "updated_at": datetime.now(TZ).strftime("%Y-%m-%d %H:%M"),
    }])
    save("progress", pd.concat([prog, new], ignore_index=True))


# ---------------------------------------------------------------- logic
def build_status():
    """One row per (project, task) with its state compared to the plan."""
    plan, projects, progress = load("plan"), load("projects"), load("progress")
    if plan.empty or projects.empty:
        return pd.DataFrame()
    df = (projects[["project_id", "project_name", "whatsapp_group"]]
          .merge(plan, how="cross")
          .merge(progress, on=["project_id", "task_id"], how="left"))
    df[["status", "link", "note", "updated_at"]] = df[["status", "link", "note", "updated_at"]].fillna("")
    df["status"] = df["status"].replace("", "Not started")
    df["due"] = pd.to_datetime(df["due_date"], format="%Y-%m-%d", errors="coerce").dt.date

    t = today()
    soon = t + timedelta(days=REMIND_DAYS)

    def state(r):
        if r["status"] == "Done":
            return "Done"
        if pd.isna(r["due"]):
            return "No date"
        if r["due"] < t:
            return "Overdue"
        if r["due"] <= soon:
            return "Due soon"
        return "Upcoming"

    df["state"] = df.apply(state, axis=1)
    return df.sort_values(["project_id", "due_date", "task_id"])


def reminder_message(project_name, rows):
    overdue = rows[rows["state"] == "Overdue"]
    due_soon = rows[rows["state"] == "Due soon"]
    if overdue.empty and due_soon.empty:
        return None
    lines = [f"📌 *{project_name}*: progress reminder", ""]
    if not overdue.empty:
        lines.append("⚠️ *Overdue:*")
        lines += [f"• {r.task} (was due {r.due:%d %b})" for r in overdue.itertuples()]
        lines.append("")
    if not due_soon.empty:
        lines.append("⏰ *Due soon:*")
        lines += [f"• {r.task} (due {r.due:%a %d %b})" for r in due_soon.itertuples()]
        lines.append("")
    lines.append("Please finish these tasks and upload your progress on the tracker"
                 + (f": {APP_URL}" if APP_URL else "."))
    lines.append(f"{SUPERVISOR}")
    return "\n".join(lines)


# ---------------------------------------------------------------- student view
def student_page():
    st.title("🎓 My graduation project")
    projects = load("projects")
    if projects.empty:
        st.info("No projects are set up yet. Ask your supervisor for the project list.")
        return

    name = st.selectbox("Your project", projects["project_name"].tolist())
    code = st.text_input("Team access code", type="password")
    proj = projects[projects["project_name"] == name].iloc[0]
    if not code:
        st.caption("Enter the access code your supervisor gave your team.")
        return
    if code.strip() != proj["access_code"].strip():
        st.error("That access code doesn't match this project. Check the code and try again.")
        return

    if "saved" in st.session_state:
        st.success(f"Progress saved: {st.session_state.pop('saved')}")

    status = build_status()
    if status.empty:
        st.info("The project plan hasn't been published yet.")
        return
    mine = status[status["project_id"] == proj["project_id"]]
    done, total = int((mine["state"] == "Done").sum()), len(mine)

    c1, c2, c3 = st.columns(3)
    c1.metric("Tasks done", f"{done} / {total}")
    c2.metric("Overdue", int((mine["state"] == "Overdue").sum()))
    c3.metric(f"Due in the next {REMIND_DAYS} days", int((mine["state"] == "Due soon").sum()))
    st.progress(done / total if total else 0.0)

    for r in mine.itertuples():
        label = f"{ICONS.get(r.state, '⚪')} Week {r.week}: {r.task} (due {r.due_date})"
        with st.expander(label, expanded=r.state in ("Overdue", "Due soon")):
            if r.description:
                st.caption(r.description)
            with st.form(f"task_{r.task_id}"):
                choice = st.selectbox("Status", STATUSES,
                                      index=STATUSES.index(r.status) if r.status in STATUSES else 0)
                link = st.text_input("Link to your work (Google Drive, GitHub, OneDrive…)", value=r.link)
                note = st.text_area("What did you do? Any problems?", value=r.note)
                if st.form_submit_button("Save progress"):
                    if choice == "Done" and not link.strip():
                        st.error("Add a link to your work before marking this task as Done.")
                    else:
                        upsert_progress(proj["project_id"], r.task_id, choice, link, note)
                        st.session_state["saved"] = r.task
                        st.rerun()


# ---------------------------------------------------------------- supervisor view
def digest_tab(status):
    st.subheader(f"Reminders for {today():%A %d %B %Y}")
    if status.empty:
        st.info("Add the plan and the projects in the “Plan & projects” tab first.")
        return
    to_remind, on_track = [], []
    for (_, pname), rows in status.groupby(["project_id", "project_name"], sort=True):
        msg = reminder_message(pname, rows)
        (to_remind if msg else on_track).append((pname, rows, msg))

    c1, c2 = st.columns(2)
    c1.metric("Teams to remind", len(to_remind))
    c2.metric("Teams on track", len(on_track))

    for pname, rows, msg in to_remind:
        group = rows["whatsapp_group"].iloc[0]
        with st.container(border=True):
            st.markdown(f"**{pname}**" + (f"  ·  send to group: *{group}*" if group else ""))
            st.text(msg)
            st.link_button("📲 Send on WhatsApp", "https://wa.me/?text=" + urllib.parse.quote(msg))
    if on_track:
        st.success("On track, nothing to send: " + ", ".join(p for p, _, _ in on_track))


def dashboard_tab(status):
    if status.empty:
        st.info("Add the plan and the projects in the “Plan & projects” tab first.")
        return
    summary = status.groupby(["project_id", "project_name"])["state"].agg(
        done=lambda s: int((s == "Done").sum()),
        overdue=lambda s: int((s == "Overdue").sum()),
        due_soon=lambda s: int((s == "Due soon").sum()),
        total="count",
    ).reset_index()
    summary["progress"] = (100 * summary["done"] / summary["total"]).round().astype(int)
    last = status[status["updated_at"] != ""].groupby("project_id")["updated_at"].max()
    summary["last_update"] = summary["project_id"].map(last).fillna("never")
    summary["health"] = summary.apply(
        lambda r: "🔴 Behind" if r.overdue else ("🟡 Deadline close" if r.due_soon else "🟢 On track"), axis=1)
    summary = summary.sort_values(["overdue", "progress"], ascending=[False, True])

    c1, c2, c3 = st.columns(3)
    c1.metric("Projects", len(summary))
    c2.metric("Behind schedule", int((summary["overdue"] > 0).sum()))
    c3.metric("Average progress", f"{int(summary['progress'].mean())}%")

    st.dataframe(
        summary[["project_name", "health", "progress", "done", "total", "overdue", "due_soon", "last_update"]],
        hide_index=True,
        column_config={
            "project_name": "Project",
            "health": "Status",
            "progress": st.column_config.ProgressColumn("Progress", min_value=0, max_value=100, format="%d%%"),
            "done": "Done", "total": "Tasks", "overdue": "Overdue",
            "due_soon": "Due soon", "last_update": "Last upload",
        },
    )

    st.markdown("**All tasks at a glance**")
    st.caption("✅ done · 🔴 overdue · 🟡 due soon · ⚪ upcoming")
    matrix = (status.assign(cell=status["state"].map(ICONS))
              .pivot_table(index="project_name", columns="task_id", values="cell", aggfunc="first"))
    st.dataframe(matrix)


def details_tab(status):
    if status.empty:
        st.info("Add the plan and the projects in the “Plan & projects” tab first.")
        return
    pname = st.selectbox("Project", sorted(status["project_name"].unique()))
    rows = status[status["project_name"] == pname].copy()
    rows["state"] = rows["state"].map(lambda s: f"{ICONS.get(s, '⚪')} {s}")
    st.dataframe(
        rows[["week", "task", "due_date", "state", "link", "note", "updated_at"]],
        hide_index=True,
        column_config={
            "week": "Week", "task": "Task", "due_date": "Due", "state": "State",
            "link": st.column_config.LinkColumn("Uploaded work"), "note": "Students' note",
            "updated_at": "Updated",
        },
    )


def setup_tab():
    st.markdown("**The plan**: one task list for all projects. Write dates as YYYY-MM-DD.")
    st.caption("Keep task IDs fixed once students start; progress is saved against the ID.")
    plan = st.data_editor(load("plan"), num_rows="dynamic", hide_index=True, key="plan_editor")
    if st.button("Save plan"):
        bad_dates = pd.to_datetime(plan["due_date"], format="%Y-%m-%d", errors="coerce").isna()
        ids = plan["task_id"].fillna("").str.strip()
        if (ids == "").any() or ids.duplicated().any():
            st.error("Every task needs its own unique task ID.")
        elif bad_dates.any():
            st.error("Fix these due dates (use YYYY-MM-DD): "
                     + ", ".join(plan.loc[bad_dates, "task"].fillna("(no name)")))
        else:
            save("plan", plan)
            st.success("Plan saved.")

    st.divider()
    st.markdown("**Projects and teams**")
    st.caption("Give each team its access code privately. The WhatsApp group name is shown in the digest.")
    projects = st.data_editor(load("projects"), num_rows="dynamic", hide_index=True, key="projects_editor")
    if st.button("Save projects"):
        ids = projects["project_id"].fillna("").str.strip()
        codes = projects["access_code"].fillna("").str.strip()
        if (ids == "").any() or ids.duplicated().any():
            st.error("Every project needs its own unique project ID.")
        elif (codes == "").any():
            st.error("Every project needs an access code.")
        else:
            save("projects", projects)
            st.success("Projects saved.")


def supervisor_page():
    st.title("🧑‍🏫 Supervisor")
    if not st.session_state.get("is_admin"):
        pw = st.text_input("Supervisor password", type="password")
        if pw and pw == ADMIN_PASSWORD:
            st.session_state["is_admin"] = True
            st.rerun()
        elif pw:
            st.error("Wrong password.")
        return
    if ADMIN_PASSWORD == "admin":
        st.warning("You're using the default password. Set admin_password in your secrets before sharing the app.")

    status = build_status()
    tabs = st.tabs(["📨 Daily digest", "📊 Dashboard", "🔍 Project details", "🗂️ Plan & projects"])
    with tabs[0]:
        digest_tab(status)
    with tabs[1]:
        dashboard_tab(status)
    with tabs[2]:
        details_tab(status)
    with tabs[3]:
        setup_tab()


# ---------------------------------------------------------------- main
role = st.sidebar.radio("I am a…", ["Student", "Supervisor"])
st.sidebar.caption("Data: Google Sheets" if use_sheets() else "Data: local CSV files (demo mode)")
if role == "Student":
    student_page()
else:
    supervisor_page()
