// Reads and writes the same data the Streamlit tracker uses:
// a Google Sheet (tabs: plan, projects, progress, messages) or local CSV files.
import fs from 'node:fs';
import path from 'node:path';
import { parse } from 'csv-parse/sync';
import { stringify } from 'csv-stringify/sync';
import { GoogleSpreadsheet } from 'google-spreadsheet';
import { JWT } from 'google-auth-library';

export const HEADERS = {
  plan: ['task_id', 'week', 'task', 'due_date', 'description'],
  projects: ['project_id', 'project_name', 'team', 'access_code', 'whatsapp_group'],
  progress: ['project_id', 'task_id', 'status', 'link', 'note', 'updated_at'],
  messages: ['timestamp', 'project_id', 'group', 'author', 'text', 'has_media'],
  groups: ['group_id', 'name', 'category', 'added_at'],
  scheduled: ['msg_id', 'send_at', 'targets', 'text', 'status', 'created_at'],
  appointments: ['appt_id', 'title', 'when', 'place', 'notes', 'targets', 'reminders', 'sent', 'status', 'created_at'],
  requests: ['req_id', 'title', 'details', 'due', 'targets', 'remind_before', 'reminded', 'status', 'created_at'],
  responses: ['ref_id', 'group_id', 'group', 'author', 'content', 'link', 'timestamp'],
};

const clean = (name, obj) =>
  Object.fromEntries(HEADERS[name].map((h) => [h, String(obj[h] ?? '').trim()]));

export function createStore({ sheetId, credentialsPath, dataDir }) {
  return sheetId ? sheetStore(sheetId, credentialsPath) : csvStore(dataDir);
}

function csvStore(dir) {
  const file = (n) => path.join(dir, `${n}.csv`);
  const read = async (n) => {
    if (!fs.existsSync(file(n))) return [];
    const rows = parse(fs.readFileSync(file(n), 'utf8'), { columns: true, skip_empty_lines: true, bom: true });
    return rows.map((r) => clean(n, r));
  };
  return {
    mode: `local CSV files in ${path.resolve(dir)}`,
    read,
    async upsertProgress(rec) {
      const rows = (await read('progress')).filter(
        (r) => !(r.project_id === rec.project_id && r.task_id === rec.task_id));
      rows.push(clean('progress', rec));
      fs.writeFileSync(file('progress'), stringify(rows, { header: true, columns: HEADERS.progress }));
    },
    async write(name, rows) {
      const body = rows.length ? stringify(rows.map((r) => clean(name, r)), { header: true, columns: HEADERS[name] })
        : `${HEADERS[name].join(',')}\n`;
      fs.writeFileSync(file(name), body);
    },
    async append(name, recs) {
      const f = file(name);
      const header = !fs.existsSync(f);
      fs.appendFileSync(f, stringify(recs.map((r) => clean(name, r)), { header, columns: HEADERS[name] }));
    },
    async appendMessages(recs) { return this.append('messages', recs); },
  };
}

function sheetStore(sheetId, credentialsPath) {
  const creds = JSON.parse(fs.readFileSync(credentialsPath, 'utf8'));
  const auth = new JWT({
    email: creds.client_email,
    key: creds.private_key,
    scopes: ['https://www.googleapis.com/auth/spreadsheets'],
  });
  const doc = new GoogleSpreadsheet(sheetId, auth);
  let info = null;
  const tab = async (name) => {
    info ??= doc.loadInfo();
    await info;
    return doc.sheetsByTitle[name] ?? doc.addSheet({ title: name, headerValues: HEADERS[name] });
  };
  return {
    mode: 'Google Sheet',
    async read(name) {
      const rows = await (await tab(name)).getRows();
      return rows.map((r) => clean(name, r.toObject()));
    },
    async upsertProgress(rec) {
      const sheet = await tab('progress');
      const rows = await sheet.getRows();
      const row = rows.find((r) => r.get('project_id') === rec.project_id && r.get('task_id') === rec.task_id);
      if (row) { row.assign(clean('progress', rec)); await row.save(); }
      else await sheet.addRow(clean('progress', rec));
    },
    async write(name, rows) {
      const sheet = await tab(name);
      await sheet.clear();
      await sheet.setHeaderRow(HEADERS[name]);
      if (rows.length) await sheet.addRows(rows.map((r) => clean(name, r)));
    },
    async append(name, recs) {
      await (await tab(name)).addRows(recs.map((r) => clean(name, r)));
    },
    async appendMessages(recs) { return this.append('messages', recs); },
  };
}
