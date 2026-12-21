"""Site Doctor web server (standard library only).

Local:  py -3 server.py        -> http://127.0.0.1:8080
Render: python server.py       (Render sets PORT; see render.yaml)
"""
import hmac
import json
import os
import secrets
import signal
import sys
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

from sitedoctor import advice, checks, notify, stats  # noqa: E402  (after .env so keys are visible)

STATIC = ROOT / "static"
MAX_BODY = 4096
MYT = timezone(timedelta(hours=8))
PROXY_HOPS = int(os.environ.get("TRUSTED_PROXY_HOPS", "0"))
# Render sits behind Cloudflare, which sets True-Client-IP itself; only trust it when told to.
CLIENT_IP_HEADER = os.environ.get("CLIENT_IP_HEADER", "")
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon"}
CSP = ("default-src 'self'; style-src 'self' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
       "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")

# (requests, seconds) per visitor IP
LIMITS = {"check": [(4, 60), (30, 86400)], "email": [(3, 3600)], "lead": [(3, 3600)],
          "ping": [(30, 60)], "login": [(5, 900)]}
_hits: dict[tuple, deque] = {}
_hits_lock = threading.Lock()
_running = threading.BoundedSemaphore(4)  # at most 4 checks fetch other sites at once
CHECK_DEADLINE = 30  # seconds for a whole check, however slowly the other site answers
_active: set[str] = set()  # visitors with a check running right now (one each)
_active_lock = threading.Lock()

REPORT_TTL = 2 * 3600
SESSION_TTL = 12 * 3600
_sessions: dict[str, float] = {}  # stats login token -> expiry (memory only: a restart means log in again)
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


def run_with_deadline(url: str) -> dict:
    """Run the checks, but give up after CHECK_DEADLINE seconds so a slow site can't hold a slot."""
    box: dict = {}

    def work():
        try:
            box["result"] = checks.analyze(url)
        except Exception as exc:  # handed back to the request thread below
            box["error"] = exc

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(CHECK_DEADLINE)
    if worker.is_alive():
        # shortcut: the abandoned thread finishes on its own when its socket times out; fine at 30 checks/day/IP
        raise checks.CheckError("too_slow", "That website took too long to answer, so we stopped. Is it very slow or down?")
    if "error" in box:
        raise box["error"]
    return box["result"]


class Handler(BaseHTTPRequestHandler):
    server_version = "SiteDoctor"
    sys_version = ""
    timeout = 20  # drop connections that send a request too slowly (slowloris)

    # ── plumbing ──
    def client_ip(self) -> str:
        trusted = self.headers.get(CLIENT_IP_HEADER, "").strip() if CLIENT_IP_HEADER else ""
        if trusted:
            return trusted
        fwd = [p.strip() for p in self.headers.get("X-Forwarded-For", "").split(",") if p.strip()]
        return fwd[-PROXY_HOPS] if PROXY_HOPS and len(fwd) >= PROXY_HOPS else self.client_address[0]

    def send(self, status: int, body: bytes, ctype: str, cache: str = "no-store", headers: dict | None = None) -> None:
        self.send_response(status)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if self.headers.get("X-Forwarded-Proto") == "https":
            self.send_header("Strict-Transport-Security", "max-age=31536000")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, status: int, data: dict, headers: dict | None = None) -> None:
        self.send(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8", headers=headers)

    def stats_token(self) -> str:
        cookies = dict(c.strip().split("=", 1) for c in self.headers.get("Cookie", "").split(";") if "=" in c)
        return cookies.get("sd_stats", "")

    def secure_flag(self) -> str:
        """Cookies are HTTPS-only everywhere except a local test server."""
        host = self.headers.get("Host", "").rsplit(":", 1)[0].strip("[]")
        return "" if host in ("localhost", "127.0.0.1", "::1") else "; Secure"

    def stats_session(self) -> bool:
        return _sessions.get(self.stats_token(), 0) > time.time()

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
        if path == "/api/whoami":  # shows a visitor only their own address, to check rate limiting is per visitor
            return self.json(200, {"ip": self.client_ip()})
        if path == "/api/config":
            return self.json(200, {"email": notify.email_enabled()})
        if path == "/api/stats":
            if not self.stats_session():
                return self.error(401, "login", "Please log in.")
            return self.json(200, stats.snapshot())
        if path == "/stats":
            path = "/static/stats.html" if os.environ.get("STATS_PASSWORD") else "/missing"
        name = "index.html" if path == "/" else path.removeprefix("/static/") if path.startswith("/static/") else ""
        file = (STATIC / name).resolve()
        if name and file.is_file() and STATIC in file.parents and file.suffix in TYPES:
            cache = "no-cache" if file.suffix == ".html" else "public, max-age=300"
            return self.send(200, file.read_bytes(), TYPES[file.suffix], cache)
        self.error(404, "not_found", "Not found.")

    def do_POST(self):
        routes = {"/api/check": self.api_check, "/api/email": self.api_email, "/api/lead": self.api_lead,
                  "/api/ping": self.api_ping, "/api/stats/login": self.api_login, "/api/stats/logout": self.api_logout}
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
        ip = self.client_ip()
        if not allowed("check", ip):
            return self.error(429, "rate_limited", "You've run a lot of checks. Please wait a minute and try again.")
        with _active_lock:
            if ip in _active:
                return self.error(429, "rate_limited", "Your last check is still running. Please wait for it to finish.")
            _active.add(ip)
        try:
            if not _running.acquire(timeout=20):
                return self.error(503, "busy", "Site Doctor is busy right now. Please try again in a minute.")
            try:
                result = run_with_deadline(str(data.get("url", "")))
            finally:
                _running.release()
        except checks.CheckError as e:
            stats.count("failed_scans")
            return self.error(422, e.code, str(e))
        finally:
            with _active_lock:
                _active.discard(ip)
        report = advice.build(result)
        now = datetime.now(MYT)
        report["checked_at"] = now.strftime("%d %b %Y, %H:%M") + " (MYT)"
        rid = keep_report(result["final_url"], report)
        stats.count("scans")
        self.json(200, {"id": rid, "url": result["final_url"], **report})

    def api_email(self, data: dict) -> None:
        if not notify.email_enabled():
            return self.error(404, "email_off", "Email isn't available yet. Please use Save as PDF.")
        site, report = find_report(data.get("id"))
        email = notify.clean_email(str(data.get("email", "")))
        if not allowed("email", self.client_ip()):
            return self.error(429, "rate_limited", "Too many emails. Please try again later.")
        notify.email_report(email, report, site)
        stats.count("emails")
        self.json(200, {"ok": True, "message": f"Sent to {email}. Check your inbox (and spam folder)."})

    def api_lead(self, data: dict) -> None:
        if data.get("consent") is not True:
            raise notify.NotifyError("Please tick the box so we're allowed to contact you.")
        site, report = find_report(data.get("id"))
        phone = notify.clean_whatsapp(str(data.get("whatsapp", "")))
        if not allowed("lead", self.client_ip()):
            return self.error(429, "rate_limited", "We already have your request. We'll be in touch soon.")
        notify.save_lead(phone, report, site)
        stats.count("help_requests")
        self.json(200, {"ok": True, "message": "Thanks! ADIM Studio will WhatsApp you within one working day."})

    def api_ping(self, data: dict) -> None:
        if allowed("ping", self.client_ip()):
            stats.ping(stats.visitor_key(self.client_ip(), self.headers.get("User-Agent", "")), data.get("view") is True)
        self.json(200, {"ok": True})

    def api_login(self, data: dict) -> None:
        password = os.environ.get("STATS_PASSWORD", "")
        if not password:
            return self.error(404, "not_found", "Not found.")
        if not allowed("login", self.client_ip()):
            return self.error(429, "rate_limited", "Too many tries. Please wait 15 minutes.")
        if not hmac.compare_digest(str(data.get("password", "")).encode(), password.encode()):
            return self.error(401, "login", "Wrong password.")
        token = secrets.token_urlsafe(32)
        now = time.time()
        for k in [k for k, t in _sessions.items() if t < now]:
            del _sessions[k]
        _sessions[token] = now + SESSION_TTL
        self.json(200, {"ok": True}, {"Set-Cookie": f"sd_stats={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_TTL}{self.secure_flag()}"})

    def api_logout(self, data: dict) -> None:
        _sessions.pop(self.stats_token(), None)
        self.json(200, {"ok": True}, {"Set-Cookie": f"sd_stats=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0{self.secure_flag()}"})


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    host = "0.0.0.0" if "PORT" in os.environ else "127.0.0.1"
    stats.load()
    stats.autosave()
    # Render stops the free server when idle: save the counts first.
    signal.signal(signal.SIGTERM, lambda *_: (stats.flush(), sys.exit(0)))
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    print(f"Site Doctor on http://{'127.0.0.1' if host == '0.0.0.0' else host}:{port}  "
          f"(AI: {'on' if os.environ.get('GEMINI_API_KEY') else 'off'}, email: {'on' if notify.email_enabled() else 'off'})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        stats.flush()


if __name__ == "__main__":
    main()
