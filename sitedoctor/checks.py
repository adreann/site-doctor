"""Homepage checks for Site Doctor (standard library only).

Ported from D:\\WebDevBusiness\\mkt\\audit.py, minus the CRM plumbing, plus a guard so a public
visitor can't make this server fetch private or internal addresses (SSRF).
"""
import ipaddress
import re
import socket
import ssl
import time
import urllib.error
import urllib.request
import urllib.robotparser
from html.parser import HTMLParser
from urllib.parse import urlparse

USER_AGENT = "Mozilla/5.0 (compatible; SiteDoctor/1.0; +free one-page check by ADIM Studio)"
TIMEOUT = 10        # per network read
DEADLINE = 15       # whole download: a slow-drip page can't hold a check open
MAX_HTML_KB = 1024
SLOW_MS = 3000
LARGE_HTML_KB = 500
MANY_SCRIPTS = 25
MAX_REDIRECTS = 5

PENALTY = {("fail", "high"): 15, ("fail", "med"): 8, ("warn", "med"): 5,
           ("fail", "low"): 2, ("warn", "low"): 2, ("warn", "high"): 8}


class CheckError(Exception):
    """A problem the visitor should see (bad address, blocked, unreachable)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# ── URL safety ───────────────────────────────────────────────────────────────

def normalize_url(raw: str) -> str:
    raw = (raw or "").strip()
    if not raw or len(raw) > 300 or any(c.isspace() for c in raw):
        raise CheckError("bad_url", "Please type a website address, like yourshop.com.my")
    if not re.match(r"^https?://", raw, re.I):
        raw = "https://" + raw
    p = urlparse(raw)
    host = (p.hostname or "").lower()
    try:
        p.port  # raises ValueError for ports like :99999 or :abc
    except ValueError:
        raise CheckError("bad_url", "Please type a website address, like yourshop.com.my")
    if p.scheme not in ("http", "https") or "." not in host or p.username or p.password:
        raise CheckError("bad_url", "Please type a website address, like yourshop.com.my")
    return raw


def assert_public(url: str) -> None:
    """Refuse anything that isn't a public website on the normal web ports."""
    p = urlparse(url)
    host = p.hostname or ""
    try:
        port = p.port
    except ValueError:  # a redirect can carry a broken port too
        raise CheckError("blocked", "Only normal websites (http or https) can be checked.")
    if p.scheme not in ("http", "https") or (port and port not in (80, 443)):
        raise CheckError("blocked", "Only normal websites (http or https) can be checked.")
    try:
        infos = socket.getaddrinfo(host, port or (443 if p.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError):
        raise CheckError("not_found", f"We couldn't find {host}. Check the spelling and try again.")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not ip.is_global:
            raise CheckError("blocked", "That address isn't a public website, so we can't check it.")
    # shortcut: a DNS answer that changes between this check and the real connection (rebinding) is
    # not caught; pin the resolved IP in a custom connection if this tool ever runs next to private services.


class _SafeRedirects(urllib.request.HTTPRedirectHandler):
    max_redirections = MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        assert_public(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_SafeRedirects)


def fetch(url: str, max_kb: int = MAX_HTML_KB) -> dict:
    assert_public(url)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,*/*;q=0.8"})
    t0 = time.monotonic()
    try:
        with _opener.open(req, timeout=TIMEOUT) as resp:
            limit = max_kb * 1024
            body = b""
            while len(body) <= limit:
                chunk = resp.read(65536)
                if not chunk:
                    break
                body += chunk
                if time.monotonic() - t0 > DEADLINE:
                    return {"ok": False, "status": 0, "error": "too slow"}
            charset = resp.headers.get_content_charset() or "utf-8"
            return {"ok": True, "status": resp.status, "final_url": resp.geturl(),
                    "elapsed_ms": int((time.monotonic() - t0) * 1000), "bytes": len(body),
                    "text": body[:limit].decode(charset, errors="replace")}
    except CheckError:
        raise
    except urllib.error.HTTPError as e:
        return {"ok": False, "status": e.code, "error": f"HTTP {e.code}"}
    except (urllib.error.URLError, socket.timeout, ssl.SSLError, ConnectionError, OSError, LookupError) as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, CheckError):  # raised by the redirect guard inside urllib
            raise reason
        return {"ok": False, "status": 0, "error": type(reason).__name__}


# ── HTML parsing ─────────────────────────────────────────────────────────────

class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lang = ""
        self.title = ""
        self._in_title = False
        self.meta = {}
        self.links_rel = []
        self.h1 = 0
        self.imgs = 0
        self.imgs_no_alt = 0
        self.anchors = []
        self.forms = 0
        self.scripts = 0
        self.ld_json = 0
        self.text_len = 0
        self.code_scripts = 0
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "html":
            self.lang = a.get("lang", "")
        elif tag == "title":
            self._in_title = True
        elif tag == "meta":
            key = (a.get("name") or a.get("property") or "").lower()
            if key:
                self.meta[key] = a.get("content", "")
        elif tag == "link":
            self.links_rel.append(a.get("rel", "").lower())
        elif tag == "h1":
            self.h1 += 1
        elif tag == "img":
            self.imgs += 1
            if "alt" not in a and a.get("role") != "presentation":
                self.imgs_no_alt += 1
        elif tag == "a":
            self.anchors.append(a.get("href", "").strip())
        elif tag == "form":
            self.forms += 1
        elif tag in ("script", "style"):
            self._skip += 1
        if tag == "script":
            self.scripts += 1
            if a.get("type", "").lower() == "application/ld+json":
                self.ld_json += 1
            else:
                self.code_scripts += 1

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip:
            self.text_len += len(data.strip())


def _robots(url: str) -> tuple[bool, list[str]]:
    p = urlparse(url)
    r = fetch(f"{p.scheme}://{p.netloc}/robots.txt", max_kb=256)
    if not r["ok"]:
        return True, []  # no robots.txt = no restriction
    lines = r["text"].splitlines()
    rp = urllib.robotparser.RobotFileParser()
    rp.parse(lines)
    sitemaps = [l.split(":", 1)[1].strip() for l in lines if l.lower().startswith("sitemap:")]
    return rp.can_fetch(USER_AGENT, url), sitemaps


# ── The checks ───────────────────────────────────────────────────────────────

def _add(out, fid, status, severity, data=None):
    out.append({"id": fid, "status": status, "severity": severity, "data": data or {}})


def analyze(raw_url: str) -> dict:
    """Run every check on one homepage. Raises CheckError when the page can't be checked."""
    url = normalize_url(raw_url)
    allowed, sitemaps = _robots(url)
    if not allowed:
        raise CheckError("robots", "This website asks automated tools not to read it, so we respected that.")
    r = fetch(url)
    if not r["ok"] and url.startswith("https://"):
        http_url = "http://" + url[len("https://"):]  # many small-business sites still have no HTTPS
        r2 = fetch(http_url)
        if r2["ok"]:
            r, url = r2, http_url
    if not r["ok"]:
        raise CheckError("unreachable", f"We couldn't open that website ({r['error']}). Is it online?")

    page = _Page()
    try:
        page.feed(r["text"])
    except Exception:
        pass  # malformed HTML: check what was parsed
    final = r["final_url"]
    html_kb = round(r["bytes"] / 1024, 1)
    out = []

    _add(out, "https", "pass" if final.startswith("https://") else "fail", "high")
    _add(out, "viewport", "pass" if page.meta.get("viewport") else "fail", "high")
    _add(out, "speed", "warn" if r["elapsed_ms"] > SLOW_MS else "pass", "med", {"ms": r["elapsed_ms"]})
    _add(out, "html_size", "warn" if html_kb > LARGE_HTML_KB else "pass", "low", {"kb": html_kb})
    _add(out, "scripts", "warn" if page.scripts > MANY_SCRIPTS else "pass", "low", {"count": page.scripts})

    title = " ".join(page.title.split())
    if not title:
        _add(out, "title", "fail", "high")
    else:
        _add(out, "title", "pass" if 10 <= len(title) <= 65 else "warn", "low", {"length": len(title)})
    _add(out, "meta_desc", "pass" if page.meta.get("description", "").strip() else "fail", "med")
    _add(out, "h1", "pass" if page.h1 else "warn", "med")
    _add(out, "schema", "pass" if page.ld_json else "warn", "low")
    _add(out, "canonical", "pass" if any("canonical" in rel for rel in page.links_rel) else "warn", "low")
    _add(out, "share_preview", "pass" if (page.meta.get("og:title") or page.meta.get("og:image")) else "warn", "low")
    has_sitemap = bool(sitemaps)
    if not has_sitemap:
        p = urlparse(final)
        has_sitemap = fetch(f"{p.scheme}://{p.netloc}/sitemap.xml", max_kb=64)["ok"]
    _add(out, "sitemap", "pass" if has_sitemap else "warn", "low")

    hrefs = page.anchors
    tel = any(h.lower().startswith("tel:") for h in hrefs)
    mail = any(h.lower().startswith("mailto:") for h in hrefs)
    wa = any(re.search(r"(wa\.me|api\.whatsapp\.com|whatsapp://|web\.whatsapp\.com)", h, re.I) for h in hrefs)
    _add(out, "whatsapp", "pass" if wa else "warn", "med")
    _add(out, "tap_to_call", "pass" if tel else "warn", "med")
    _add(out, "contact", "pass" if (tel or mail or wa or page.forms) else "fail", "high")

    _add(out, "lang", "pass" if page.lang else "warn", "low")
    if page.imgs:
        sev = "med" if page.imgs_no_alt / page.imgs > 0.3 else "low"
        _add(out, "img_alt", "fail" if page.imgs_no_alt else "pass", sev,
             {"missing": page.imgs_no_alt, "total": page.imgs})

    return {"url": url, "final_url": final, "site_title": title[:120], "http_status": r["status"], "elapsed_ms": r["elapsed_ms"],
            "html_kb": html_kb, "score": score(out), "findings": out,
            # little visible text but scripts: the page is built in the browser, which we don't run
            "js_rendered": page.text_len < 200 and page.code_scripts > 0}


def score(findings: list[dict]) -> int:
    return max(0, 100 - sum(PENALTY.get((f["status"], f["severity"]), 0) for f in findings))
