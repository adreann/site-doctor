# Site Doctor

**A free website check-up for Malaysian small businesses.** Paste a website address and in about 10 seconds you get a health score, five vital signs and a plain-English to-do list, rewritten by AI for that business.

**Live:** https://site-doctor-aouh.onrender.com
<sub>Runs on Render's free plan: after a quiet spell, the first check can take up to a minute while the server wakes up.</sub>

![Site Doctor report: a green 82/100 score sign, five vital signs and an AI-written to-do list](docs/screenshots/report-desktop.png)

Built by Adrian for [ADIM Studio](https://adreann.github.io/adim-studio-website/), my freelance web studio. Site Doctor doubles as a lead magnet: owners who'd rather not fix things themselves can ask the studio for help in one tap.

## What it does

- **Score out of 100 on a warning sign.** Red under 50, yellow 50–79, green 80+, with a traffic light and a one-line verdict ("Not bad, but 3 things are costing you visitors").
- **Five vital signs:** Speed, Phones, Google, Contact and Safety, each marked Good, Check or Fix.
- **17 homepage checks:** HTTPS, mobile viewport, load time, page weight, scripts, title, description, main heading, structured data, canonical URL, sitemap, share preview, WhatsApp link, tap-to-call, contact options, page language and image descriptions.
- **AI to-do list.** Google Gemini rewrites each fix in warm, plain English for the visitor's kind of business. It only sees what was measured, and every rewrite is checked before it's shown.
- **Effort tags** on every fix ("10 min · DIY", "1 hr · we can help").
- **Save as PDF** with a print-ready layout, plus optional email.
- **"Ask for help"** sends the visitor's WhatsApp number, with consent, to a Google Sheet.
- **Private `/stats` page** for the owner: people on the site right now, plus visitors, page views, scans and help requests over time.

## Screenshots

| Home | On a phone |
|---|---|
| ![Home page with the website address box](docs/screenshots/home-desktop.png) | <img src="docs/screenshots/report-mobile.png" alt="Score sign and vital signs on a phone" width="300"> |

| Owner stats | Save as PDF |
|---|---|
| ![Private stats page with the live visitor count and totals](docs/screenshots/stats.png) | ![Print layout of a report](docs/screenshots/report-print.png) |

## How it works

```mermaid
flowchart LR
    A[Visitor's browser] -- website address --> B[Python server on Render]
    B -- fetches 1 page, obeys robots.txt --> C[The business website]
    B --> D[17 checks + score]
    D --> E[Plain-English fixes]
    E -- optional --> F[Google Gemini rewrite]
    F --> G[Report: score, vital signs, to-do list]
    G --> A
    A -- Ask for help, with consent --> H[Google Sheet via Apps Script]
    B -- daily usage totals --> H
```

## Built with

| Part | Technology |
|---|---|
| Server | Python standard library only (`http.server`, `urllib`, `html.parser`): no packages to install |
| Page | Hand-written HTML, CSS and JavaScript, no framework |
| AI | Google Gemini API (free tier), with automatic model selection and a fallback |
| Leads and stats storage | Google Sheets through a Google Apps Script web app |
| Email (optional) | Brevo transactional email API |
| Hosting | Render (free web service), deployed from this repository |

## Security and privacy

- **No fetching of private addresses.** Every address and redirect is resolved and refused if it isn't a public internet address (SSRF protection).
- **Per-visitor rate limits.** 4 checks a minute, 30 a day and one at a time, keyed on Cloudflare's `True-Client-IP`, which visitors can't fake.
- **Slow-site protection.** Each page download has a 15-second overall deadline and a 1 MB limit, each check a 30-second cap, and stalled incoming connections are dropped after 20 seconds, so a deliberately slow website can't tie up the tool.
- **Locked-down page.** A strict Content Security Policy, a same-origin check and size limits on every request, and all text inserted with `textContent` (no `innerHTML`).
- **AI guardrails.** The checked site's title is treated as untrusted. A rewrite is rejected if it adds or drops a number, contains a link, email or website name, repeats a word, or isn't a real finding, and the built-in text is used instead.
- **HTTPS only.** HSTS is sent on HTTPS, and the stats login cookie is always `Secure`, `HttpOnly` and `SameSite=Strict`.
- **Anonymous stats.** Visits are counted with a daily-salted hash: no cookies and no stored IP addresses. The stats page is password-protected, with a login lockout.
- **Consent first.** A WhatsApp number is only sent when the visitor ticks the consent box (PDPA), and Sheet cells are protected against formula injection.

## Run it locally

```powershell
py -3 server.py
```

Open http://127.0.0.1:8080. Every check works without any settings.

To turn on the optional features, create a file called `.env` next to `server.py`, with one `NAME=value` per line. It's git-ignored, so it never leaves your PC. On Render, set the same names in the service's **Environment** tab instead.

| Setting | What it turns on |
|---|---|
| `GEMINI_API_KEY` | AI-written to-do list (free key from https://aistudio.google.com/apikey) |
| `GEMINI_MODEL` | Which Gemini model to use, e.g. `gemini-3.5-flash-lite` |
| `STATS_PASSWORD` | The private `/stats` page (leave empty to switch it off) |
| `LEADS_WEBHOOK_URL`, `LEADS_TOKEN` | Saving help requests and usage totals to Google Sheets (see `apps-script/site-doctor-leads.gs`) |
| `BREVO_API_KEY`, `MAIL_FROM`, `MAIL_FROM_NAME` | The "Email it to me" option |
| `TRUSTED_PROXY_HOPS`, `CLIENT_IP_HEADER` | Reading the real visitor IP behind a proxy (set by `render.yaml`; leave empty locally) |

Never put real keys or passwords anywhere else in the repository.

### Tests

```powershell
py -3 -m unittest discover -s tests
```

32 tests cover the private-address guard, the checks against local test pages, scoring and advice, the AI rewrite rules and fallbacks, usage stats, login, and every API endpoint (rate limits, origin check, size limits, static file paths).

## Project structure

| Part | File |
|---|---|
| Web server, routes, rate limits, security headers | `server.py` |
| 17 homepage checks + private-address guard | `sitedoctor/checks.py` |
| Vital signs, verdict, to-do text, Gemini rewrite | `sitedoctor/advice.py` |
| Email (Brevo) and leads | `sitedoctor/notify.py` |
| Anonymous usage counts | `sitedoctor/stats.py` |
| Public page | `static/index.html`, `static/app.css`, `static/app.js` |
| Owner stats page | `static/stats.html`, `static/stats.css`, `static/stats.js` |
| Google Sheet web app (leads + stats tables) | `apps-script/site-doctor-leads.gs` |
| Render setup | `render.yaml` |
| Original plan diagram and screenshots | `docs/` |

The score starts at 100 and loses points per problem: 8–15 for big problems and 2–5 for small ones.

## Deploy your own (Render, free)

1. Fork this repository.
2. On render.com: **New → Blueprint**, then pick your fork. `render.yaml` sets everything up.
3. In the service's **Environment** tab, fill in what you want to use:
   - `GEMINI_API_KEY`: a free key from https://aistudio.google.com/apikey. `GEMINI_MODEL` picks the model, and `gemini-3.5-flash-lite` works well on the free tier.
   - `LEADS_WEBHOOK_URL` and `LEADS_TOKEN`: follow the steps at the top of `apps-script/site-doctor-leads.gs`. The same web app stores the daily usage totals and formats both tabs as tables.
   - `STATS_PASSWORD`: a long password of your own for `/stats`. Leave it empty to switch the stats page off.
   - `BREVO_API_KEY` and `MAIL_FROM` (optional): a free Brevo account with a verified sender address.
4. Open your `.onrender.com` address and run a check.

Anything left empty switches off cleanly: no AI key means built-in text, no email key hides the email box, and without the leads webhook, leads and stats go to `data/`. Render's free disk is wiped on restart, so set the webhook before you share the link.

## Usage stats

Open `/stats` and log in with `STATS_PASSWORD`. The page refreshes every 5 seconds.

- **On the site right now:** open Site Doctor tabs that pinged in the last 75 seconds. A tab pings when it opens and every 30 seconds while it's visible.
- **Visitors:** counted once per person per day. A server restart picks a new salt, so someone who visits before and after a restart on the same day counts twice.
- **Saving:** totals are saved every 2 minutes and when Render stops the server.

## Known limits

- **JavaScript-built sites** (React and similar) are checked from their raw HTML, so headings and links built in the browser can look missing. The report warns the visitor when it spots one.
- **Very slow sites** (over 15 seconds to send their homepage) are reported as unreachable rather than scored.
- **Shared connections:** people behind one office or mobile network share an IP, so they share the check limits and wait for each other's check to finish.
- **Homepage only.** Site Doctor checks one page and doesn't run a real browser, so visual design and real phone rendering aren't judged.
- **Rate limits and stats logins live in memory**, so a restart resets them. Usage totals are safe in the Sheet.
- **DNS rebinding:** a DNS answer that changes between the safety check and the connection isn't caught. This is acceptable on Render, where nothing private sits next to the app.
- **Save as PDF** uses the browser's print dialog. There's no server-side PDF.
