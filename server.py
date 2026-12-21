"""Site Doctor web server (standard library only).

Local:  py -3 server.py        -> http://127.0.0.1:8080
Render: python server.py       (Render sets PORT; see render.yaml)
"""
import json
import os
import secrets
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def load_dotenv(path: Path) -> None:
    """Tiny .env reader for local runs; real environment variables win."""
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_dotenv(ROOT / ".env")

from sitedoctor import advice, checks, notify  # noqa: E402  (after .env so keys are visible)

STATIC = ROOT / "static"
MAX_BODY = 4096
MYT = timezone(timedelta(hours=8))
PROXY_HOPS = int(os.environ.get("TRUSTED_PROXY_HOPS", "0"))
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon"}
CSP = ("default-src 'self'; style-src 'self' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
       "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")

# (requests, seconds) per visitor IP
LIMITS = {"check": [(4, 60), (30, 86400)], "email": [(3, 3600)], "lead": [(3, 3600)]}
_hits: dict[tuple, deque] = {}
_hits_lock = threading.Lock()
_running = threading.BoundedSemaphore(4)  # at most 4 checks fetch other sites at once

REPORT_TTL = 2 * 3600
_reports: dict[str, tuple[float, str, dict]] = {}
_reports_lock = threading.Lock()


def allowed(action: str, ip: str) -> bool:
    now = time.time()
    with _hits_lock:
        windows = [_hits.setdefault((action, ip, span), deque()) for _, span in LIMITS[action]]
        for q, (limit, span) in zip(windows, LIMITS[action]):
            while q and q[0] < now - span:
                q.popleft()
            if len(q) >= limit:
                return False
        for q in windows:
            q.append(now)
        if len(_hits) > 20000:  # forget idle visitors so memory stays small
            for k in [k for k, q in _hits.items() if not q]:
                del _hits[k]
    return True


def keep_report(site_url: str, report: dict) -> str:
    rid = secrets.token_urlsafe(12)
    now = time.time()
    with _reports_lock:
        for k in [k for k, (t, _, _) in _reports.items() if t < now - REPORT_TTL]:
            del _reports[k]
        while len(_reports) >= 500:
            del _reports[next(iter(_reports))]
        _reports[rid] = (now, site_url, report)
    return rid


def find_report(rid) -> tuple[str, dict]:
    with _reports_lock:
        item = _reports.get(rid) if isinstance(rid, str) else None
    if not item or item[0] < time.time() - REPORT_TTL:
        raise notify.NotifyError("This report has expired. Please run the check again.")
    return item[1], item[2]


class Handler(BaseHTTPRequestHandler):
    server_version = "SiteDoctor"
    sys_version = ""

    # ── plumbing ──
    def client_ip(self) -> str:
        fwd = [p.strip() for p in self.headers.get("X-Forwarded-For", "").split(",") if p.strip()]
        return fwd[-PROXY_HOPS] if PROXY_HOPS and len(fwd) >= PROXY_HOPS else self.client_address[0]

    def send(self, status: int, body: bytes, ctype: str, cache: str = "no-store") -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, status: int, data: dict) -> None:
        self.send(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def error(self, status: int, code: str, message: str) -> None:
        self.json(status, {"error": message, "code": code})

    def read_json(self) -> dict | None:
        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
            self.error(415, "bad_request", "Send JSON.")
            return None
        origin = self.headers.get("Origin")
        if origin and origin.split("://", 1)[-1] != self.headers.get("Host"):
            self.error(403, "bad_origin", "Requests must come from the Site Doctor page.")
            return None
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if not 0 < length <= MAX_BODY:
            self.error(413, "bad_request", "Request too large.")
            return None
        try:
            data = json.loads(self.rfile.read(length))
        except ValueError:
            data = None
        if not isinstance(data, dict):
            self.error(400, "bad_request", "Send a JSON object.")
            return None
        return data

    def log_message(self, fmt, *args):  # no query strings or bodies in logs: they can hold personal data
        print(f"{self.log_date_time_string()} {self.command} {self.path.split('?')[0]} {args[1] if len(args) > 1 else ''}")

    # ── routes ──
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/healthz":
            return self.json(200, {"ok": True})
        if path == "/api/config":
            return self.json(200, {"email": notify.email_enabled()})
        name = "index.html" if path == "/" else path.removeprefix("/static/") if path.startswith("/static/") else ""
        file = (STATIC / name).resolve()
        if name and file.is_file() and STATIC in file.parents and file.suffix in TYPES:
            cache = "no-cache" if file.suffix == ".html" else "public, max-age=300"
            return self.send(200, file.read_bytes(), TYPES[file.suffix], cache)
        self.error(404, "not_found", "Not found.")

    def do_POST(self):
        routes = {"/api/check": self.api_check, "/api/email": self.api_email, "/api/lead": self.api_lead}
        route = routes.get(self.path.split("?")[0])
        if not route:
            return self.error(404, "not_found", "Not found.")
        data = self.read_json()
        if data is None:
            return
        try:
            route(data)
        except notify.NotifyError as e:
            self.error(400, "notify", str(e))
        except Exception:
            import traceback
            traceback.print_exc()
            self.error(500, "server", "Something went wrong on our side. Please try again.")

    def api_check(self, data: dict) -> None:
        if not allowed("check", self.client_ip()):
            return self.error(429, "rate_limited", "You've run a lot of checks. Please wait a minute and try again.")
        if not _running.acquire(timeout=20):
            return self.error(503, "busy", "Site Doctor is busy right now. Please try again in a minute.")
        try:
            result = checks.analyze(str(data.get("url", "")))
        except checks.CheckError as e:
            return self.error(422, e.code, str(e))
        finally:
            _running.release()
        report = advice.build(result)
        now = datetime.now(MYT)
        report["checked_at"] = now.strftime("%d %b %Y, %H:%M") + " (MYT)"
        rid = keep_report(result["final_url"], report)
        self.json(200, {"id": rid, "url": result["final_url"], **report})

    def api_email(self, data: dict) -> None:
        if not notify.email_enabled():
            return self.error(404, "email_off", "Email isn't available yet. Please use Save as PDF.")
        site, report = find_report(data.get("id"))
        email = notify.clean_email(str(data.get("email", "")))
        if not allowed("email", self.client_ip()):
            return self.error(429, "rate_limited", "Too many emails. Please try again later.")
        notify.email_report(email, report, site)
        self.json(200, {"ok": True, "message": f"Sent to {email}. Check your inbox (and spam folder)."})

    def api_lead(self, data: dict) -> None:
        if data.get("consent") is not True:
            raise notify.NotifyError("Please tick the box so we're allowed to contact you.")
        site, report = find_report(data.get("id"))
        phone = notify.clean_whatsapp(str(data.get("whatsapp", "")))
        if not allowed("lead", self.client_ip()):
            return self.error(429, "rate_limited", "We already have your request. We'll be in touch soon.")
        notify.save_lead(phone, report, site)
        self.json(200, {"ok": True, "message": "Thanks! ADIM Studio will WhatsApp you within one working day."})


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    host = "0.0.0.0" if "PORT" in os.environ else "127.0.0.1"
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    print(f"Site Doctor on http://{'127.0.0.1' if host == '0.0.0.0' else host}:{port}  "
          f"(AI: {'on' if os.environ.get('GEMINI_API_KEY') else 'off'}, email: {'on' if notify.email_enabled() else 'off'})")
    server.serve_forever()


if __name__ == "__main__":
    main()
