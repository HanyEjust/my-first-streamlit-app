"""WhatsApp control panel for the graduation-projects bot.

Runs on the same PC as the bot (it talks to the bot on 127.0.0.1):
    streamlit run control_panel.py --server.address 127.0.0.1
"""
import io
import random
import re
import urllib.parse
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import qrcode
import requests
import streamlit as st

st.set_page_config(page_title="GP WhatsApp Control Panel", page_icon="📲", layout="wide")


# ---------------------------------------------------------------- settings & storage
def secret(key, default=None):
    try:
        return st.secrets[key]
    except Exception:
        return default


BOT_URL = secret("bot_url", "http://127.0.0.1:3001")
TZ = secret("timezone", "Africa/Cairo")
DATA_DIR = Path(__file__).parent / "data"
TABLES = {
    "plan": ["task_id", "week", "task", "due_date", "description"],
    "projects": ["project_id", "project_name", "team", "access_code", "whatsapp_group"],
    "progress": ["project_id", "task_id", "status", "link", "note", "updated_at"],
    "messages": ["timestamp", "project_id", "group", "author", "text", "has_media"],
}
INVITE_RE = re.compile(r"chat\.whatsapp\.com/(?:invite/)?([A-Za-z0-9]{10,})")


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


@st.cache_data(ttl=30)
def load(name):
    cols = TABLES[name]
    if use_sheets():
        try:
            rows = get_spreadsheet().worksheet(name).get_all_values()
        except Exception:
            rows = []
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


# ---------------------------------------------------------------- talking to the bot
def bot(method, path, timeout=15, **kw):
    """Call the bot's local API. Returns (data, error); error is 'offline' if the bot isn't running."""
    try:
        r = requests.request(method, BOT_URL + path, timeout=timeout, **kw)
    except requests.exceptions.ConnectionError:
        return None, "offline"
    except requests.exceptions.Timeout:
        return None, "The bot took too long to answer. Try again."
    try:
        data = r.json()
    except ValueError:
        return None, f"Unexpected answer from the bot (HTTP {r.status_code})."
    if not r.ok:
        return None, data.get("error", f"Bot error {r.status_code}") if isinstance(data, dict) else str(data)
    return data, None


def offline_box():
    st.error("The WhatsApp bot isn't running.")
    st.markdown("Open a terminal in the `gp-whatsapp-bot` folder and run:")
    st.code("npm start", language="bash")
    st.button("Check again")


def get_status():
    """Returns the bot status when WhatsApp is connected, otherwise shows why and returns None."""
    status, err = bot("GET", "/status")
    if err == "offline":
        offline_box()
        return None
    if err:
        st.error(err)
        return None
    if status["state"] != "ready":
        st.warning("WhatsApp isn't connected yet. Open the **Connection** page to scan the QR code.")
        return None
    return status


def mode_banner(status):
    if status["dryRun"]:
        st.info("🧪 **Test mode**: every message goes to your own “Message yourself” chat, not to the groups.")
    else:
        st.warning("🔴 **Live mode**: messages go to the student groups.")


def flash():
    if "flash" in st.session_state:
        st.success(st.session_state.pop("flash"))


def new_access_code(used):
    while True:
        code = str(random.randint(1000, 9999))
        if code not in used:
            return code


def add_projects(pairs):
    """pairs: list of (project_name, group_id)."""
    projects = load("projects")
    nums = [int(x[1:]) for x in projects["project_id"] if re.fullmatch(r"P\d+", x)]
    n = max(nums, default=0)
    used = set(projects["access_code"])
    rows = []
    for name, gid in pairs:
        n += 1
        code = new_access_code(used)
        used.add(code)
        rows.append({"project_id": f"P{n:02d}", "project_name": name.strip() or f"Project {n}",
                     "team": "", "access_code": code, "whatsapp_group": gid})
    save("projects", pd.concat([projects, pd.DataFrame(rows)], ignore_index=True))
    bot("POST", "/reload", timeout=120)
    st.session_state["flash"] = f"Added {len(rows)} project(s) and connected their groups."


def add_groups(pairs, kind, category):
    """pairs: list of (name, group_id). kind: 'Graduation project' or 'Other group'."""
    if kind == "Graduation project":
        add_projects(pairs)
        return
    _, err = bot("POST", "/extra-groups", timeout=120,
                 json={"groups": [{"id": gid, "name": name, "category": category} for name, gid in pairs]})
    st.session_state["flash"] = err or f"Added {len(pairs)} group(s) to “{category}”."


def now_local():
    return datetime.now(ZoneInfo(TZ)).replace(tzinfo=None)


def stamp(d, t):
    return f"{d:%Y-%m-%d} {t:%H:%M}"


def pick_datetime(key, default_time=time(10, 0), label="Date"):
    c1, c2 = st.columns(2)
    d = c1.date_input(label, value=now_local().date() + timedelta(days=1), min_value=now_local().date(), key=f"{key}_d")
    t = c2.time_input("Time", value=default_time, step=900, key=f"{key}_t")
    return stamp(d, t)


def load_targets():
    """Connected groups the bot manages, or None (with a message) if not available."""
    status = get_status()
    if not status:
        return None, None
    targets, err = bot("GET", "/targets")
    if err:
        st.error(err)
        return None, None
    if not targets:
        st.info("No groups are connected yet. Add groups on the **Groups** page.")
        return None, None
    return status, targets


def target_picker(targets, key):
    label = {t["id"]: f"{t['name']}  ·  {t['category']}" for t in targets}
    cats = sorted({t["category"] for t in targets})
    quick = st.multiselect("Quick select whole categories", cats, key=f"{key}_cats")
    preset = [t["id"] for t in targets if t["category"] in quick]
    return st.multiselect("Send to these groups", list(label), default=preset, format_func=label.get,
                          key=f"{key}_ids_{'|'.join(quick)}")


def answers_table(row, answer_label):
    df = pd.DataFrame(row["targets"])
    if df.empty:
        return
    df["state"] = df["answered"].map({True: "✅", False: "—"})
    st.dataframe(df[["name", "state", "content", "by", "at", "link"]], hide_index=True,
                 column_config={"name": "Group", "state": " ", "content": answer_label, "by": "From",
                                "at": "When", "link": st.column_config.LinkColumn("Link")})


def sent_note(res, what):
    if res.get("dryRun"):
        return f"{what} Test mode: check your “Message yourself” chat."
    return f"{what} The bot pauses 20–60 seconds between groups; follow it on the Activity page."


# ---------------------------------------------------------------- pages
@st.fragment(run_every=4)
def live_status():
    status, err = bot("GET", "/status")
    if err == "offline":
        offline_box()
        return
    if err:
        st.error(err)
        return
    state = status["state"]
    if state == "starting":
        st.info("⏳ The bot is opening WhatsApp. This can take up to a minute.")
    elif state == "qr":
        st.subheader("Link your WhatsApp")
        st.markdown("On your phone: **WhatsApp → Settings → Linked devices → Link a device**, then scan this code.")
        img = qrcode.make(status["qr"])
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        st.image(buf.getvalue(), width=300)
        st.caption("The page updates by itself after you scan.")
    elif state == "disconnected":
        st.error("WhatsApp was disconnected. Stop the bot and run `npm start` again, then scan the new code.")
    else:
        st.success(f"✅ Connected as **{status['me']}**")
        projects = load("projects")
        c1, c2, c3 = st.columns(3)
        c1.metric("Groups connected", f"{status['groups_connected']} ({len(status['connected'])}/{len(projects)} projects)")
        c2.metric("Mode", "Test" if status["dryRun"] else "Live")
        c3.metric("Sending jobs waiting", status["queued"] + (1 if status["busy"] else 0))
        st.caption(f"Automatic reminders: cron `{status['schedule']}` ({status['tz']}). "
                   "Default is 9:00 AM, Sunday to Thursday.")
        if status["unmatched"]:
            st.warning("Not connected: " + ", ".join(status["unmatched"]) + ". Fix them on the **Groups** page.")


def page_connection():
    st.title("🔌 WhatsApp connection")
    live_status()

    status, err = bot("GET", "/status")
    if not status or status["state"] != "ready":
        return
    st.divider()
    st.subheader("Sending mode")
    live = st.toggle("Live mode: send to the student groups", value=not status["dryRun"])
    if live == status["dryRun"]:  # the toggle was changed
        bot("POST", "/settings", json={"dryRun": not live})
        st.rerun()
    st.caption("In test mode every message comes to your “Message yourself” chat, labelled with the group "
               "it would go to. Restarting the bot returns to the mode set in `.env`.")
    if st.button("🔄 Reconnect project groups"):
        with st.spinner("Checking groups…"):
            res, err = bot("POST", "/reload", timeout=120)
        st.error(err) if err else st.success(f"{res['connected']} group(s) connected.")


def page_groups():
    st.title("👥 Project groups")
    flash()
    status, err = bot("GET", "/status")
    ready = bool(status) and status["state"] == "ready"
    if err == "offline":
        st.warning("The bot isn't running, so groups can't be checked. You can still edit the projects table.")

    projects = load("projects")
    conn = {c["project_id"]: c["group_name"] for c in status["connected"]} if ready else {}
    view = projects.copy()
    view["whatsapp"] = view["project_id"].map(
        lambda p: f"✅ {conn[p]}" if p in conn else ("⚠️ not found" if ready else "–"))
    st.dataframe(view[["project_id", "project_name", "team", "access_code", "whatsapp"]], hide_index=True,
                 column_config={"project_id": "ID", "project_name": "Project", "team": "Team",
                                "access_code": "Tracker code", "whatsapp": "WhatsApp group"})

    extras, _ = bot("GET", "/extra-groups")
    extras = extras or []
    t1, t2, t3, t4 = st.tabs(["➕ Add from invite links", "➕ Pick from my groups",
                              "✏️ Edit projects", "🗂️ Other groups"])
    existing = set(projects["whatsapp_group"])
    existing_ids = ({c["group_id"] for c in status["connected"]} if ready else set()) | {e["group_id"] for e in extras}

    def add_as(key):
        kind = st.radio("Add these as", ["Graduation project", "Other group"], horizontal=True, key=f"{key}_kind")
        cat = "Graduation project"
        if kind == "Other group":
            known = sorted({e["category"] for e in extras} | {"Course", "Department", "Committee"})
            cat = st.selectbox("Category", known + ["New category…"], key=f"{key}_cat")
            if cat == "New category…":
                cat = st.text_input("New category name", key=f"{key}_newcat").strip() or "Other"
        return kind, cat

    with t1:
        text = st.text_area("Paste invite links (one or many; any extra text is ignored)", height=140,
                            placeholder="https://chat.whatsapp.com/…")
        if st.button("Check links", disabled=not ready):
            codes = INVITE_RE.findall(text)
            if not codes:
                st.error("No WhatsApp invite links found in the text.")
            else:
                unique = list(dict.fromkeys(codes))
                with st.spinner(f"Asking WhatsApp about {len(unique)} link(s)…"):
                    res, err = bot("POST", "/resolve", json={"codes": unique}, timeout=30 + 3 * len(unique))
                if err:
                    st.error(err)
                else:
                    st.session_state["resolved"] = res
                    st.session_state["repeated"] = len(codes) - len(unique)

        res = st.session_state.get("resolved")
        if res:
            if st.session_state.get("repeated"):
                st.info(f"{st.session_state['repeated']} repeated link(s) were ignored.")
            rows = []
            for r in res:
                if not r["ok"]:
                    note = r["error"]
                elif not r["member"]:
                    note = "Your number isn't a member of this group"
                elif r["id"] in existing_ids or r["id"] in existing:
                    note = "Already added"
                else:
                    note = "Ready to add"
                rows.append({"add": note == "Ready to add", "project_name": r.get("name", ""),
                             "group": r.get("name", ""), "members": r.get("size"), "note": note,
                             "id": r.get("id", "")})
            edited = st.data_editor(
                pd.DataFrame(rows), hide_index=True, key="resolve_editor",
                disabled=["group", "members", "note"],
                column_config={
                    "add": st.column_config.CheckboxColumn("Add"),
                    "project_name": st.column_config.TextColumn("Name (you can edit)"),
                    "group": "WhatsApp group", "members": "Members", "note": "Check", "id": None,
                },
            )
            kind, cat = add_as("links")
            if st.button("Add selected groups", type="primary", key="add_links"):
                chosen = edited[edited["add"] & (edited["note"] == "Ready to add")]
                if chosen.empty:
                    st.warning("Tick at least one group marked “Ready to add”.")
                else:
                    add_groups(list(zip(chosen["project_name"], chosen["id"])), kind, cat)
                    st.session_state.pop("resolved", None)
                    st.rerun()

    with t2:
        if not ready:
            st.info("Connect WhatsApp first to list your groups.")
        else:
            groups, err = bot("GET", "/groups", timeout=60)
            if err:
                st.error(err)
            else:
                options = sorted((g for g in groups if g["id"] not in existing_ids and g["id"] not in existing),
                                 key=lambda g: g["name"].lower())
                label = {g["id"]: f"{g['name']}" + (f"  ({g['size']} members)" if g["size"] else "") for g in options}
                names = {g["id"]: g["name"] for g in options}
                sel = st.multiselect("Your WhatsApp groups that aren't added yet", [g["id"] for g in options],
                                     format_func=label.get)
                kind, cat = add_as("pick")
                if st.button("Add selected groups", disabled=not sel, type="primary", key="add_pick"):
                    add_groups([(names[i], i) for i in sel], kind, cat)
                    st.rerun()

    with t3:
        st.caption("Rename projects, add team names, change access codes, or delete rows "
                   "(select a row and press Delete). Don't edit the WhatsApp group column.")
        edited = st.data_editor(projects, num_rows="dynamic", hide_index=True, key="projects_editor",
                                column_config={"whatsapp_group": st.column_config.TextColumn("WhatsApp group (ID or link)")})
        if st.button("Save projects"):
            ids = edited["project_id"].fillna("").str.strip()
            codes = edited["access_code"].fillna("").str.strip()
            if (ids == "").any() or ids.duplicated().any():
                st.error("Every project needs its own unique project ID.")
            elif (codes == "").any():
                st.error("Every project needs an access code.")
            else:
                save("projects", edited)
                if ready:
                    bot("POST", "/reload", timeout=120)
                st.session_state["flash"] = "Projects saved."
                st.rerun()

    with t4:
        if not extras:
            st.info("No other groups yet. Add them in the first two tabs and choose “Other group”.")
        else:
            st.caption("Groups for courses, committees, departments and so on. They receive messages, "
                       "meetings and task requests, but not plan reminders.")
            df = pd.DataFrame(extras)
            df["connected"] = df["connected"].map({True: "✅", False: "⚠️ not found"})
            edited = st.data_editor(df[["name", "category", "connected", "group_id"]], hide_index=True,
                                    key="extras_editor", disabled=["connected", "group_id"],
                                    column_config={"name": "Name", "category": "Category", "connected": "WhatsApp",
                                                   "group_id": None})
            c1, c2 = st.columns(2)
            if c1.button("Save names and categories", disabled=not ready):
                _, err = bot("POST", "/extra-groups", timeout=120, json={"groups": [
                    {"id": r.group_id, "name": r.name, "category": r.category} for r in edited.itertuples()]})
                st.session_state["flash"] = err or "Groups saved."
                st.rerun()
            names = dict(zip(df["group_id"], df["name"]))
            remove = c2.multiselect("Remove groups", list(names), format_func=names.get, key="extras_remove")
            if c2.button("Remove selected", disabled=not (remove and ready)):
                for gid in remove:
                    bot("DELETE", "/extra-groups/" + urllib.parse.quote(gid, safe=""), timeout=120)
                st.session_state["flash"] = f"Removed {len(remove)} group(s). The WhatsApp groups themselves are untouched."
                st.rerun()


def page_plan():
    st.title("🗓️ Plan")
    flash()
    st.caption("One task list for all projects. Dates as YYYY-MM-DD. Keep task IDs fixed once students start.")
    plan = st.data_editor(load("plan"), num_rows="dynamic", hide_index=True, key="plan_editor")
    if st.button("Save plan", type="primary"):
        bad = pd.to_datetime(plan["due_date"], format="%Y-%m-%d", errors="coerce").isna()
        ids = plan["task_id"].fillna("").str.strip()
        if (ids == "").any() or ids.duplicated().any():
            st.error("Every task needs its own unique task ID.")
        elif bad.any():
            st.error("Fix these due dates (YYYY-MM-DD): " + ", ".join(plan.loc[bad, "task"].fillna("(no name)")))
        else:
            save("plan", plan)
            st.session_state["flash"] = "Plan saved."
            st.rerun()


def page_plan_reminders():
    st.title("⏰ Plan reminders")
    status = get_status()
    if not status:
        return
    mode_banner(status)
    preview, err = bot("GET", "/preview", timeout=60)
    if err:
        st.error(err)
        return
    due = [p for p in preview if p["message"]]
    st.caption(f"{len(due)} of {len(preview)} project teams need a reminder today. "
               "These are sent automatically on schedule; use the button to send them now.")
    for p in due:
        with st.expander(("✅ " if p["connected"] else "⚠️ ") + p["project_name"]):
            st.text(p["message"])
            if not p["connected"]:
                st.caption("This group isn't connected, so it will be skipped.")
    if st.button("Send plan reminders now", type="primary", disabled=not due):
        res, err = bot("POST", "/remind", json={})
        st.error(err) if err else st.success(sent_note(res, "Sending started."))


def page_messages():
    st.title("💬 Messages")
    flash()
    status, targets = load_targets()
    if not status:
        return
    mode_banner(status)
    ids = target_picker(targets, "msg")
    text = st.text_area("Message", height=170,
                        placeholder="Example: Dear students, the lab is closed tomorrow. Lectures continue online.")
    when = st.radio("When", ["Send now", "Schedule for later"], horizontal=True)
    send_at = pick_datetime("msg", time(9, 0)) if when == "Schedule for later" else ""
    if st.button("Schedule message" if send_at else "Send message", type="primary",
                 disabled=not (ids and text.strip())):
        if send_at and send_at <= now_local().strftime("%Y-%m-%d %H:%M"):
            st.error("Choose a time in the future.")
        else:
            res, err = bot("POST", "/send", json={"targets": ids, "text": text.strip(), "send_at": send_at})
            if err:
                st.error(err)
            else:
                st.session_state["flash"] = (f"Message {res['scheduled']} scheduled for {send_at}." if send_at
                                             else sent_note(res, f"Sending to {res['queued']} group(s)."))
                st.rerun()

    rows, _ = bot("GET", "/scheduled")
    rows = rows or []
    names = {t["id"]: t["name"] for t in targets}
    pending = sorted((r for r in rows if r["status"] == "pending"), key=lambda r: r["send_at"])
    st.subheader("Scheduled messages")
    if not pending:
        st.caption("Nothing scheduled.")
    for r in pending:
        with st.container(border=True):
            to = [names.get(i, "unknown group") for i in r["targets"].split(";") if i]
            st.markdown(f"**{r['send_at']}** · {r['msg_id']} → {', '.join(to)}")
            st.text(r["text"])
            if st.button("Cancel", key=f"cancel_{r['msg_id']}"):
                bot("POST", f"/scheduled/{r['msg_id']}/cancel")
                st.session_state["flash"] = f"Message {r['msg_id']} cancelled."
                st.rerun()
    done = [r for r in rows if r["status"] != "pending"]
    if done:
        with st.expander("Sent, missed and cancelled"):
            st.dataframe(pd.DataFrame(done)[["msg_id", "send_at", "status", "text"]], hide_index=True)


REMINDER_CHOICES = {"1 day before": 1440, "3 hours before": 180, "1 hour before": 60, "15 minutes before": 15}


def calendar_link(a, minutes=60):
    start = datetime.strptime(a["when"], "%Y-%m-%d %H:%M")
    end = start + timedelta(minutes=minutes)
    q = {"action": "TEMPLATE", "text": a["title"], "dates": f"{start:%Y%m%dT%H%M%S}/{end:%Y%m%dT%H%M%S}",
         "ctz": TZ, "location": a.get("place", ""), "details": a.get("notes", "")}
    return "https://calendar.google.com/calendar/render?" + urllib.parse.urlencode(q)


def page_appointments():
    st.title("📅 Appointments")
    flash()
    status, targets = load_targets()
    if not status:
        return
    mode_banner(status)

    with st.expander("➕ New appointment", expanded=True):
        title = st.text_input("Title", placeholder="Midterm review meeting")
        when = pick_datetime("appt", time(10, 0))
        place = st.text_input("Place or meeting link", placeholder="Hall 3, or https://meet.google.com/…")
        notes = st.text_area("Notes (optional)", placeholder="Bring your slides and a working demo.", height=90)
        ids = target_picker(targets, "appt")
        rem = st.multiselect("Automatic reminders", list(REMINDER_CHOICES), default=["1 day before", "1 hour before"])
        announce = st.checkbox("Announce it in the groups now", value=True)
        if st.button("Create appointment", type="primary", disabled=not (title.strip() and ids)):
            if when <= now_local().strftime("%Y-%m-%d %H:%M"):
                st.error("Choose a time in the future.")
            else:
                res, err = bot("POST", "/appointments", json={
                    "title": title, "when": when, "place": place, "notes": notes, "targets": ids,
                    "reminders": [REMINDER_CHOICES[r] for r in rem], "announce": announce})
                if err:
                    st.error(err)
                else:
                    st.session_state["flash"] = f"Appointment {res['appt_id']} created. " + (
                        sent_note(res, "Announcement is on its way.") if announce else "")
                    st.rerun()

    rows, err = bot("GET", "/appointments")
    rows = rows or []
    now_s = now_local().strftime("%Y-%m-%d %H:%M")
    upcoming = sorted((a for a in rows if a["status"] == "active" and a["when"] >= now_s), key=lambda a: a["when"])
    st.subheader("Upcoming")
    if not upcoming:
        st.caption("No upcoming appointments.")
    for a in upcoming:
        with st.container(border=True):
            yes = sum(1 for t in a["targets"] if t["content"] == "attending")
            no = sum(1 for t in a["targets"] if t["content"] == "not attending")
            st.markdown(f"**{a['appt_id']} · {a['title']}**  \n🗓️ {a['when']}" + (f"  ·  📍 {a['place']}" if a["place"] else ""))
            st.caption(f"{len(a['targets'])} group(s) · 👍 {yes} attending · 👎 {no} can't attend · "
                       f"reminders already sent: {a['sent'] or 'none'}")
            answers_table(a, "Answer")
            c1, c2, c3 = st.columns(3)
            c1.link_button("Add to my Google Calendar", calendar_link(a))
            notify = c2.checkbox("Tell the groups", value=True, key=f"notify_{a['appt_id']}")
            if c3.button("Cancel appointment", key=f"cancel_{a['appt_id']}"):
                res, err = bot("POST", f"/appointments/{a['appt_id']}/cancel", json={"notify": notify})
                st.session_state["flash"] = err or f"Appointment {a['appt_id']} cancelled."
                st.rerun()
    past = [a for a in rows if a not in upcoming]
    if past:
        with st.expander("Past and cancelled"):
            st.dataframe(pd.DataFrame(past)[["appt_id", "title", "when", "place", "status"]], hide_index=True)


TASK_REMINDERS = {"1 day before the deadline": 1440, "12 hours before": 720, "3 hours before": 180, "No reminder": 0}


def page_requests():
    st.title("📝 Task requests")
    flash()
    status, targets = load_targets()
    if not status:
        return
    mode_banner(status)
    st.caption("Ask groups to hand something in. They reply in the group with `!submit R01 <link or answer>`, "
               "and you see here who submitted and who didn't.")

    with st.expander("➕ New task request", expanded=True):
        title = st.text_input("Task", placeholder="Upload your literature review draft")
        details = st.text_area("Details (optional)", height=100,
                               placeholder="At least 10 references, IEEE format, as a Google Drive link.")
        due = pick_datetime("req", time(23, 45), label="Deadline date")
        ids = target_picker(targets, "req")
        rem = st.selectbox("Remind groups that haven't submitted", list(TASK_REMINDERS))
        if st.button("Send task request", type="primary", disabled=not (title.strip() and ids)):
            if due <= now_local().strftime("%Y-%m-%d %H:%M"):
                st.error("Choose a deadline in the future.")
            else:
                res, err = bot("POST", "/requests", json={"title": title, "details": details, "due": due,
                                                          "targets": ids, "remind_before": TASK_REMINDERS[rem]})
                if err:
                    st.error(err)
                else:
                    st.session_state["flash"] = sent_note(res, f"Task {res['req_id']} sent.")
                    st.rerun()

    rows, _ = bot("GET", "/requests")
    rows = sorted(rows or [], key=lambda r: (r["status"] != "active", r["due"]))
    now_s = now_local().strftime("%Y-%m-%d %H:%M")
    if not rows:
        st.caption("No task requests yet.")
    for r in rows:
        got = sum(t["answered"] for t in r["targets"])
        total = len(r["targets"])
        badge = "🔒 closed" if r["status"] != "active" else ("⌛ deadline passed" if r["due"] < now_s else "🟢 open")
        with st.expander(f"{r['req_id']} · {r['title']} — {got}/{total} submitted · due {r['due']} · {badge}",
                         expanded=r["status"] == "active" and got < total):
            if r["details"]:
                st.caption(r["details"])
            st.progress(got / total if total else 0.0)
            answers_table(r, "Submission")
            if r["status"] == "active":
                c1, c2 = st.columns(2)
                if c1.button("Remind groups that haven't submitted", key=f"rem_{r['req_id']}", disabled=got == total):
                    res, err = bot("POST", f"/requests/{r['req_id']}/remind", json={})
                    st.session_state["flash"] = err or sent_note(res, f"Reminding {res['queued']} group(s).")
                    st.rerun()
                if c2.button("Close task", key=f"close_{r['req_id']}"):
                    bot("POST", f"/requests/{r['req_id']}/close", json={})
                    st.session_state["flash"] = f"Task {r['req_id']} closed; later submissions won't be accepted."
                    st.rerun()


def page_activity():
    st.title("📋 Digest & activity")
    status, err = bot("GET", "/status")
    if status and status["state"] == "ready":
        digest, err = bot("GET", "/digest", timeout=60)
        if digest:
            st.subheader("Today's digest")
            st.text(digest["text"])
            if st.button("Send this digest to my WhatsApp"):
                _, err = bot("GET", "/digest", params={"send": "1"}, timeout=60)
                st.error(err) if err else st.success("Sent to your “Message yourself” chat.")
    elif err == "offline":
        st.info("The bot isn't running, so the live digest and event log aren't available.")

    st.subheader("Group activity (last 7 days)")
    msgs = load("messages")
    if msgs.empty:
        st.info("No group messages recorded yet. They appear here about a minute after people write.")
    else:
        msgs["ts"] = pd.to_datetime(msgs["timestamp"], utc=True, errors="coerce")
        week = msgs[(msgs["ts"] >= pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=7)) & (msgs["author"] != "Supervisor")]
        if week.empty:
            st.info("No messages from students in the last 7 days.")
        else:
            summary = week.groupby("group").agg(
                messages=("text", "size"), people=("author", "nunique"), last=("ts", "max")).reset_index()
            summary["last"] = summary["last"].dt.tz_convert(TZ).dt.strftime("%a %d %b %H:%M")
            st.dataframe(summary.sort_values("messages"), hide_index=True,
                         column_config={"group": "Group", "messages": "Messages",
                                        "people": "People who wrote", "last": "Last message"})
            targets, _ = bot("GET", "/targets") if status and status["state"] == "ready" else (None, None)
            if targets:
                quiet = [t["name"] for t in targets if t["name"] not in set(summary["group"])]
                if quiet:
                    st.warning("😶 No messages this week: " + ", ".join(quiet))

        pick = st.selectbox("Recent messages from", ["All groups"] + sorted(msgs["group"].unique()))
        recent = msgs.sort_values("ts", ascending=False)
        if pick != "All groups":
            recent = recent[recent["group"] == pick]
        recent = recent.head(50).copy()
        recent["time"] = recent["ts"].dt.tz_convert(TZ).dt.strftime("%d %b %H:%M")
        st.dataframe(recent[["time", "group", "author", "text", "has_media"]], hide_index=True,
                     column_config={"time": "Time", "group": "Group", "author": "From",
                                    "text": "Message", "has_media": "File/photo"})

    events, err = bot("GET", "/events")
    if events:
        with st.expander("Bot event log"):
            st.dataframe(pd.DataFrame(events), hide_index=True,
                         column_config={"time": "Time", "text": "Event"})


# ---------------------------------------------------------------- navigation
PAGES = {
    "🔌 Connection": page_connection,
    "👥 Groups": page_groups,
    "💬 Messages": page_messages,
    "📅 Appointments": page_appointments,
    "📝 Task requests": page_requests,
    "🗓️ Plan": page_plan,
    "⏰ Plan reminders": page_plan_reminders,
    "📋 Digest & activity": page_activity,
}
choice = st.sidebar.radio("Control panel", list(PAGES))
st.sidebar.caption("Data: Google Sheets" if use_sheets() else "Data: local CSV files")
PAGES[choice]()
