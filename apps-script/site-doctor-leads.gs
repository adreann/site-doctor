/**
 * Site Doctor -> Google Sheet. Leads go to the "Site Doctor leads" tab; daily usage totals
 * (visitors, views, scans...) go to the "Site Doctor stats" tab, one row per day.
 * Both tabs are kept as formatted tables: dark header, striped rows, filters, a Status
 * dropdown and red/yellow/green scores.
 *
 * Setup: open the Google Sheet > Extensions > Apps Script > paste this file.
 *   Project Settings > Script properties > add TOKEN = a long random string (same value as LEADS_TOKEN on Render).
 *   Deploy > New deployment > Web app > Execute as: Me, Who has access: Anyone. Copy the /exec URL into LEADS_WEBHOOK_URL.
 *   Run setupTables once (choose it next to the Run button), or use the Site Doctor menu in the Sheet.
 * After pasting a new version: Deploy > Manage deployments > Edit (pencil) > Version: New version > Deploy.
 * The token lives in Script Properties, not in this file, so the code can be shared safely.
 */
const TAB = 'Site Doctor leads';
const HEAD = ['Received', 'Website', 'WhatsApp', 'Score', 'Top issues', 'Consent', 'Source', 'Status'];
const STATUSES = ['New', 'Contacted', 'Quoted', 'Won', 'Lost'];
const STATS_TAB = 'Site Doctor stats';
const STATS_KEYS = ['date', 'visitors', 'views', 'scans', 'failed_scans', 'help_requests', 'emails'];
const STATS_HEAD = ['Date', 'Visitors', 'Page views', 'Scans', 'Failed scans', 'Help requests', 'Emails sent'];

// ADIM Studio colours
const C = {
  ink: '#151412', paper: '#EEEBE3', white: '#FFFFFF', stripe: '#F7F5F0',
  redBg: '#F9D5D2', red: '#B3261E', yellowBg: '#FCEFC0', yellow: '#6B4A00',
  greenBg: '#D3EBDD', green: '#1F6F4A', blueBg: '#DCDCFA', blue: '#2B2BD9', greyBg: '#E4E2DC', grey: '#4A4740',
};

function doPost(e) {
  let d;
  try { d = JSON.parse(e.postData.contents); } catch (err) { return out_({ ok: false, error: 'bad JSON' }); }
  const token = PropertiesService.getScriptProperties().getProperty('TOKEN');
  if (!token || d.token !== token) return out_({ ok: false, error: 'bad token' });
  if (d.action === 'stats_get') return out_({ ok: true, rows: readStats_() });
  if (d.action === 'stats_upsert') return withLock_(() => upsertStats_(d.rows));
  if (!d.row || !/^601\d{8,9}$/.test(String(d.row.WhatsApp || ''))) return out_({ ok: false, error: 'bad row' });
  return withLock_(() => {
    const received = new Date(d.row.Received);
    const values = HEAD.map(h => {
      if (h === 'Received') return isNaN(received) ? new Date() : received;
      if (h === 'WhatsApp') return whatsappLink_(d.row.WhatsApp);
      if (h === 'Score') return Number(d.row.Score) || 0;
      if (h === 'Status') return 'New';
      return cell_(d.row[h]);
    });
    leadsSheet_().appendRow(values);
    return out_({ ok: true });
  });
}

// ── Tables ───────────────────────────────────────────────────────────────────

function onOpen() {
  SpreadsheetApp.getUi().createMenu('Site Doctor').addItem('Format tables', 'setupTables').addToUi();
}

/** Formats both tabs as tables. Safe to run again at any time. */
function setupTables() {
  SpreadsheetApp.getActiveSpreadsheet().setSpreadsheetTimeZone('Asia/Kuala_Lumpur');
  formatLeads_(leadsSheet_());
  formatStats_(statsSheet_());
}

function leadsSheet_() {
  return sheet_(TAB, HEAD, formatLeads_);
}

function statsSheet_() {
  return sheet_(STATS_TAB, STATS_HEAD, formatStats_);
}

function sheet_(name, head, format) {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  let sh = ss.getSheetByName(name);
  if (!sh) {
    sh = ss.insertSheet(name);
    sh.getRange(1, 1, 1, head.length).setValues([head]);
    format(sh);
  }
  return sh;
}

// Shared look: dark header, striped rows, frozen header, filter, tidy widths.
function tableBase_(sh, head, widths) {
  const rows = sh.getMaxRows();
  const cols = head.length;
  if (sh.getMaxColumns() > cols) sh.deleteColumns(cols + 1, sh.getMaxColumns() - cols);
  sh.getRange(1, 1, 1, cols).setValues([head]);
  sh.setFrozenRows(1);
  sh.getBandings().forEach(b => b.remove());
  sh.getRange(1, 1, rows, cols).applyRowBanding(SpreadsheetApp.BandingTheme.LIGHT_GREY, true, false)
    .setHeaderRowColor(C.ink).setFirstRowColor(C.white).setSecondRowColor(C.stripe);
  sh.getRange(1, 1, 1, cols).setFontColor(C.paper).setFontWeight('bold').setVerticalAlignment('middle');
  sh.setRowHeight(1, 36);
  sh.getRange(1, 1, rows, cols).setVerticalAlignment('middle').setFontFamily('Arial');
  widths.forEach((w, i) => sh.setColumnWidth(i + 1, w));
  if (!sh.getFilter()) sh.getRange(1, 1, rows, cols).createFilter();
  return rows;
}

function formatLeads_(sh) {
  const rows = tableBase_(sh, HEAD, [150, 240, 140, 70, 380, 80, 110, 110]);
  const body = n => sh.getRange(2, n, rows - 1, 1);
  body(1).setNumberFormat('dd mmm yyyy, hh:mm');
  body(4).setNumberFormat('0').setHorizontalAlignment('center').setFontWeight('bold');
  body(5).setWrap(true);
  body(6).setHorizontalAlignment('center');
  body(8).setDataValidation(SpreadsheetApp.newDataValidation()
    .requireValueInList(STATUSES, true).setAllowInvalid(false).build()).setHorizontalAlignment('center');

  // Older rows stored the number as plain text: turn them into WhatsApp links too.
  const last = sh.getLastRow();
  if (last > 1) {
    const phones = sh.getRange(2, 3, last - 1, 1);
    phones.setValues(phones.getDisplayValues().map(([p]) => {
      const digits = String(p).replace(/\D/g, '');
      return [/^601\d{8,9}$/.test(digits) ? whatsappLink_(digits) : p];
    }));
  }

  const score = body(4);
  const status = body(8);
  const rule = () => SpreadsheetApp.newConditionalFormatRule();
  sh.setConditionalFormatRules([
    rule().whenNumberLessThan(50).setBackground(C.redBg).setFontColor(C.red).setRanges([score]).build(),
    rule().whenNumberBetween(50, 79).setBackground(C.yellowBg).setFontColor(C.yellow).setRanges([score]).build(),
    rule().whenNumberGreaterThanOrEqualTo(80).setBackground(C.greenBg).setFontColor(C.green).setRanges([score]).build(),
    rule().whenTextEqualTo('New').setBackground(C.blueBg).setFontColor(C.blue).setRanges([status]).build(),
    rule().whenTextEqualTo('Contacted').setBackground(C.yellowBg).setFontColor(C.yellow).setRanges([status]).build(),
    rule().whenTextEqualTo('Quoted').setBackground(C.yellowBg).setFontColor(C.yellow).setRanges([status]).build(),
    rule().whenTextEqualTo('Won').setBackground(C.greenBg).setFontColor(C.green).setRanges([status]).build(),
    rule().whenTextEqualTo('Lost').setBackground(C.greyBg).setFontColor(C.grey).setRanges([status]).build(),
  ]);
}

function formatStats_(sh) {
  const rows = tableBase_(sh, STATS_HEAD, [120, 100, 110, 90, 110, 120, 110]);
  sh.getRange(2, 1, rows - 1, 1).setNumberFormat('@').setHorizontalAlignment('left');
  sh.getRange(2, 2, rows - 1, STATS_HEAD.length - 1).setNumberFormat('#,##0').setHorizontalAlignment('right');
  sh.getRange(1, 2, 1, STATS_HEAD.length - 1).setHorizontalAlignment('right');
}

function whatsappLink_(digits) {
  return '=HYPERLINK("https://wa.me/' + digits + '","+' + digits + '")';
}

// ── Stats storage ────────────────────────────────────────────────────────────

function withLock_(fn) {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(20000)) return out_({ ok: false, error: 'sheet busy' });
  try { return fn(); } finally { lock.releaseLock(); }
}

function readStats_() {
  const sh = statsSheet_();
  const last = sh.getLastRow();
  if (last < 2) return [];
  return sh.getRange(2, 1, last - 1, STATS_KEYS.length).getDisplayValues().map(r => {
    const o = {};
    STATS_KEYS.forEach((k, i) => { o[k] = i === 0 ? r[i] : Number(String(r[i]).replace(/,/g, '')) || 0; });
    return o;
  });
}

// One row per day, keyed by date: a retry overwrites the same row instead of adding a new one.
function upsertStats_(rows) {
  if (!Array.isArray(rows)) return out_({ ok: false, error: 'bad rows' });
  const sh = statsSheet_();
  sh.getRange('A:A').setNumberFormat('@');  // keep dates as text so Sheets never reformats the key
  const last = sh.getLastRow();
  const dates = last > 1 ? sh.getRange(2, 1, last - 1, 1).getDisplayValues().map(r => r[0]) : [];
  rows.forEach(row => {
    if (!row || !/^\d{4}-\d{2}-\d{2}$/.test(String(row.date))) return;
    const values = STATS_KEYS.map((k, i) => i === 0 ? String(row.date) : Math.max(0, Number(row[k]) || 0));
    const at = dates.indexOf(String(row.date));
    if (at >= 0) {
      sh.getRange(at + 2, 1, 1, values.length).setValues([values]);
    } else {
      sh.getRange(dates.length + 2, 1, 1, values.length).setValues([values]);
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

function doGet() { return out_({ ok: true, message: 'Site Doctor web app is running.' }); }

function out_(o) {
  return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON);
}
