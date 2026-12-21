// Owner stats page. Data comes from /api/stats (needs the login cookie); text goes in with textContent.
const $ = sel => document.querySelector(sel);
const COLUMNS = [
  ['visitors', 'Visitors'], ['views', 'Page views'], ['scans', 'Scans'],
  ['failed_scans', 'Failed scans'], ['help_requests', 'Help requests'], ['emails', 'Emails sent'],
];
const PERIODS = [['today', 'Today'], ['week', 'Last 7 days'], ['all_time', 'All time']];
const REFRESH_MS = 10000;
let timer = null;

function cell(tag, text) {
  const el = document.createElement(tag);
  el.textContent = text;
  return el;
}

function headRow(id, first) {
  $(id).replaceChildren(cell('th', first), ...COLUMNS.map(([, label]) => cell('th', label)));
}

function bodyRow(label, data) {
  const tr = document.createElement('tr');
  const th = cell('th', label);
  th.scope = 'row';
  tr.append(th, ...COLUMNS.map(([key]) => cell('td', (data[key] ?? 0).toLocaleString())));
  return tr;
}

function show(view) {
  $('#login').hidden = view !== 'login';
  $('#board').hidden = view !== 'board';
  $('#logout').hidden = view !== 'board';
}

async function refresh() {
  let res;
  try {
    res = await fetch('/api/stats', { cache: 'no-store' });
  } catch {
    $('.updated').textContent = "Can't reach Site Doctor. Retrying…";
    return;
  }
  if (res.status === 401) {
    clearInterval(timer);
    timer = null;
    show('login');
    return;
  }
  const data = await res.json();
  show('board');
  $('#live').textContent = data.live;
  $('.updated').textContent = `Updated ${data.updated} (MYT), refreshes every 10 seconds`;
  $('#totals').replaceChildren(...PERIODS.map(([key, label]) => bodyRow(label, data[key])));
  $('#days').replaceChildren(...data.days.map(d => bodyRow(d.date, d)));
  $('#days-empty').hidden = data.days.length > 0;
  $('#storage').textContent = `Totals are saved to: ${data.storage}. "On the site right now" counts open tabs from the last 75 seconds.`;
  if (!timer) timer = setInterval(refresh, REFRESH_MS);
}

$('#login').addEventListener('submit', async e => {
  e.preventDefault();
  const error = $('#login .error');
  const btn = $('#login button');
  error.textContent = '';
  btn.disabled = true;
  try {
    const res = await fetch('/api/stats/login', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ password: e.target.password.value }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || 'Login failed.');
    e.target.reset();
    await refresh();
  } catch (err) {
    error.textContent = err.message === 'Failed to fetch' ? "Can't reach Site Doctor." : err.message;
  } finally {
    btn.disabled = false;
  }
});

$('#logout').addEventListener('click', async () => {
  await fetch('/api/stats/logout', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' }).catch(() => {});
  clearInterval(timer);
  timer = null;
  show('login');
});

headRow('#totals-head', 'Period');
headRow('#days-head', 'Date');
refresh();
