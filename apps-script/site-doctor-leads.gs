/**
 * Site Doctor -> Google Sheet. Leads go to the "Site Doctor leads" tab; daily usage totals
 * (visitors, views, scans...) go to the "Site Doctor stats" tab, one row per day.
 *
 * Setup: open the Google Sheet > Extensions > Apps Script > paste this file.
 *   Project Settings > Script properties > add TOKEN = a long random string (same value as LEADS_TOKEN on Render).
 *   Deploy > New deployment > Web app > Execute as: Me, Who has access: Anyone. Copy the /exec URL into LEADS_WEBHOOK_URL.
 * The token lives in Script Properties, not in this file, so the code can be shared safely.
 */
const TAB = 'Site Doctor leads';
const HEAD = ['Received', 'Website', 'WhatsApp', 'Score', 'Top issues', 'Consent', 'Source', 'Status'];
const STATS_TAB = 'Site Doctor stats';
const STATS_KEYS = ['date', 'visitors', 'views', 'scans', 'failed_scans', 'help_requests', 'emails'];
const STATS_HEAD = ['Date', 'Visitors', 'Page views', 'Scans', 'Failed scans', 'Help requests', 'Emails sent'];

function doPost(e) {
  let d;
  try { d = JSON.parse(e.postData.contents); } catch (err) { return out_({ ok: false, error: 'bad JSON' }); }
  const token = PropertiesService.getScriptProperties().getProperty('TOKEN');
  if (!token || d.token !== token) return out_({ ok: false, error: 'bad token' });
  if (d.action === 'stats_get') return out_({ ok: true, rows: readStats_() });
  if (d.action === 'stats_upsert') return withLock_(() => upsertStats_(d.rows));
  if (!d.row || !/^601\d{8,9}$/.test(String(d.row.WhatsApp || ''))) return out_({ ok: false, error: 'bad row' });
  return withLock_(() => {
    const ss = SpreadsheetApp.getActiveSpreadsheet();
    const sh = ss.getSheetByName(TAB) || ss.insertSheet(TAB);
    if (sh.getLastRow() === 0) {
      sh.getRange(1, 1, 1, HEAD.length).setValues([HEAD]).setFontWeight('bold');
      sh.setFrozenRows(1);
    }
    const values = HEAD.map(h => h === 'Status' ? 'New' : h === 'WhatsApp'
      ? "'" + d.row.WhatsApp : cell_(d.row[h]));
    sh.appendRow(values);
    return out_({ ok: true });
  });
}

function withLock_(fn) {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(20000)) return out_({ ok: false, error: 'sheet busy' });
  try { return fn(); } finally { lock.releaseLock(); }
}

function statsSheet_() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sh = ss.getSheetByName(STATS_TAB) || ss.insertSheet(STATS_TAB);
  if (sh.getLastRow() === 0) {
    sh.getRange(1, 1, 1, STATS_HEAD.length).setValues([STATS_HEAD]).setFontWeight('bold');
    sh.setFrozenRows(1);
  }
  return sh;
}

function readStats_() {
  const sh = statsSheet_();
  const last = sh.getLastRow();
  if (last < 2) return [];
  return sh.getRange(2, 1, last - 1, STATS_KEYS.length).getDisplayValues().map(r => {
    const o = {};
    STATS_KEYS.forEach((k, i) => { o[k] = i === 0 ? r[i] : Number(r[i]) || 0; });
    return o;
  });
}

// One row per day, keyed by date: a retry overwrites the same row instead of adding a new one.
function upsertStats_(rows) {
  if (!Array.isArray(rows)) return out_({ ok: false, error: 'bad rows' });
  const sh = statsSheet_();
  sh.getRange('A:A').setNumberFormat('@');
  const last = sh.getLastRow();
  const dates = last > 1 ? sh.getRange(2, 1, last - 1, 1).getDisplayValues().map(r => r[0]) : [];
  rows.forEach(row => {
    if (!row || !/^\d{4}-\d{2}-\d{2}$/.test(String(row.date))) return;
    const values = STATS_KEYS.map((k, i) => i === 0 ? String(row.date) : Math.max(0, Number(row[k]) || 0));
    const at = dates.indexOf(String(row.date));
    if (at >= 0) {
      sh.getRange(at + 2, 1, 1, values.length).setValues([values]);
    } else {
      sh.appendRow(values);
      dates.push(String(row.date));
    }
  });
  return out_({ ok: true });
}

// Text that looks like a formula is stored as plain text (no formula injection from visitor input).
function cell_(v) {
  const s = v == null ? '' : String(v).slice(0, 500);
  return /^[=+\-@]/.test(s) ? "'" + s : s;
}

function doGet() { return out_({ ok: true, message: 'Site Doctor leads web app is running.' }); }

function out_(o) {
  return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON);
}
