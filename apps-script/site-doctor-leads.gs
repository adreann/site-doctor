/**
 * Site Doctor leads -> Google Sheet ("Site Doctor leads" tab).
 *
 * Setup: open the Google Sheet > Extensions > Apps Script > paste this file.
 *   Project Settings > Script properties > add TOKEN = a long random string (same value as LEADS_TOKEN on Render).
 *   Deploy > New deployment > Web app > Execute as: Me, Who has access: Anyone. Copy the /exec URL into LEADS_WEBHOOK_URL.
 * The token lives in Script Properties, not in this file, so the code can be shared safely.
 */
const TAB = 'Site Doctor leads';
const HEAD = ['Received', 'Website', 'WhatsApp', 'Score', 'Top issues', 'Consent', 'Source', 'Status'];

function doPost(e) {
  let d;
  try { d = JSON.parse(e.postData.contents); } catch (err) { return out_({ ok: false, error: 'bad JSON' }); }
  const token = PropertiesService.getScriptProperties().getProperty('TOKEN');
  if (!token || d.token !== token) return out_({ ok: false, error: 'bad token' });
  if (!d.row || !/^601\d{8,9}$/.test(String(d.row.WhatsApp || ''))) return out_({ ok: false, error: 'bad row' });
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(20000)) return out_({ ok: false, error: 'sheet busy' });
  try {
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
  } finally {
    lock.releaseLock();
  }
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
