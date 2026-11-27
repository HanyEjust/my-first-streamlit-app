# Graduation Projects Tracker

One plan for all teams. Students mark tasks and upload links to their work.
Each morning the supervisor opens the **Daily digest** and taps **Send on WhatsApp**
for every team that is overdue or close to a deadline.

## 1. Try it on your computer
```bash
pip install -r requirements.txt
streamlit run app.py
```
Without secrets it runs in demo mode with the CSV files in `data/`.
Supervisor password in demo mode: `admin`.

## 2. Put in your real plan
Supervisor → **Plan & projects**: edit tasks and dates (YYYY-MM-DD), the 11 project
names, team members, access codes, and WhatsApp group names. Or edit the CSV files directly.

## 3. Permanent storage with Google Sheets (needed on Streamlit Cloud)
Streamlit Cloud wipes local files when the app restarts, so the online version keeps data in a Google Sheet.
1. Create a Google Sheet with three tabs named exactly `plan`, `projects`, `progress`.
   Paste each CSV from `data/` into its tab (header row included).
2. In Google Cloud Console: create a project → enable **Google Sheets API** →
   create a **service account** → create a JSON key.
3. Share the Google Sheet with the service account's email (Editor).
4. Fill `.streamlit/secrets.toml` from `secrets.toml.example` using the JSON key values.

## 4. Deploy
Push this folder to GitHub (secrets.toml is git-ignored), then on share.streamlit.io
create an app from the repo, and paste your secrets in **App settings → Secrets**.

## 5. Daily routine
1. Open the app → Supervisor → **Daily digest**.
2. For each team listed, tap **Send on WhatsApp**, choose the group shown, and send.

Students should upload files to Google Drive, GitHub or OneDrive and paste the link,
because Streamlit Cloud can't store uploaded files permanently.

## WhatsApp control panel (runs on your PC)
The control panel (`control_panel.py`) lets you manage the WhatsApp bot from the browser:
scan the QR code, add project groups from invite links or from your group list, edit the plan,
send reminders or announcements, switch between test and live mode, and read the digest and group activity.

1. Start the bot: in the `gp-whatsapp-bot` folder run `npm start`.
2. In this folder run:
   ```bash
   pip install -r requirements.txt
   streamlit run control_panel.py --server.address 127.0.0.1
   ```
   `--server.address 127.0.0.1` keeps the panel private to your PC.
