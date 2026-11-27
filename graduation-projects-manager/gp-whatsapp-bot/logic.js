// Plan logic and message texts (no WhatsApp code here, so it is easy to test).
export const ICONS = { Done: '✅', Overdue: '🔴', 'Due soon': '🟡', Upcoming: '⚪', 'No date': '⚪' };
export const BOT_MARK = '🤖';
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

export const todayIn = (tz) =>
  new Intl.DateTimeFormat('en-CA', { timeZone: tz, year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date());

export const nowStamp = (tz) =>
  new Intl.DateTimeFormat('sv-SE', { timeZone: tz, year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit' }).format(new Date());

export function addDays(ymd, n) {
  const d = new Date(`${ymd}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}

const fmt = (ymd, withDay = false) =>
  new Date(`${ymd}T00:00:00Z`).toLocaleDateString('en-GB',
    { timeZone: 'UTC', day: '2-digit', month: 'short', ...(withDay ? { weekday: 'short' } : {}) });

export function buildStatus(plan, projects, progress, today, remindDays) {
  const soon = addDays(today, remindDays);
  const key = (p, t) => `${p}|${t}`;
  const prog = new Map(progress.map((r) => [key(r.project_id, r.task_id), r]));
  const sortedPlan = [...plan].sort((a, b) =>
    a.due_date.localeCompare(b.due_date) || a.task_id.localeCompare(b.task_id));

  return projects.map((project) => ({
    project,
    tasks: sortedPlan.map((t) => {
      const p = prog.get(key(project.project_id, t.task_id)) ?? {};
      const status = p.status || 'Not started';
      let state = 'Upcoming';
      if (status === 'Done') state = 'Done';
      else if (!DATE_RE.test(t.due_date)) state = 'No date';
      else if (t.due_date < today) state = 'Overdue';
      else if (t.due_date <= soon) state = 'Due soon';
      return { ...t, status, link: p.link || '', note: p.note || '', updated_at: p.updated_at || '', state };
    }),
  }));
}

export function reminderMessage(name, tasks, cfg) {
  const overdue = tasks.filter((t) => t.state === 'Overdue');
  const soon = tasks.filter((t) => t.state === 'Due soon');
  if (!overdue.length && !soon.length) return null;
  const L = [`${BOT_MARK} 📌 *${name}*: progress reminder`, ''];
  if (overdue.length) {
    L.push('⚠️ *Overdue:*', ...overdue.map((t) => `• ${t.task_id} ${t.task} (was due ${fmt(t.due_date)})`), '');
  }
  if (soon.length) {
    L.push('⏰ *Due soon:*', ...soon.map((t) => `• ${t.task_id} ${t.task} (due ${fmt(t.due_date, true)})`), '');
  }
  L.push('When you finish a task, reply here with:', `!done ${(overdue[0] ?? soon[0]).task_id} <link to your work>`);
  if (cfg.appUrl) L.push(`Or update it on the tracker: ${cfg.appUrl}`);
  L.push('', cfg.supervisor);
  return L.join('\n');
}

export function tasksMessage(name, tasks) {
  const done = tasks.filter((t) => t.state === 'Done').length;
  const open = tasks.filter((t) => t.state !== 'Done').slice(0, 6);
  const L = [`${BOT_MARK} 📋 *${name}*: ${done}/${tasks.length} tasks done`, ''];
  if (!open.length) L.push('All tasks are done. Well done! 🎉');
  else L.push(...open.map((t) => `${ICONS[t.state]} ${t.task_id} ${t.task}: due ${t.due_date || '?'}${t.status === 'In progress' ? ' (in progress)' : ''}`));
  return L.join('\n');
}

export const HELP = [
  `${BOT_MARK} *Group bot commands*`,
  '!submit R03 <link or answer>: hand in a requested task (you can also attach a file with this as the caption)',
  '!ok A02 / !no A02: confirm or decline a meeting',
  '',
  '*Graduation project groups also:*',
  '!tasks: your next plan tasks and deadlines',
  '!done T03 <link>: mark a plan task done',
  '!progress T03 <note>: report work in progress',
].join('\n');

export function digestMessage(status, messages, info) {
  const now = Date.now();
  const dayAgo = now - 24 * 3600e3;
  const quietLimit = now - 3 * 24 * 3600e3;
  const rows = status.map(({ project, tasks }) => {
    const mine = messages.filter((m) => m.project_id === project.project_id && m.author !== 'Supervisor');
    const times = mine.map((m) => Date.parse(m.timestamp)).filter(Number.isFinite);
    const last = times.length ? Math.max(...times) : 0;
    return {
      name: project.project_name,
      done: tasks.filter((t) => t.state === 'Done').length,
      total: tasks.length,
      overdue: tasks.filter((t) => t.state === 'Overdue').length,
      soon: tasks.filter((t) => t.state === 'Due soon').length,
      today: times.filter((t) => t >= dayAgo).length,
      quiet: last < quietLimit,
    };
  }).sort((a, b) => b.overdue - a.overdue || a.done - b.done);

  const L = [`${BOT_MARK} 📋 *Daily digest*: ${info.today}`];
  if (info.dryRun) L.push('_Test mode: reminders were sent only to you._');
  L.push(`Reminders sent: ${info.sent}`, '');
  for (const r of rows) {
    const icon = r.overdue ? '🔴' : r.soon ? '🟡' : '🟢';
    L.push(`${icon} ${r.name}: ${r.done}/${r.total} done${r.overdue ? `, ${r.overdue} overdue` : ''}`
      + ` · 💬 ${r.today} msgs/24h${r.quiet ? ' · 😶 quiet 3+ days' : ''}`);
  }
  if (info.unmatched?.length) L.push('', `⚠️ Not connected (group name not found): ${info.unmatched.join(', ')}`);
  return L.join('\n');
}

// ---------------------------------------------------------------- appointments & task requests
// Times are local "YYYY-MM-DD HH:MM" strings in the bot's time zone.
export const STAMP_RE = /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/;

export function shiftLocal(stamp, minutes) {
  const d = new Date(`${stamp.replace(' ', 'T')}:00Z`);
  d.setUTCMinutes(d.getUTCMinutes() + minutes);
  return d.toISOString().slice(0, 16).replace('T', ' ');
}

export const fmtWhen = (stamp) => {
  const d = new Date(`${stamp.replace(' ', 'T')}:00Z`);
  const day = d.toLocaleDateString('en-GB', { timeZone: 'UTC', weekday: 'short', day: '2-digit', month: 'short' });
  return `${day}, ${stamp.slice(11, 16)}`;
};

export function offsetLabel(min) {
  if (min % 1440 === 0) return min === 1440 ? 'tomorrow' : `in ${min / 1440} days`;
  if (min % 60 === 0) return min === 60 ? 'in 1 hour' : `in ${min / 60} hours`;
  return `in ${min} minutes`;
}

export function appointmentMessage(a, kind, supervisor, offset = 0) {
  const L = [];
  if (kind === 'new') L.push(`${BOT_MARK} 📅 *Meeting: ${a.title}*`, `🗓️ ${fmtWhen(a.when)}`);
  else if (kind === 'reminder') L.push(`${BOT_MARK} ⏰ *Reminder: ${a.title}* starts ${offsetLabel(offset)}`, `🗓️ ${fmtWhen(a.when)}`);
  else L.push(`${BOT_MARK} ❌ *Cancelled: ${a.title}*`, `It was planned for ${fmtWhen(a.when)}.`);
  if (kind !== 'cancel') {
    if (a.place) L.push(`📍 ${a.place}`);
    if (a.notes) L.push('', a.notes);
  }
  if (kind === 'new') L.push('', `Please reply !ok ${a.appt_id} if you'll attend, or !no ${a.appt_id} if you can't.`);
  L.push('', supervisor);
  return L.join('\n');
}

export function requestMessage(r, kind, supervisor) {
  const L = kind === 'new'
    ? [`${BOT_MARK} 📝 *Task ${r.req_id}: ${r.title}*`, ...(r.details ? ['', r.details] : []), '', `⏳ Deadline: ${fmtWhen(r.due)}`]
    : [`${BOT_MARK} ⏳ *Reminder: task ${r.req_id}, ${r.title}*`, `Deadline: ${fmtWhen(r.due)}`, "We haven't received your submission yet."];
  L.push('', 'To hand it in, reply here with:', `!submit ${r.req_id} <link or short answer>`, '', supervisor);
  return L.join('\n');
}
