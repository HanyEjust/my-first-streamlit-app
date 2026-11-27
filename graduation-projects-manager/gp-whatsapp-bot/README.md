# Graduation Projects WhatsApp Bot

Links to your WhatsApp (like WhatsApp Web) and manages your project groups and any other groups
(courses, committees, departments). Everything is controlled from the Streamlit control panel
(`gp-tracker/control_panel.py`): messages now or scheduled, appointments with RSVPs and reminders,
task requests with submission tracking, and plan reminders for project groups.

What group members can type:
- `!submit R03 <link or answer>`: hand in a requested task (or attach a file with this caption)
- `!ok A02` / `!no A02`: confirm or decline a meeting
- `!help`: list the commands

Project groups also get:
- Posts reminders into each group when tasks are overdue or due within 3 days (9 AM, Sun–Thu)
- Students update progress from the group: `!done T03 <link>`, `!progress T03 <note>`, `!tasks`, `!help`
- Logs group activity and sends **you** a daily digest in your "Message yourself" chat
- Shares the same data (Google Sheet or CSV) as the Streamlit tracker

> ⚠️ This uses an unofficial connection and breaks WhatsApp's terms of service.
> Your number could be restricted or banned. Keep the message volume low.

## Setup (Windows, macOS or Linux)
1. Install **Node.js 20 LTS** from nodejs.org.
2. In this folder run `npm install` (this also downloads a Chromium browser, about 150 MB).
3. Copy `.env.example` to `.env` and fill in your name, the app URL and the Sheet ID
   (the long code in the Google Sheet's URL). Put the service account JSON key here as `service-account.json`.
4. In the tracker's **projects** table, set `whatsapp_group` to the group's invite link (or its exact name). Your number must already be a member of each group.
5. Run `npm start` and scan the QR code: WhatsApp → Settings → Linked devices → Link a device.
   You only scan once; the login is saved in `.wwebjs_auth/`.

## Test first
`DRY_RUN=true` (default) sends every reminder to your own "Message yourself" chat, labelled with the group it would go to.
Run `npm run remind-now` to see them immediately. When they look right, set `DRY_RUN=false` and restart.

## Commands in your "Message yourself" chat
- `!remind`: send today's reminders now
- `!digest`: send the digest now
- `!groups`: reconnect the groups and report any group names it can't find

## Keep it running
Leave the terminal window open and stop the PC from sleeping (Settings → Power → Sleep: Never).
Optional auto-restart: `npm install -g pm2`, then `pm2 start bot.js --name gp-bot`.
If WhatsApp logs the bot out, run `npm start` again and scan a new QR code.
