// Site Doctor page logic. All server text goes in with textContent (never innerHTML).
const $ = (sel, root = document) => root.querySelector(sel);
const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;

const VITAL_INFO = [
  ['Speed', 'How fast your homepage opens'],
  ['Phones', 'Whether it fits and works on a phone'],
  ['Google', 'What Google can read and show'],
  ['Contact', 'How easily customers can reach you'],
  ['Safety', 'The secure padlock (HTTPS)'],
];
const STATE_WORD = { pass: 'Good', warn: 'Check', fail: 'Fix' };
const BAND_WORD = { green: 'Healthy', yellow: 'Needs attention', red: 'Urgent' };
const LOADING_STEPS = ['Opening your homepage…', 'Checking speed and phones…', 'Checking Google basics…',
  'Checking how customers reach you…', 'Writing your to-do list…'];

const form = $('#check-form');
const report = $('#report');
let current = null; // last report id

function setText(field, text) {
  report.querySelectorAll(`[data-field="${field}"]`).forEach(el => { el.textContent = text; });
}

function showMessage(formEl, kind, text) {
  const err = $('.error', formEl);
  const ok = $('.ok', formEl);
  if (err) { err.hidden = kind !== 'error'; err.textContent = kind === 'error' ? text : ''; }
  if (ok) ok.textContent = kind === 'ok' ? text : '';
}

async function post(path, body) {
  let res;
  try {
    res = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  } catch {
    throw new Error("Can't reach Site Doctor. Check your internet connection and try again.");
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || 'Something went wrong. Please try again.');
  return data;
}

function indexed(list) {
  [...list].forEach((el, i) => el.style.setProperty('--i', i));
}

// ── Intro list ──
$('#intro-list').append(...VITAL_INFO.map(([name, text]) => {
  const li = document.createElement('li');
  const b = document.createElement('b');
  const span = document.createElement('span');
  b.textContent = name;
  span.textContent = text;
  li.append(b, span);
  return li;
}));
indexed(report.querySelectorAll('.lights i, .card'));

// ── Report rendering ──
function countUp(el, to) {
  if (reduce) { el.textContent = to; return; }
  const start = performance.now();
  const tick = now => {
    const p = Math.min((now - start) / 900, 1);
    el.textContent = Math.round(to * (1 - (1 - p) ** 3));
    if (p < 1) requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}

function render(data) {
  current = data.id;
  const host = new URL(data.url).hostname.replace(/^www\./, '');
  setText('host', host);
  setText('url', data.url);
  setText('checked', `Checked ${data.checked_at}`);
  setText('tests', `${data.checks} run, ${data.passed} passed`);
  setText('band', BAND_WORD[data.band]);
  setText('v-before', data.verdict.before);
  setText('v-mark', data.verdict.mark);
  setText('v-after', data.verdict.after);
  setText('note', data.note);
  $('.js-note', report).hidden = !data.note;
  setText('ai', data.ai ? 'To-do list explained by AI (Google Gemini), based only on what we measured.' : '');
  $('.sign', report).dataset.band = data.band;

  const vitalTpl = $('#vital-tpl').content;
  $('#vitals').replaceChildren(...data.vitals.map((v, i) => {
    const li = vitalTpl.firstElementChild.cloneNode(true);
    li.dataset.status = v.status;
    li.style.setProperty('--i', i);
    $('b', li).textContent = v.label;
    $('.state', li).textContent = STATE_WORD[v.status];
    $('small', li).textContent = v.note;
    return li;
  }));

  const todoTpl = $('#todo-tpl').content;
  const items = data.todo.length ? data.todo
    : [{ title: 'Nothing to fix', text: 'Your homepage passed every check. Nice work.', effort: '' }];
  $('#todo').replaceChildren(...items.map((t, i) => {
    const li = todoTpl.firstElementChild.cloneNode(true);
    li.style.setProperty('--i', i);
    $('.num', li).textContent = i + 1;
    $('h3', li).textContent = t.title;
    $('p', li).textContent = t.text;
    const effort = $('.effort', li);
    effort.textContent = t.effort;
    effort.hidden = !t.effort;
    effort.classList.toggle('help', t.effort.includes('help'));
    return li;
  }));

  // fresh forms for a fresh report
  ['#email-form', '#lead-form'].forEach(sel => { $(sel).reset(); showMessage($(sel), 'none', ''); });

  report.hidden = false;
  $('#intro').hidden = true;
  report.classList.remove('play');
  void report.offsetWidth; // restart the reveal animations
  report.classList.add('play');
  countUp($('[data-field="score"]', report), data.score);
}

// ── Check flow ──
form.addEventListener('submit', async e => {
  e.preventDefault();
  const input = form.url;
  const btn = $('button', form);
  const status = $('.status', form);
  const error = $('#url-error');
  const value = input.value.trim();
  const fail = msg => {
    error.textContent = msg;
    error.hidden = false;
    input.setAttribute('aria-invalid', 'true');
    input.focus();
  };
  if (!/^(https?:\/\/)?[a-z0-9-]+(\.[a-z0-9-]+)+(:\d+)?(\/\S*)?$/i.test(value)) {
    return fail('Please type a website address, like yourshop.com.my');
  }
  error.hidden = true;
  input.setAttribute('aria-invalid', 'false');
  btn.disabled = true;
  btn.textContent = 'Checking…';
  form.classList.add('busy');
  report.setAttribute('aria-busy', 'true');

  let step = 0;
  status.textContent = LOADING_STEPS[0];
  const steps = setInterval(() => {
    step += 1;
    status.textContent = step < LOADING_STEPS.length ? LOADING_STEPS[step]
      : 'Still working. The first check after a quiet spell can take up to a minute while the server wakes up.';
  }, 1600);

  try {
    const data = await post('/api/check', { url: value });
    render(data);
    status.textContent = `Done: ${data.score} out of 100.`;
    report.scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'start' });
    $('#report-h').focus({ preventScroll: true });
  } catch (err) {
    status.textContent = '';
    fail(err.message);
  } finally {
    clearInterval(steps);
    btn.disabled = false;
    btn.textContent = 'Check my site';
    form.classList.remove('busy');
    report.removeAttribute('aria-busy');
  }
});

// ── Keep the report ──
$('#print').addEventListener('click', () => window.print());

fetch('/api/config').then(r => r.json()).then(cfg => { $('#email-form').hidden = !cfg.email; }).catch(() => {});

function wire(selector, path, payload) {
  const f = $(selector);
  f.addEventListener('submit', async e => {
    e.preventDefault();
    const btn = $('button[type="submit"]', f);
    const body = payload(f);
    if (typeof body === 'string') return showMessage(f, 'error', body);
    btn.disabled = true;
    try {
      const data = await post(path, { id: current, ...body });
      showMessage(f, 'ok', data.message);
    } catch (err) {
      showMessage(f, 'error', err.message);
    } finally {
      btn.disabled = false;
    }
  });
}

wire('#email-form', '/api/email', f => {
  const email = f.email.value.trim();
  return /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email) ? { email } : 'Please type a valid email address, like you@business.com';
});

wire('#lead-form', '/api/lead', f => {
  if (!f.consent.checked) return "Please tick the box so we're allowed to contact you.";
  const whatsapp = f.whatsapp.value.trim();
  return /^[\d\s\-()+]{9,20}$/.test(whatsapp) ? { whatsapp, consent: true } : 'Please type a Malaysian mobile number, like 012-345 6789';
});

// ── Anonymous usage count: one view on load, then a heartbeat while the tab is open ──
const ping = view => post('/api/ping', { view }).catch(() => {});
ping(true);
setInterval(() => { if (document.visibilityState === 'visible') ping(false); }, 30000);
