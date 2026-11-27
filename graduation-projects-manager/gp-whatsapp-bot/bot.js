// WhatsApp group manager for graduation projects and other groups.
// Links to your WhatsApp like WhatsApp Web. Features: plan reminders for project groups,
// messages (now or scheduled), appointments with RSVPs and reminders, task requests with
// submission tracking, activity log, daily digest, and a local API for the Streamlit panel.
import 'dotenv/config';
import cron from 'node-cron';
import express from 'express';
import qrcode from 'qrcode-terminal';
import pkg from 'whatsapp-web.js';
import { createStore } from './storage.js';
import * as L from './logic.js';

const { Client, LocalAuth } = pkg;

const cfg = {
  dryRun: (process.env.DRY_RUN ?? 'true').toLowerCase() !== 'false',
  schedule: process.env.CRON_SCHEDULE || '0 9 * * 0-4',
  tz: process.env.TIMEZONE || 'Africa/Cairo',
  remindDays: Number(process.env.REMIND_DAYS || 3),
  supervisor: process.env.SUPERVISOR_NAME || 'Your supervisor',
  appUrl: process.env.APP_URL || '',
  port: Number(process.env.PANEL_PORT || 3001),
};

const store = createStore({
  sheetId: process.env.SHEET_ID,
  credentialsPath: process.env.GOOGLE_CREDENTIALS || './service-account.json',
  dataDir: process.env.DATA_DIR || '../gp-tracker/data',
});

const client = new Client({
  authStrategy: new LocalAuth({ dataPath: './.wwebjs_auth' }),
  puppeteer: { headless: true, args: ['--no-sandbox', '--disable-setuid-sandbox'] },
});

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const rand = (a, b) => a + Math.floor(Math.random() * (b - a));
const selfId = () => client.info.wid._serialized;
const norm = (s) => String(s ?? '').trim().toLowerCase();
const now = () => L.nowStamp(cfg.tz);
const splitIds = (s) => String(s || '').split(';').filter(Boolean);
const nextId = (rows, key, prefix) =>
  prefix + String(rows.reduce((m, r) => Math.max(m, parseInt(String(r[key]).slice(1), 10) || 0), 0) + 1).padStart(2, '0');

// Writes to the bot's own tables happen one at a time.
let lock = Promise.resolve();
const withLock = (fn) => { const p = lock.then(fn); lock = p.catch(() => {}); return p; };

const runtime = { state: 'starting', qr: null, me: '', dryRun: cfg.dryRun };
const events = [];
function logEvent(text) {
  const e = { time: now(), text };
  events.push(e);
  if (events.length > 300) events.shift();
  console.log(`[${e.time}] ${text}`);
}

// ---------------------------------------------------------------- groups
let groupToProject = new Map();   // group id -> project row
let projectToGroup = new Map();   // project_id -> group id
let groupNames = new Map();       // group id -> WhatsApp group name
let managed = new Map();          // group id -> { id, name, category, project_id }
let unmatched = [];

async function groupList() {
  return (await client.getChats()).filter((c) => c.isGroup).map((c) => ({
    id: c.id._serialized, name: c.name, size: c.participants?.length ?? null,
  }));
}

const inviteCode = (s) => (String(s).match(/chat\.whatsapp\.com\/(?:invite\/)?([A-Za-z0-9]{10,})/) || [])[1];

async function resolveInvite(code, groups) {
  try {
    const info = await client.getInviteInfo(code);
    const rawId = info?.id?._serialized ?? String(info?.id ?? '');
    const g = groups.find((x) => x.id === rawId)
      ?? groups.find((x) => info?.subject && norm(x.name) === norm(info.subject));
    return { code, ok: true, id: g?.id || rawId, name: info?.subject || g?.name || '',
             size: info?.size ?? g?.size ?? null, member: Boolean(g) };
  } catch {
    return { code, ok: false, error: 'Link is invalid, expired or was reset' };
  }
}

// Project groups come from the projects table (group ID, invite link or exact name);
// other groups come from the groups table (group ID).
async function connectGroups() {
  const [projects, extras] = await Promise.all([store.read('projects'), store.read('groups')]);
  const groups = await groupList();
  const byId = new Map(groups.map((g) => [g.id, g]));
  groupToProject = new Map(); projectToGroup = new Map(); groupNames = new Map(); managed = new Map(); unmatched = [];

  for (const e of extras) {
    const g = byId.get(e.group_id);
    if (!g) { unmatched.push(e.name || e.group_id); continue; }
    groupNames.set(g.id, g.name);
    managed.set(g.id, { id: g.id, name: e.name || g.name, category: e.category || 'Other', project_id: '' });
  }
  for (const p of projects) {
    const ref = p.whatsapp_group;
    let g = null;
    if (ref.endsWith('@g.us')) g = byId.get(ref);
    else if (inviteCode(ref)) {
      const r = await resolveInvite(inviteCode(ref), groups);
      if (r.ok && r.member) g = byId.get(r.id);
      await sleep(1000);
    } else if (ref) g = groups.find((c) => norm(c.name) === norm(ref));
    if (!g) { unmatched.push(p.project_name); continue; }
    groupToProject.set(g.id, p); projectToGroup.set(p.project_id, g.id); groupNames.set(g.id, g.name);
    managed.set(g.id, { id: g.id, name: p.project_name, category: 'Graduation project', project_id: p.project_id });
  }
  logEvent(`Connected to ${managed.size} groups (${projectToGroup.size} projects)`
    + (unmatched.length ? `; not found: ${unmatched.join(', ')}` : ''));
}

const groupLabel = (id) => managed.get(id)?.name || groupNames.get(id) || id;

// ---------------------------------------------------------------- sending (one job at a time)
const queue = [];
let busy = false;
function enqueue(job) {
  queue.push(job);
  if (!busy) runQueue();
}
async function runQueue() {
  busy = true;
  while (queue.length) {
    const job = queue.shift();
    try { await job(); } catch (e) { logEvent(`Send error: ${e.message}`); }
  }
  busy = false;
}

async function deliver(groupId, text, dryRun, isFirst) {
  if (dryRun) {
    await client.sendMessage(selfId(), `[TEST, would go to: ${groupNames.get(groupId)}]\n\n${text}`);
    await sleep(1500);
  } else {
    if (!isFirst) await sleep(rand(20000, 60000)); // human-like pause between groups
    await client.sendMessage(groupId, text);
  }
}

async function sendToGroups(ids, text, label, dryRun = runtime.dryRun) {
  let sent = 0;
  for (const id of ids) {
    if (!groupNames.has(id)) { logEvent(`${label}: skipped a group that isn't connected (${id})`); continue; }
    await deliver(id, text, dryRun, sent === 0);
    sent++;
    logEvent(`${label} ${dryRun ? '(test) ' : ''}→ ${groupLabel(id)}`);
  }
  return sent;
}

// ---------------------------------------------------------------- plan reminders & digest
async function loadStatus() {
  const [plan, projects, progress] = await Promise.all(['plan', 'projects', 'progress'].map((n) => store.read(n)));
  return L.buildStatus(plan, projects, progress, L.todayIn(cfg.tz), cfg.remindDays);
}

async function digestText(sent = 0, dryRun = runtime.dryRun) {
  const status = await loadStatus();
  const messages = await store.read('messages');
  return L.digestMessage(status, messages, { today: L.todayIn(cfg.tz), dryRun, sent, unmatched });
}

async function sendReminders(dryRun = runtime.dryRun) {
  await connectGroups();
  const status = await loadStatus();
  let sent = 0;
  for (const { project, tasks } of status) {
    const text = L.reminderMessage(project.project_name, tasks, cfg);
    const groupId = projectToGroup.get(project.project_id);
    if (!text || !groupId) continue;
    await deliver(groupId, text, dryRun, sent === 0);
    sent++;
    logEvent(`Plan reminder ${dryRun ? '(test) ' : ''}→ ${project.project_name}`);
  }
  await client.sendMessage(selfId(), await digestText(sent, dryRun));
  logEvent(`Plan reminders finished: ${sent} sent${dryRun ? ' (test mode)' : ''}`);
}

// ---------------------------------------------------------------- timed jobs (checked every minute)
async function tick() {
  if (runtime.state !== 'ready') return;
  const t = now();
  const jobs = [];
  await withLock(async () => {
    const sched = await store.read('scheduled');
    let changed = false;
    for (const m of sched) {
      if (m.status !== 'pending' || m.send_at > t) continue;
      changed = true;
      if (L.shiftLocal(m.send_at, 12 * 60) < t) { m.status = 'missed'; logEvent(`Scheduled message ${m.msg_id} missed (bot was off)`); continue; }
      m.status = 'sent';
      jobs.push(() => sendToGroups(splitIds(m.targets), m.text, `Scheduled message ${m.msg_id}`));
    }
    if (changed) await store.write('scheduled', sched);

    const appts = await store.read('appointments');
    changed = false;
    for (const a of appts) {
      if (a.status !== 'active' || a.when <= t) continue;
      const sent = new Set(splitIds(a.sent));
      const due = splitIds(a.reminders).filter((o) => !sent.has(o) && L.shiftLocal(a.when, -Number(o)) <= t);
      if (!due.length) continue;
      due.forEach((o) => sent.add(o));
      a.sent = [...sent].join(';');
      changed = true;
      const offset = Math.min(...due.map(Number)); // if several are due, send only the closest one
      jobs.push(() => sendToGroups(splitIds(a.targets), L.appointmentMessage(a, 'reminder', cfg.supervisor, offset), `Meeting reminder ${a.appt_id}`));
    }
    if (changed) await store.write('appointments', appts);

    const reqs = await store.read('requests');
    changed = false;
    let responses = null;
    for (const r of reqs) {
      const before = Number(r.remind_before);
      if (r.status !== 'active' || r.reminded === 'yes' || !before || r.due <= t) continue;
      if (L.shiftLocal(r.due, -before) > t) continue;
      responses ??= await store.read('responses');
      const done = new Set(responses.filter((x) => x.ref_id === r.req_id).map((x) => x.group_id));
      const missing = splitIds(r.targets).filter((id) => !done.has(id));
      r.reminded = 'yes';
      changed = true;
      if (missing.length) jobs.push(() => sendToGroups(missing, L.requestMessage(r, 'reminder', cfg.supervisor), `Task reminder ${r.req_id}`));
    }
    if (changed) await store.write('requests', reqs);
  });
  jobs.forEach((j) => enqueue(j));
}
setInterval(() => tick().catch((e) => logEvent(`Timer error: ${e.message}`)), 60000);

// ---------------------------------------------------------------- incoming messages
const logBuffer = [];
setInterval(async () => {
  if (!logBuffer.length) return;
  const batch = logBuffer.splice(0);
  try { await store.appendMessages(batch); } catch (e) { console.error('Log save failed:', e.message); logBuffer.unshift(...batch); }
}, 60000);

async function handleProjectCommand(msg, cmd, body, project, author) {
  if (cmd === '!tasks') {
    const entry = (await loadStatus()).find((s) => s.project.project_id === project.project_id);
    return msg.reply(L.tasksMessage(project.project_name, entry.tasks));
  }
  const m = body.match(/^!(done|progress)\s+(\S+)\s*([\s\S]*)$/i);
  if (!m) return msg.reply(`${L.BOT_MARK} Write it like this: ${cmd} T03 <link> <note>`);
  const plan = await store.read('plan');
  const task = plan.find((t) => t.task_id.toLowerCase() === m[2].toLowerCase());
  if (!task) return msg.reply(`${L.BOT_MARK} There's no task ${m[2]} in the plan. Send !tasks to see the task IDs.`);
  const rest = m[3].trim();
  const newLink = (rest.match(/https?:\/\/\S+/) ?? [''])[0];
  const note = rest.replace(newLink, '').trim();
  const done = cmd === '!done';
  if (done && !newLink) return msg.reply(`${L.BOT_MARK} Add a link to your work, e.g. !done ${task.task_id} https://drive.google.com/...`);
  const old = (await store.read('progress')).find((r) => r.project_id === project.project_id && r.task_id === task.task_id);
  await store.upsertProgress({
    project_id: project.project_id, task_id: task.task_id, status: done ? 'Done' : 'In progress',
    link: newLink || old?.link || '', note: `${note || 'via WhatsApp'} (${author})`, updated_at: now(),
  });
  logEvent(`${project.project_name}: ${task.task_id} → ${done ? 'Done' : 'In progress'} (${author})`);
  return msg.reply(`${L.BOT_MARK} ✅ Saved: ${task.task_id} ${task.task} → ${done ? 'Done' : 'In progress'}`);
}

async function handleCommand(msg, chat, author) {
  const body = msg.body.trim();
  const cmd = body.split(/\s+/)[0].toLowerCase();
  const gid = chat.id._serialized;
  const project = groupToProject.get(gid);

  if (cmd === '!help') return msg.reply(L.HELP);

  if (['!tasks', '!done', '!progress'].includes(cmd)) {
    if (!project) return msg.reply(`${L.BOT_MARK} ${cmd} only works in graduation project groups.`);
    return handleProjectCommand(msg, cmd, body, project, author);
  }

  if (cmd === '!submit') {
    const m = body.match(/^!submit\s+(\S+)\s*([\s\S]*)$/i);
    if (!m) return msg.reply(`${L.BOT_MARK} Write it like this: !submit R03 <link or short answer>`);
    const r = (await store.read('requests')).find((x) => x.req_id.toLowerCase() === m[1].toLowerCase());
    if (!r || !splitIds(r.targets).includes(gid)) return msg.reply(`${L.BOT_MARK} There's no task ${m[1]} for this group.`);
    if (r.status !== 'active') return msg.reply(`${L.BOT_MARK} Task ${r.req_id} is closed.`);
    let content = m[2].trim();
    if (!content && msg.hasMedia) content = '📎 file sent in the group';
    if (!content) return msg.reply(`${L.BOT_MARK} Add a link or a short answer after !submit ${r.req_id}`);
    const link = (content.match(/https?:\/\/\S+/) ?? [''])[0];
    const t = now();
    await withLock(() => store.append('responses', [{ ref_id: r.req_id, group_id: gid, group: chat.name, author,
      content: content.slice(0, 1000), link, timestamp: t }]));
    logEvent(`${groupLabel(gid)} submitted ${r.req_id} (${author})`);
    return msg.reply(`${L.BOT_MARK} ✅ Received task ${r.req_id}${t > r.due ? ' (after the deadline)' : ''}. Thank you, ${author}.`);
  }

  if (cmd === '!ok' || cmd === '!no') {
    const id = body.split(/\s+/)[1] || '';
    const a = (await store.read('appointments')).find((x) => x.appt_id.toLowerCase() === id.toLowerCase());
    if (!a || !splitIds(a.targets).includes(gid)) return msg.reply(`${L.BOT_MARK} There's no meeting ${id || '(ID missing)'} for this group. Example: ${cmd} A01`);
    if (a.status !== 'active') return msg.reply(`${L.BOT_MARK} Meeting ${a.appt_id} was cancelled.`);
    const answer = cmd === '!ok' ? 'attending' : 'not attending';
    await withLock(() => store.append('responses', [{ ref_id: a.appt_id, group_id: gid, group: chat.name, author,
      content: answer, link: '', timestamp: now() }]));
    logEvent(`${groupLabel(gid)}: ${author} ${answer} ${a.appt_id}`);
    return msg.reply(`${L.BOT_MARK} 👍 Noted: ${author} is ${answer} (${a.title}, ${L.fmtWhen(a.when)}).`);
  }
}

async function handleSupervisorCommand(msg) {
  const cmd = msg.body.trim().toLowerCase();
  if (cmd === '!digest') return client.sendMessage(selfId(), await digestText());
  if (cmd === '!remind') return enqueue(() => sendReminders());
  if (cmd === '!groups') {
    await connectGroups();
    return client.sendMessage(selfId(), `${L.BOT_MARK} Connected to ${managed.size} groups.`
      + (unmatched.length ? `\nNot found: ${unmatched.join(', ')}` : ''));
  }
}

client.on('message_create', async (msg) => {
  try {
    if (msg.fromMe && msg.body.startsWith(L.BOT_MARK)) return;
    if (msg.fromMe && msg.body.startsWith('[TEST, would go to:')) return;
    const chat = await msg.getChat();
    if (msg.fromMe && chat.id._serialized === selfId()) return await handleSupervisorCommand(msg);
    if (!chat.isGroup || !managed.has(chat.id._serialized)) return;

    let author = 'Supervisor';
    if (!msg.fromMe) {
      const c = await msg.getContact();
      author = c.pushname || c.name || c.number;
    }
    logBuffer.push({
      timestamp: new Date().toISOString(), project_id: managed.get(chat.id._serialized).project_id,
      group: groupLabel(chat.id._serialized), author, text: msg.body.slice(0, 500), has_media: msg.hasMedia ? 'yes' : 'no',
    });
    if (msg.body.trim().startsWith('!')) await handleCommand(msg, chat, author);
  } catch (e) {
    console.error('Message handling error:', e.message);
  }
});

// ---------------------------------------------------------------- WhatsApp lifecycle
client.on('qr', (qr) => {
  runtime.state = 'qr';
  runtime.qr = qr;
  console.log('\nScan in WhatsApp → Settings → Linked devices → Link a device (or open the control panel):\n');
  qrcode.generate(qr, { small: true });
});

let scheduled = false;
client.on('ready', async () => {
  runtime.state = 'ready';
  runtime.qr = null;
  runtime.me = `${client.info.pushname || ''} (+${client.info.wid.user})`.trim();
  logEvent(`WhatsApp connected as ${runtime.me}. Data: ${store.mode}. Mode: ${runtime.dryRun ? 'test' : 'live'}`);
  await connectGroups();
  if (!scheduled) {
    cron.schedule(cfg.schedule, () => enqueue(() => sendReminders()), { timezone: cfg.tz });
    scheduled = true;
    logEvent(`Automatic plan reminders scheduled: "${cfg.schedule}" (${cfg.tz})`);
  }
  if (process.argv.includes('--now')) enqueue(() => sendReminders());
  tick().catch((e) => logEvent(`Timer error: ${e.message}`));
});

client.on('auth_failure', (m) => { runtime.state = 'disconnected'; logEvent(`Login failed: ${m}`); });
client.on('disconnected', (reason) => {
  runtime.state = 'disconnected';
  logEvent(`WhatsApp disconnected (${reason}). Restart the bot with: npm start`);
  setTimeout(() => process.exit(1), 1000);
});

// ---------------------------------------------------------------- local API for the control panel
const api = express();
api.use(express.json({ limit: '1mb' }));
const ready = (req, res, next) =>
  runtime.state === 'ready' ? next() : res.status(503).json({ error: 'WhatsApp is not connected yet' });
const wrap = (fn) => (req, res) => fn(req, res).catch((e) => res.status(500).json({ error: e.message }));
const bad = (res, error) => res.status(400).json({ error });
const cleanTargets = (ids) => [...new Set((ids || []).map(String))].filter((id) => managed.has(id));

api.get('/status', (req, res) => res.json({
  state: runtime.state, qr: runtime.qr, me: runtime.me, dryRun: runtime.dryRun,
  connected: [...projectToGroup.entries()].map(([project_id, id]) => ({ project_id, group_id: id, group_name: groupNames.get(id) })),
  groups_connected: managed.size, unmatched, busy, queued: queue.length, schedule: cfg.schedule, tz: cfg.tz, now: now(),
}));

api.post('/settings', (req, res) => {
  if (typeof req.body.dryRun === 'boolean') {
    runtime.dryRun = req.body.dryRun;
    logEvent(`Mode changed to ${runtime.dryRun ? 'test' : 'LIVE'}`);
  }
  res.json({ dryRun: runtime.dryRun });
});

api.post('/reload', ready, wrap(async (req, res) => {
  await connectGroups();
  res.json({ connected: managed.size, unmatched });
}));

api.get('/groups', ready, wrap(async (req, res) => res.json(await groupList())));
api.get('/targets', ready, (req, res) => res.json([...managed.values()]));

api.post('/resolve', ready, wrap(async (req, res) => {
  const codes = [...new Set((req.body.codes || []).map(String))].slice(0, 30);
  const groups = await groupList();
  const out = [];
  for (const code of codes) { out.push(await resolveInvite(code, groups)); await sleep(1000); }
  res.json(out);
}));

// Other (non-project) groups
api.get('/extra-groups', wrap(async (req, res) => {
  const rows = await store.read('groups');
  res.json(rows.map((r) => ({ ...r, connected: managed.has(r.group_id) })));
}));
api.post('/extra-groups', ready, wrap(async (req, res) => {
  const incoming = (req.body.groups || []).filter((g) => g.id);
  await withLock(async () => {
    const rows = await store.read('groups');
    for (const g of incoming) {
      const row = rows.find((r) => r.group_id === g.id);
      const data = { group_id: g.id, name: String(g.name || '').trim() || groupNames.get(g.id) || g.id,
                     category: String(g.category || 'Other').trim() || 'Other' };
      if (row) Object.assign(row, data); else rows.push({ ...data, added_at: now() });
    }
    await store.write('groups', rows);
  });
  await connectGroups();
  res.json({ saved: incoming.length });
}));
api.delete('/extra-groups/:id', ready, wrap(async (req, res) => {
  await withLock(async () => store.write('groups', (await store.read('groups')).filter((r) => r.group_id !== req.params.id)));
  await connectGroups();
  res.json({ removed: req.params.id });
}));

// Messages: now or scheduled
api.post('/send', ready, wrap(async (req, res) => {
  const text = String(req.body.text || '').trim();
  const targets = cleanTargets(req.body.targets);
  if (!text || !targets.length) return bad(res, 'Choose at least one connected group and write a message');
  const at = String(req.body.send_at || '');
  if (at) {
    if (!L.STAMP_RE.test(at) || at <= now()) return bad(res, 'The scheduled time must be in the future');
    const id = await withLock(async () => {
      const rows = await store.read('scheduled');
      const msgId = nextId(rows, 'msg_id', 'S');
      await store.write('scheduled', [...rows, { msg_id: msgId, send_at: at, targets: targets.join(';'), text, status: 'pending', created_at: now() }]);
      return msgId;
    });
    logEvent(`Message ${id} scheduled for ${at} to ${targets.length} group(s)`);
    return res.json({ scheduled: id, dryRun: runtime.dryRun });
  }
  enqueue(() => sendToGroups(targets, text, 'Message'));
  res.json({ queued: targets.length, dryRun: runtime.dryRun });
}));
api.get('/scheduled', wrap(async (req, res) => res.json(await store.read('scheduled'))));
api.post('/scheduled/:id/cancel', wrap(async (req, res) => {
  await withLock(async () => {
    const rows = await store.read('scheduled');
    rows.filter((r) => r.msg_id === req.params.id && r.status === 'pending').forEach((r) => { r.status = 'cancelled'; });
    await store.write('scheduled', rows);
  });
  res.json({ cancelled: req.params.id });
}));

// Who answered what (latest answer per group)
function latestByGroup(responses, refId) {
  const out = new Map();
  for (const r of responses.filter((x) => x.ref_id === refId).sort((a, b) => a.timestamp.localeCompare(b.timestamp))) out.set(r.group_id, r);
  return out;
}
const withAnswers = (row, idKey, responses) => {
  const latest = latestByGroup(responses, row[idKey]);
  return { ...row, targets: splitIds(row.targets).map((id) => {
    const r = latest.get(id);
    return { id, name: groupLabel(id), answered: Boolean(r), by: r?.author || '', at: r?.timestamp || '',
             content: r?.content || '', link: r?.link || '' };
  }) };
};

// Appointments
api.post('/appointments', ready, wrap(async (req, res) => {
  const b = req.body;
  const targets = cleanTargets(b.targets);
  const title = String(b.title || '').trim();
  if (!title || !targets.length) return bad(res, 'Give the meeting a title and choose at least one group');
  if (!L.STAMP_RE.test(String(b.when)) || b.when <= now()) return bad(res, 'The meeting time must be in the future');
  const reminders = [...new Set((b.reminders || []).map(Number).filter((n) => n > 0))].sort((x, y) => y - x);
  const appt = await withLock(async () => {
    const rows = await store.read('appointments');
    const a = { appt_id: nextId(rows, 'appt_id', 'A'), title, when: b.when, place: String(b.place || '').trim(),
      notes: String(b.notes || '').trim(), targets: targets.join(';'), reminders: reminders.join(';'),
      sent: '', status: 'active', created_at: now() };
    await store.write('appointments', [...rows, a]);
    return a;
  });
  logEvent(`Meeting ${appt.appt_id} created: ${title} at ${appt.when}`);
  if (b.announce !== false) enqueue(() => sendToGroups(targets, L.appointmentMessage(appt, 'new', cfg.supervisor), `Meeting ${appt.appt_id}`));
  res.json({ appt_id: appt.appt_id, dryRun: runtime.dryRun });
}));
api.get('/appointments', wrap(async (req, res) => {
  const [rows, responses] = await Promise.all([store.read('appointments'), store.read('responses')]);
  res.json(rows.map((a) => withAnswers(a, 'appt_id', responses)));
}));
api.post('/appointments/:id/cancel', ready, wrap(async (req, res) => {
  const appt = await withLock(async () => {
    const rows = await store.read('appointments');
    const a = rows.find((r) => r.appt_id === req.params.id && r.status === 'active');
    if (a) { a.status = 'cancelled'; await store.write('appointments', rows); }
    return a;
  });
  if (!appt) return bad(res, 'Meeting not found or already cancelled');
  if (req.body.notify) enqueue(() => sendToGroups(splitIds(appt.targets), L.appointmentMessage(appt, 'cancel', cfg.supervisor), `Cancellation ${appt.appt_id}`));
  logEvent(`Meeting ${appt.appt_id} cancelled`);
  res.json({ cancelled: appt.appt_id });
}));

// Task requests
api.post('/requests', ready, wrap(async (req, res) => {
  const b = req.body;
  const targets = cleanTargets(b.targets);
  const title = String(b.title || '').trim();
  if (!title || !targets.length) return bad(res, 'Give the task a title and choose at least one group');
  if (!L.STAMP_RE.test(String(b.due)) || b.due <= now()) return bad(res, 'The deadline must be in the future');
  const r = await withLock(async () => {
    const rows = await store.read('requests');
    const row = { req_id: nextId(rows, 'req_id', 'R'), title, details: String(b.details || '').trim(), due: b.due,
      targets: targets.join(';'), remind_before: String(Number(b.remind_before) || 0), reminded: '', status: 'active', created_at: now() };
    await store.write('requests', [...rows, row]);
    return row;
  });
  logEvent(`Task ${r.req_id} created: ${title}, due ${r.due}`);
  enqueue(() => sendToGroups(targets, L.requestMessage(r, 'new', cfg.supervisor), `Task ${r.req_id}`));
  res.json({ req_id: r.req_id, dryRun: runtime.dryRun });
}));
api.get('/requests', wrap(async (req, res) => {
  const [rows, responses] = await Promise.all([store.read('requests'), store.read('responses')]);
  res.json(rows.map((r) => withAnswers(r, 'req_id', responses)));
}));
api.post('/requests/:id/remind', ready, wrap(async (req, res) => {
  const [rows, responses] = await Promise.all([store.read('requests'), store.read('responses')]);
  const r = rows.find((x) => x.req_id === req.params.id);
  if (!r) return bad(res, 'Task not found');
  const done = latestByGroup(responses, r.req_id);
  const missing = splitIds(r.targets).filter((id) => !done.has(id));
  if (missing.length) enqueue(() => sendToGroups(missing, L.requestMessage(r, 'reminder', cfg.supervisor), `Task reminder ${r.req_id}`));
  res.json({ queued: missing.length, dryRun: runtime.dryRun });
}));
api.post('/requests/:id/close', wrap(async (req, res) => {
  await withLock(async () => {
    const rows = await store.read('requests');
    rows.filter((r) => r.req_id === req.params.id).forEach((r) => { r.status = 'closed'; });
    await store.write('requests', rows);
  });
  res.json({ closed: req.params.id });
}));

// Plan reminders, digest, events
api.get('/preview', ready, wrap(async (req, res) => {
  const status = await loadStatus();
  res.json(status.map(({ project, tasks }) => ({
    project_id: project.project_id, project_name: project.project_name,
    connected: projectToGroup.has(project.project_id),
    message: L.reminderMessage(project.project_name, tasks, cfg),
  })));
}));
api.post('/remind', ready, (req, res) => {
  const dryRun = typeof req.body.dryRun === 'boolean' ? req.body.dryRun : runtime.dryRun;
  enqueue(() => sendReminders(dryRun));
  res.json({ queued: true, dryRun });
});
api.get('/digest', ready, wrap(async (req, res) => {
  const text = await digestText();
  if (req.query.send === '1') await client.sendMessage(selfId(), text);
  res.json({ text });
}));
api.get('/events', (req, res) => res.json(events.slice(-150).reverse()));

api.listen(cfg.port, '127.0.0.1', () => console.log(`Control panel API on http://127.0.0.1:${cfg.port}`));
client.initialize();
