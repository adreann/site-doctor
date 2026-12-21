"""Anonymous usage counts: page views, daily visitors, scans, help requests, emails, and who's here now.

No cookies and no IP addresses are stored. A visitor is a hash of IP + browser + a random salt that
changes every day and lives only in memory, so the same person can't be followed from one day to the next.
Daily totals are saved to the leads Google Sheet (same Apps Script web app) or, without it, data/stats.json.
"""
import hashlib
import json
import os
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

from . import notify

MYT = timezone(timedelta(hours=8))
LIVE_SECONDS = 75          # a page pings every 30 s, so 75 s tolerates one missed ping
COUNTERS = ("views", "visitors", "scans", "failed_scans", "help_requests", "emails")

_lock = threading.Lock()
_days: dict[str, dict] = {}     # "2026-12-21" -> counters
_seen: dict[str, set] = {}      # today's visitor hashes (this process only)
_live: dict[str, float] = {}    # visitor hash -> last ping time
_salt = {"day": "", "value": ""}
_dirty = set()


def today() -> str:
    return datetime.now(MYT).strftime("%Y-%m-%d")


def visitor_key(ip: str, agent: str) -> str:
    day = today()
    with _lock:
        if _salt["day"] != day:
            _salt.update(day=day, value=secrets.token_hex(16))
        salt = _salt["value"]
    return hashlib.sha256(f"{salt}|{ip}|{agent}".encode()).hexdigest()[:20]


def _row(day: str) -> dict:
    return _days.setdefault(day, dict.fromkeys(COUNTERS, 0))


def count(event: str) -> None:
    with _lock:
        _row(today())[event] += 1
        _dirty.add(today())


def ping(key: str, view: bool) -> None:
    """A page heartbeat. view=True on first load counts a page view (and a visitor once a day)."""
    day = today()
    with _lock:
        _live[key] = time.time()
        if len(_live) > 5000:  # stale entries are normally pruned in snapshot(); cap memory if nobody looks
            for k in sorted(_live, key=_live.get)[:1000]:
                del _live[k]
        if view:
            row = _row(day)
            row["views"] += 1
            seen = _seen.setdefault(day, set())
            if key not in seen:
                seen.add(key)
                row["visitors"] += 1
            _dirty.add(day)
            for old in [d for d in _seen if d != day]:
                del _seen[old]


def snapshot() -> dict:
    now = time.time()
    day = today()
    week = {(datetime.now(MYT) - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(7)}
    with _lock:
        for k in [k for k, t in _live.items() if t < now - LIVE_SECONDS]:
            del _live[k]
        days = {d: dict(r) for d, r in _days.items()}
        live = len(_live)

    def total(ds):
        return {c: sum(days[d][c] for d in ds if d in days) for c in COUNTERS}

    recent = sorted(days, reverse=True)[:14]
    return {"live": live, "today": total([day]), "week": total(week), "all_time": total(days),
            "days": [{"date": d, **days[d]} for d in recent], "updated": datetime.now(MYT).strftime("%H:%M:%S"),
            "storage": "Google Sheet" if _sheet() else "server file (lost when Render restarts)"}


# ── Saving ───────────────────────────────────────────────────────────────────

def _sheet():
    url, token = os.environ.get("LEADS_WEBHOOK_URL"), os.environ.get("LEADS_TOKEN")
    return (url, token) if url and token else None


def _file():
    return notify.ROOT / "data" / "stats.json"


def load() -> None:
    """Read saved daily totals at start-up."""
    rows = []
    try:
        if _sheet():
            url, token = _sheet()
            res = notify._post_json(url, {"token": token, "action": "stats_get"}, {})
            rows = res.get("rows", []) if res.get("ok") else []
        elif _file().exists():
            rows = json.loads(_file().read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"stats: couldn't load saved totals ({type(exc).__name__}); starting from zero")
    with _lock:
        for r in rows:
            if isinstance(r, dict) and isinstance(r.get("date"), str):
                _days[r["date"]] = {c: int(r.get(c) or 0) for c in COUNTERS}


def flush() -> None:
    """Save changed days. On failure they stay marked as changed and are retried next time."""
    with _lock:
        dirty = sorted(_dirty)
        rows = [{"date": d, **_days[d]} for d in dirty]
        everything = [{"date": d, **r} for d, r in sorted(_days.items())]
        _dirty.clear()
    if not rows:
        return
    try:
        if _sheet():
            url, token = _sheet()
            res = notify._post_json(url, {"token": token, "action": "stats_upsert", "rows": rows}, {})
            if not res.get("ok"):
                raise RuntimeError(res.get("error", "sheet refused"))
        else:
            _file().parent.mkdir(exist_ok=True)
            _file().write_text(json.dumps(everything), encoding="utf-8")
    except Exception as exc:
        print(f"stats: save failed ({exc}); will retry")
        with _lock:
            _dirty.update(dirty)


def autosave(every: int = 120) -> None:
    def loop():
        while True:
            time.sleep(every)
            flush()
    threading.Thread(target=loop, daemon=True).start()
