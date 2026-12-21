"""Run: py -3 -m unittest discover -s tests   (from the website-audit-tool folder)"""
import http.client
import io
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server  # noqa: E402
from sitedoctor import advice, checks, notify, stats  # noqa: E402

GOOD = b"""<!doctype html><html lang="en"><head><title>Kopi Teduh - cafe in Subang Bestari</title>
<meta name="viewport" content="width=device-width"><meta name="description" content="Quiet cafe.">
<meta property="og:image" content="/og.jpg"><link rel="canonical" href="/">
<script type="application/ld+json">{}</script></head><body><h1>Kopi Teduh</h1>
<a href="https://wa.me/60123456789">WhatsApp</a><a href="tel:+60123456789">Call</a><img src="a.jpg" alt="Cafe"></body></html>"""
SPA = b"<html><head><title>App</title><script src='app.js'></script></head><body><div id='root'></div></body></html>"
BAD = b"<html><head></head><body><img src='a.jpg'><img src='b.jpg'><p>Hello</p></body></html>"


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        pages = {"/good/": GOOD, "/bad/": BAD, "/spa/": SPA, "/sitemap.xml": b"<urlset/>",
                 "/robots.txt": b"User-agent: *\nDisallow: /private/\n"}
        body = pages.get(self.path)
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body or b"no")

    def log_message(self, *a):
        pass


def serve(handler):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"


class UrlSafety(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(checks.normalize_url(" kopiteduh.com.my "), "https://kopiteduh.com.my")
        for bad in ["", "hello", "a b.com", "ftp://x.com", "https://user:pw@x.com", "x" * 301 + ".com"]:
            with self.assertRaises(checks.CheckError, msg=bad):
                checks.normalize_url(bad)

    def test_private_addresses_blocked(self):
        for url in ["http://127.0.0.1/", "http://localhost/", "http://10.0.0.5/", "http://169.254.169.254/latest/",
                    "http://[::1]/", "http://192.168.1.1/", "https://example.com:8443/"]:
            with self.assertRaises(checks.CheckError, msg=url) as cm:
                checks.assert_public(url)
            self.assertEqual(cm.exception.code, "blocked")

    def test_bad_port_is_a_friendly_error(self):
        for bad in ("example.com:99999", "example.com:abc"):
            with self.assertRaises(checks.CheckError, msg=bad) as cm:
                checks.normalize_url(bad)
            self.assertEqual(cm.exception.code, "bad_url")
        with self.assertRaises(checks.CheckError):
            checks.assert_public("http://example.com:99999/")  # e.g. from a redirect

    def test_slow_drip_page_hits_the_deadline(self):
        class Drip(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                try:
                    for _ in range(20):
                        self.wfile.write(b"<" * 70000)  # each chunk arrives well inside the read timeout
                        self.wfile.flush()
                        time.sleep(0.5)
                except OSError:
                    pass

            def log_message(self, *a):
                pass
        httpd, base = serve(Drip)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        with mock.patch.object(checks, "assert_public", lambda url: None), mock.patch.object(checks, "DEADLINE", 1.5):
            start = time.monotonic()
            r = checks.fetch(base + "/")
        self.assertEqual((r["ok"], r.get("error")), (False, "too slow"))
        self.assertLess(time.monotonic() - start, 5)

    def test_redirect_to_private_blocked(self):
        req = urllib.request.Request("https://example.com/")
        with self.assertRaises(checks.CheckError):
            checks._SafeRedirects().redirect_request(req, None, 302, "Found", {}, "http://169.254.169.254/")


class Analyze(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd, cls.base = serve(Fixture)
        cls.guard = mock.patch.object(checks, "assert_public", lambda url: None)  # fixture lives on loopback
        cls.guard.start()

    @classmethod
    def tearDownClass(cls):
        cls.guard.stop()
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def test_good_page(self):
        r = checks.analyze(self.base + "/good/")
        status = {f["id"]: f["status"] for f in r["findings"]}
        self.assertEqual(status["https"], "fail")  # fixture is plain http
        for fid in ("viewport", "title", "meta_desc", "h1", "schema", "canonical", "share_preview",
                    "sitemap", "whatsapp", "tap_to_call", "contact", "lang", "img_alt"):
            self.assertEqual(status[fid], "pass", fid)
        self.assertEqual(r["score"], 85)
        self.assertEqual(len(r["findings"]), 17)

    def test_bad_page(self):
        r = checks.analyze(self.base + "/bad/")
        status = {f["id"]: f["status"] for f in r["findings"]}
        for fid in ("viewport", "title", "meta_desc", "contact", "img_alt"):
            self.assertEqual(status[fid], "fail", fid)
        self.assertLess(r["score"], 50)
        rep = advice.build(r)
        self.assertEqual(rep["band"], "red")
        self.assertEqual({v["key"]: v["status"] for v in rep["vitals"]}["phones"], "fail")
        self.assertEqual(rep["todo"][0]["id"], "https")  # high severity fails come first
        self.assertIn("2 of 2 images", next(t["text"] for t in rep["todo"] if t["id"] == "img_alt"))

    def test_js_built_page_flagged(self):
        self.assertTrue(checks.analyze(self.base + "/spa/")["js_rendered"])
        self.assertFalse(checks.analyze(self.base + "/good/")["js_rendered"])
        self.assertIn("JavaScript", advice.build(checks.analyze(self.base + "/spa/"))["note"])

    def test_robots_respected(self):
        with self.assertRaises(checks.CheckError) as cm:
            checks.analyze(self.base + "/private/")
        self.assertEqual(cm.exception.code, "robots")


class Advice(unittest.TestCase):
    def finding(self, fid, status, sev="low", data=None):
        return {"id": fid, "status": status, "severity": sev, "data": data or {}}

    def test_bands_and_verdict(self):
        self.assertEqual([advice.band(s) for s in (100, 80, 79, 50, 49)], ["green", "green", "yellow", "yellow", "red"])
        self.assertEqual(advice.verdict(62, 3), {"before": "Not bad, but ", "mark": "3 things", "after": " are costing you visitors."})
        self.assertEqual(advice.verdict(100, 0)["mark"], "nothing")

    def test_speed_pass_note(self):
        rep = advice.build({"score": 100, "findings": [self.finding("speed", "pass", "med", {"ms": 1234}),
                                                       self.finding("html_size", "pass", "low", {"kb": 20})]})
        self.assertEqual(rep["vitals"][0]["note"], "Loaded in 1.2 s")

    def test_ai_cannot_add_or_overflow(self):
        result = {"score": 80, "site_title": "Shop", "findings": [self.finding("meta_desc", "fail", "med")]}
        answer = {"candidates": [{"content": {"parts": [{"text": json.dumps({"items": [
            {"id": "meta_desc", "title": "Describe your shop for Google", "text": "Add 1–2 short sentences about your shop."},
            {"id": "made_up", "title": "Buy our plan", "text": "x"},
        ]})}]}}]}
        fake = mock.MagicMock()
        fake.__enter__.return_value.read.return_value = json.dumps(answer).encode()
        with mock.patch.dict("os.environ", {"GEMINI_API_KEY": "test"}), \
                mock.patch("urllib.request.urlopen", return_value=fake):
            rep = advice.build(result)
        self.assertTrue(rep["ai"])
        self.assertEqual([t["title"] for t in rep["todo"]], ["Describe your shop for Google"])

    def test_ai_picks_available_model_after_404(self):
        advice._picked["model"] = ""
        self.addCleanup(advice._picked.update, model="")
        result = {"score": 80, "findings": [self.finding("meta_desc", "fail", "med")]}

        def reply(data):
            fake = mock.MagicMock()
            fake.__enter__.return_value.read.return_value = json.dumps(data).encode()
            return fake
        models = {"models": [{"name": f"models/{n}", "supportedGenerationMethods": ["generateContent"]} for n in
                             ("gemini-3.5-flash-lite", "gemini-3.9-flash-preview", "gemini-3.6-flash", "gemini-3.6-flash-image")]}
        answer = {"candidates": [{"content": {"parts": [{"text": json.dumps(
            {"items": [{"id": "meta_desc", "title": "Describe your shop", "text": "Add 1–2 short sentences about your shop."}]})}]}}]}
        gone = urllib.error.HTTPError("u", 404, "Not Found", {}, io.BytesIO(b"{}"))
        with mock.patch.dict("os.environ", {"GEMINI_API_KEY": "test", "GEMINI_MODEL": "gemini-old"}), \
                mock.patch("urllib.request.urlopen", side_effect=[gone, reply(models), reply(answer)]) as urlopen:
            rep = advice.build(result)
        self.assertTrue(rep["ai"])
        self.assertEqual(advice._picked["model"], "gemini-3.6-flash")
        self.assertIn("gemini-3.6-flash:generateContent", urlopen.call_args.args[0].full_url)

    def test_ai_busy_tries_lite_once(self):
        advice._picked["model"] = ""
        result = {"score": 80, "findings": [self.finding("meta_desc", "fail", "med")]}

        def reply(data):
            fake = mock.MagicMock()
            fake.__enter__.return_value.read.return_value = json.dumps(data).encode()
            return fake
        models = {"models": [{"name": f"models/{n}", "supportedGenerationMethods": ["generateContent"]}
                             for n in ("gemini-3.6-flash", "gemini-3.5-flash-lite")]}
        answer = {"candidates": [{"content": {"parts": [{"text": json.dumps(
            {"items": [{"id": "meta_desc", "title": "Describe your shop", "text": "Add 1–2 short sentences about your shop."}]})}]}}]}
        busy = urllib.error.HTTPError("u", 503, "Unavailable", {}, io.BytesIO(b"{}"))
        with mock.patch.dict("os.environ", {"GEMINI_API_KEY": "test", "GEMINI_MODEL": "gemini-3.6-flash"}), \
                mock.patch("urllib.request.urlopen", side_effect=[busy, reply(models), reply(answer)]) as urlopen:
            rep = advice.build(result)
        self.assertTrue(rep["ai"])
        self.assertIn("gemini-3.5-flash-lite:generateContent", urlopen.call_args.args[0].full_url)
        self.assertEqual(advice._picked["model"], "")  # busy is temporary: the main model stays

    def test_ai_rewrite_checks(self):
        original = {"text": "It took 3.8 seconds to load in our test."}
        self.assertTrue(advice.acceptable(original, "Speed up your cafe page", "Your page took 3.8 seconds to open."))
        self.assertFalse(advice.acceptable(original, "Reach your ADIM Studio studio", "It took 3.8 seconds."))  # doubled word
        self.assertFalse(advice.acceptable(original, "Speed up", "Your page is slow."))  # lost the number
        self.assertFalse(advice.acceptable(original, "", "It took 3.8 seconds."))
        self.assertFalse(advice.acceptable(original, None, "It took 3.8 seconds."))
        self.assertFalse(advice.acceptable(original, "Speed up", "It took 3.8 seconds. Call 012-345 6789."))  # added number
        self.assertFalse(advice.acceptable(original, "Speed up", "It took 3.8 seconds. Visit fixit.example."))  # website
        self.assertFalse(advice.acceptable(original, "Speed up", "It took 3.8 seconds. Email a@b.my."))  # email
        self.assertFalse(advice.acceptable(original, "Speed up", "It took 3.8 seconds, see https://x.io"))  # link
        self.assertTrue(advice.acceptable(original, "Speed up", "It took 3.8 seconds, e.g. on mobile data."))

    def test_ai_prompt_has_site_and_schema(self):
        result = {"score": 80, "final_url": "https://www.kopiteduh.com.my/", "site_title": "Kopi Teduh",
                  "findings": [self.finding("meta_desc", "fail", "med")]}
        with mock.patch.dict("os.environ", {"GEMINI_API_KEY": "test", "GEMINI_MODEL": "m"}), \
                mock.patch("urllib.request.urlopen", side_effect=OSError("offline")) as urlopen:
            advice.build(result)
        sent = json.loads(urlopen.call_args.args[0].data)
        self.assertIn("www.kopiteduh.com.my", sent["contents"][0]["parts"][0]["text"])
        self.assertIn("Rewrite EVERY item", sent["contents"][0]["parts"][0]["text"])
        self.assertIn("responseSchema", sent["generationConfig"])

    def test_ai_failure_keeps_templates(self):
        result = {"score": 80, "findings": [self.finding("meta_desc", "fail", "med")]}
        with mock.patch.dict("os.environ", {"GEMINI_API_KEY": "test"}), \
                mock.patch("urllib.request.urlopen", side_effect=OSError("quota")):
            rep = advice.build(result)
        self.assertFalse(rep["ai"])
        self.assertEqual(rep["todo"][0]["title"], "Tell Google what you sell")


class Notify(unittest.TestCase):
    def test_whatsapp(self):
        self.assertEqual(notify.clean_whatsapp("012-345 6789"), "60123456789")
        self.assertEqual(notify.clean_whatsapp("+60 11-2345 6789"), "601123456789")
        for bad in ["12345", "03-1234 5678", "abc", ""]:
            with self.assertRaises(notify.NotifyError, msg=bad):
                notify.clean_whatsapp(bad)

    def test_email(self):
        self.assertEqual(notify.clean_email(" a@b.my "), "a@b.my")
        for bad in ["a@b", "a b@c.com", "<x>@y.com", ""]:
            with self.assertRaises(notify.NotifyError, msg=bad):
                notify.clean_email(bad)


def reset_stats():
    for d in (stats._days, stats._seen, stats._live):
        d.clear()
    stats._dirty.clear()


class Stats(unittest.TestCase):
    def setUp(self):
        reset_stats()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(notify, "ROOT", Path(self.tmp.name))
        p.start()
        self.addCleanup(p.stop)
        for k in ("LEADS_WEBHOOK_URL", "LEADS_TOKEN"):
            server.os.environ.pop(k, None)

    def test_counts_visitors_once_and_live(self):
        a = stats.visitor_key("1.1.1.1", "Chrome")
        b = stats.visitor_key("2.2.2.2", "Chrome")
        self.assertEqual(a, stats.visitor_key("1.1.1.1", "Chrome"))
        for key, view in ((a, True), (a, True), (a, False), (b, True)):
            stats.ping(key, view)
        stats.count("scans")
        snap = stats.snapshot()
        self.assertEqual(snap["live"], 2)
        self.assertEqual((snap["today"]["views"], snap["today"]["visitors"], snap["today"]["scans"]), (3, 2, 1))
        with mock.patch.object(stats.time, "time", return_value=stats.time.time() + 200):
            self.assertEqual(stats.snapshot()["live"], 0)

    def test_save_and_load_file(self):
        stats.count("scans")
        stats.flush()
        reset_stats()
        stats.load()
        self.assertEqual(stats.snapshot()["all_time"]["scans"], 1)

    def test_failed_save_is_retried(self):
        stats.count("emails")
        with mock.patch.dict("os.environ", {"LEADS_WEBHOOK_URL": "https://x.example", "LEADS_TOKEN": "t"}), \
                mock.patch.object(notify, "_post_json", side_effect=OSError("down")):
            stats.flush()
        self.assertEqual(stats._dirty, {stats.today()})


class Server(unittest.TestCase):
    REPORT = {"url": "https://kopiteduh.com.my/", "final_url": "https://kopiteduh.com.my/", "site_title": "Kopi",
              "score": 62, "findings": [{"id": "meta_desc", "status": "fail", "severity": "med", "data": {}}]}

    def setUp(self):
        server._hits.clear()
        server._sessions.clear()
        reset_stats()
        self.tmp = tempfile.TemporaryDirectory()
        patches = [mock.patch.object(checks, "analyze", return_value=self.REPORT),
                   mock.patch.object(notify, "ROOT", Path(self.tmp.name)),
                   mock.patch.dict("os.environ", {}, clear=False)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        for k in ("LEADS_WEBHOOK_URL", "LEADS_TOKEN", "BREVO_API_KEY", "MAIL_FROM", "GEMINI_API_KEY", "STATS_PASSWORD"):
            server.os.environ.pop(k, None)
        self.httpd, self.base = serve(server.Handler)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.addCleanup(self.tmp.cleanup)

    def call(self, path, body=None, headers=None, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.base + path, data=data,
                                     headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read() or b"{}"), r.headers
        except urllib.error.HTTPError as e:
            with e:
                text = e.read()
            return e.code, json.loads(text) if text.startswith(b"{") else {}, e.headers

    def test_check_then_lead(self):
        status, data, headers = self.call("/api/check", {"url": "kopiteduh.com.my"})
        self.assertEqual(status, 200)
        self.assertEqual((data["score"], data["band"]), (62, "yellow"))
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        status, err, _ = self.call("/api/lead", {"id": data["id"], "whatsapp": "0123456789"})
        self.assertEqual((status, err["code"]), (400, "notify"))  # no consent
        status, ok, _ = self.call("/api/lead", {"id": data["id"], "whatsapp": "012-345 6789", "consent": True})
        self.assertEqual(status, 200)
        saved = json.loads((Path(self.tmp.name) / "data" / "leads.jsonl").read_text(encoding="utf-8"))
        self.assertEqual((saved["WhatsApp"], saved["Score"], saved["Consent"]), ("60123456789", 62, "yes"))

    def test_check_deadline(self):
        def slow(url):
            time.sleep(2)
            return self.REPORT
        with mock.patch.object(checks, "analyze", side_effect=slow), mock.patch.object(server, "CHECK_DEADLINE", 0.5):
            status, data, _ = self.call("/api/check", {"url": "kopiteduh.com.my"})
        self.assertEqual((status, data["code"]), (422, "too_slow"))

    def test_one_check_at_a_time_per_visitor(self):
        def slow(url):
            time.sleep(1)
            return self.REPORT
        results = []
        with mock.patch.object(checks, "analyze", side_effect=slow):
            threads = [threading.Thread(target=lambda: results.append(self.call("/api/check", {"url": "a.com"})[0]))
                       for _ in range(2)]
            for t in threads:
                t.start()
                time.sleep(0.2)
            for t in threads:
                t.join()
        self.assertEqual(sorted(results), [200, 429])

    def test_https_headers_and_cookie(self):
        self.assertEqual(server.Handler.timeout, 20)
        host, port = self.base.split("//")[1].split(":")
        conn = http.client.HTTPConnection(host, int(port), timeout=10)
        conn.request("GET", "/healthz", headers={"X-Forwarded-Proto": "https"})
        self.assertIn("max-age", conn.getresponse().getheader("Strict-Transport-Security") or "")
        conn.close()
        server.os.environ["STATS_PASSWORD"] = "pw"
        self.addCleanup(server.os.environ.pop, "STATS_PASSWORD", None)
        for host_header, secure in (("site-doctor.example", True), (f"127.0.0.1:{port}", False)):
            conn = http.client.HTTPConnection(host, int(port), timeout=10)
            conn.request("POST", "/api/stats/login", body=json.dumps({"password": "pw"}),
                         headers={"Content-Type": "application/json", "Host": host_header})
            cookie = conn.getresponse().getheader("Set-Cookie")
            conn.close()
            self.assertEqual("; Secure" in cookie, secure, host_header)

    def test_rate_limit(self):
        codes = [self.call("/api/check", {"url": "kopiteduh.com.my"})[0] for _ in range(5)]
        self.assertEqual(codes, [200, 200, 200, 200, 429])

    def test_client_ip_header(self):
        self.assertEqual(self.call("/api/whoami")[1]["ip"], "127.0.0.1")  # header ignored unless configured
        with mock.patch.object(server, "CLIENT_IP_HEADER", "True-Client-IP"):
            req = urllib.request.Request(self.base + "/api/whoami", headers={"True-Client-IP": "203.0.113.7"})
            with urllib.request.urlopen(req) as r:
                self.assertEqual(json.loads(r.read())["ip"], "203.0.113.7")

    def test_request_guards(self):
        self.assertEqual(self.call("/api/check", {"url": "x.com"}, {"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.call("/api/check", {"url": "x.com"}, {"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.call("/api/check", raw=b"{" + b" " * 5000 + b"}")[0], 413)
        self.assertEqual(self.call("/api/lead", {"id": "nope", "whatsapp": "0123456789", "consent": True})[0], 400)
        self.assertEqual(self.call("/api/email", {"id": "x", "email": "a@b.my"})[0], 404)  # email not configured

    def test_stats_login_and_counts(self):
        self.assertEqual(self.call("/api/ping", {"view": True})[0], 200)
        self.call("/api/check", {"url": "kopiteduh.com.my"})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(self.base + "/stats")
        self.assertEqual(cm.exception.code, 404)  # no password set = stats page off
        server.os.environ["STATS_PASSWORD"] = "correct horse"
        self.addCleanup(server.os.environ.pop, "STATS_PASSWORD", None)
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(self.base + "/api/stats")
        self.assertEqual(cm.exception.code, 401)
        self.assertEqual(self.call("/api/stats/login", {"password": "nope"})[0], 401)
        status, _, headers = self.call("/api/stats/login", {"password": "correct horse"})
        self.assertEqual(status, 200)
        cookie = headers["Set-Cookie"].split(";")[0]
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        req = urllib.request.Request(self.base + "/api/stats", headers={"Cookie": cookie})
        with urllib.request.urlopen(req) as r:
            snap = json.loads(r.read())
        self.assertEqual((snap["live"], snap["today"]["views"], snap["today"]["scans"]), (1, 1, 1))
        self.call("/api/stats/logout", {}, {"Cookie": cookie})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req)
        self.assertEqual(cm.exception.code, 401)

    def test_login_rate_limited(self):
        server.os.environ["STATS_PASSWORD"] = "pw"
        self.addCleanup(server.os.environ.pop, "STATS_PASSWORD", None)
        codes = [self.call("/api/stats/login", {"password": "x"})[0] for _ in range(6)]
        self.assertEqual(codes, [401] * 5 + [429])

    def test_static_files(self):
        with urllib.request.urlopen(self.base + "/") as r:
            self.assertIn(b"Site Doctor", r.read())
        for path in ("/static/../server.py", "/static/..%2Fserver.py", "/server.py", "/.env"):
            with self.assertRaises(urllib.error.HTTPError, msg=path) as cm:
                urllib.request.urlopen(self.base + path)
            self.assertEqual(cm.exception.code, 404)


if __name__ == "__main__":
    unittest.main()
