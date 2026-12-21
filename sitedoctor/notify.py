"""Optional outbound actions: email the report (Brevo) and pass an opted-in lead to ADIM Studio.

Both only run because the visitor asked. Nothing here is stored unless a lead has no webhook set,
in which case it is appended to data/leads.jsonl (fine locally; Render's free disk is wiped on restart).
"""
import html
import json
import os
import re
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EMAIL_RE = re.compile(r"^[^@\s<>\"']{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")


class NotifyError(Exception):
    pass


def clean_email(raw: str) -> str:
    email = (raw or "").strip()
    if len(email) > 254 or not EMAIL_RE.match(email):
        raise NotifyError("Please type a valid email address, like you@business.com")
    return email


def clean_whatsapp(raw: str) -> str:
    """Malaysian mobile number -> 60XXXXXXXXX."""
    digits = re.sub(r"[\s\-()+]", "", raw or "")
    if digits.startswith("0"):
        digits = "6" + digits
    if not re.fullmatch(r"601\d{8,9}", digits):
        raise NotifyError("Please type a Malaysian mobile number, like 012-345 6789")
    return digits


def email_enabled() -> bool:
    return bool(os.environ.get("BREVO_API_KEY") and os.environ.get("MAIL_FROM"))


def _post_json(url: str, payload: dict, headers: dict) -> dict:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json", "Accept": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=20) as resp:
        text = resp.read().decode("utf-8", "replace")
    return json.loads(text) if text.strip() else {}


def email_report(to: str, report: dict, site_url: str) -> None:
    e = html.escape
    v = report["verdict"]
    # No length units at all: email clients handle vw badly, and the house rules ban px. Tags give the sizes.
    word = {"pass": "Good", "warn": "Check", "fail": "Fix"}
    vitals = "".join(f"<li><b>{e(x['label'])}: {word[x['status']]}</b> ({e(x['note'])})</li>" for x in report["vitals"])
    todo = "".join(f"<li><b>{e(t['title'])}</b> ({e(t['effort'])})<br>{e(t['text'])}</li>" for t in report["todo"])
    body = (f"<div style='font-family:Arial,sans-serif;color:#151412'>"
            f"<h1>Site Doctor report for {e(site_url)}</h1>"
            f"<h2>Score: {report['score']}/100</h2>"
            f"<p>{e(v['before'] + v['mark'] + v['after'])}</p>"
            f"<h2>Vital signs</h2><ul>{vitals}</ul>"
            f"<h2>Your to-do list</h2><ol>{todo or '<li>Nothing to fix.</li>'}</ol>"
            f"<p style='color:#4A4740'><small>Checked one page on {e(report['checked_at'])}. "
            f"You got this email because you asked for it on Site Doctor by ADIM Studio. We don't keep your address.</small></p></div>")
    try:
        _post_json("https://api.brevo.com/v3/smtp/email", {
            "sender": {"email": os.environ["MAIL_FROM"], "name": os.environ.get("MAIL_FROM_NAME", "Site Doctor")},
            "to": [{"email": to}],
            "subject": f"Your Site Doctor report: {report['score']}/100 for {site_url}",
            "htmlContent": body,
        }, {"api-key": os.environ["BREVO_API_KEY"]})
    except Exception as exc:
        raise NotifyError("We couldn't send the email right now. Please use Save as PDF instead.") from exc


def save_lead(whatsapp: str, report: dict, site_url: str) -> None:
    row = {"Received": datetime.now(timezone.utc).isoformat(timespec="seconds"), "Website": site_url,
           "WhatsApp": whatsapp, "Score": report["score"],
           "Top issues": "; ".join(t["title"] for t in report["todo"][:3]), "Consent": "yes", "Source": "Site Doctor"}
    url, token = os.environ.get("LEADS_WEBHOOK_URL"), os.environ.get("LEADS_TOKEN")
    if url and token:
        try:
            res = _post_json(url, {"token": token, "row": row}, {})
        except Exception as exc:
            raise NotifyError("We couldn't send your request right now. Please try again in a minute.") from exc
        if not res.get("ok"):
            raise NotifyError("We couldn't send your request right now. Please try again in a minute.")
        return
    path = ROOT / "data" / "leads.jsonl"
    path.parent.mkdir(exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
