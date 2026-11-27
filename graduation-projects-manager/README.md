# Graduation Projects Manager

| Folder | What it is | Where it runs |
|---|---|---|
| `gp-tracker/app.py` | Student tracker: teams log in, mark plan tasks, add links; supervisor dashboard | Streamlit Community Cloud |
| `gp-tracker/control_panel.py` | WhatsApp control panel: groups, messages, appointments, task requests | Your PC (talks to the bot) |
| `gp-whatsapp-bot/` | WhatsApp bot (Node.js) linked to your number | Your PC, always on |

All three share one Google Sheet, so the online tracker and the bot on your PC see the same data.

## Deploy the tracker
share.streamlit.io → Create app → this repo → branch `main` → main file `gp-tracker/app.py`
→ Advanced settings → paste your secrets (see `gp-tracker/.streamlit/secrets.toml.example`) → Deploy.

## Run the bot and control panel on your PC
```bash
cd gp-whatsapp-bot && npm install && npm start
cd gp-tracker && pip install -r requirements.txt && streamlit run control_panel.py --server.address 127.0.0.1
```
More detail: `gp-tracker/README.md` and `gp-whatsapp-bot/README.md`.
