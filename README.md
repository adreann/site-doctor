# Site Doctor

A free website check-up by ADIM Studio. A business owner pastes their website address and gets:

- a health score out of 100 on a red / yellow / green warning sign
- five vital signs (Speed, Phones, Google, Contact, Safety)
- a plain-English to-do list with effort tags, optionally rewritten by Google Gemini
- Save as PDF, an optional emailed copy, and an opt-in "Ask for help" WhatsApp request to ADIM Studio
- a private `/stats` page for the owner: people on the site right now, plus visitors, page views, scans, help requests and emails for today, the last 7 days, all time and each of the last 14 days

Python standard library only: no packages to install.

## Run it locally

```powershell
cd D:\Internship\FreeTime\website-audit-tool
py -3 server.py
```

Open http://127.0.0.1:8080. Copy `.env.example` to `.env` to turn on AI text, email or the leads sheet.

## Tests

```powershell
py -3 -m unittest discover -s tests
```

Covers the URL safety guard (private addresses, redirects), the checks against local test pages, scoring, advice, the AI fallback, input cleaning and every API endpoint (rate limits, origin check, size limits, static file paths).

## How it works

| Part | File |
|---|---|
| Web server, rate limits, security headers | `server.py` |
| 17 homepage checks + private-address guard | `sitedoctor/checks.py` (ported from `D:\WebDevBusiness\mkt\audit.py`) |
| Vital signs, verdict, to-do text, Gemini rewrite | `sitedoctor/advice.py` |
| Email (Brevo) and leads (Google Sheet) | `sitedoctor/notify.py`, `apps-script/site-doctor-leads.gs` |
| Anonymous usage counts and the `/stats` page | `sitedoctor/stats.py`, `static/stats.html`, `static/stats.js`, `static/stats.css` |
| Page | `static/index.html`, `static/app.css`, `static/app.js` |
| Plan diagram and screenshots | `docs/` |

Score: start at 100 and subtract per problem (big problems 8–15 points, small ones 2–5). 80+ is green, 50–79 yellow, under 50 red.

## Deploy to Render (free)

1. Push this folder to a GitHub repository (`.env` and `data/` are git-ignored).
2. On render.com: New > Blueprint > pick the repo. `render.yaml` sets everything up.
3. In the service's Environment tab, fill in the keys you want:
   - `GEMINI_API_KEY`: free key from https://aistudio.google.com/apikey
   - `BREVO_API_KEY` and `MAIL_FROM`: free Brevo account with a verified sender address
   - `LEADS_WEBHOOK_URL` and `LEADS_TOKEN`: follow the steps at the top of `apps-script/site-doctor-leads.gs` (the same web app also stores the daily usage totals)
   - `STATS_PASSWORD`: a long password of your own for `/stats`. Leave it empty to switch the stats page off.
4. Open the `.onrender.com` address and run a check.

Anything left empty switches off cleanly: no AI key means template text, no email key hides the email box, and no leads webhook means leads are written to `data/leads.jsonl`. Render's free disk is wiped on every restart, so set the webhook before going live.

## Usage stats

Open `/stats` and log in with `STATS_PASSWORD`. The page refreshes every 10 seconds.

- **On the site right now:** open Site Doctor tabs that pinged in the last 75 seconds. A tab pings when it opens and every 30 seconds while it's visible.
- **Visitors:** counted once per person per day, using a hash of IP address + browser + a random salt that changes daily and is never saved. No cookies, and no IP addresses are stored. A server restart picks a new salt, so someone who visits before and after a restart on the same day counts twice.
- **Saving:** totals are saved every 2 minutes and when Render stops the server, to the "Site Doctor stats" tab of the Google Sheet, or to `data/stats.json` when no webhook is set. Without the Sheet, Render's free disk loses them on restart.
- Login sessions live in memory, so you log in again after the server restarts.

## Known limits

- **Sleeping server:** the free Render plan sleeps after about 15 idle minutes, so the next check takes up to a minute. The page tells the visitor while it waits.
- **JavaScript-built sites** (React and similar) are checked from their raw HTML. Headings and contact links built in the browser can look missing. The report says so when it spots such a page.
- **Rate limits** live in memory: 4 checks a minute and 30 a day per visitor. A restart resets them. On Render the visitor's IP comes from Cloudflare's `True-Client-IP` header (`CLIENT_IP_HEADER` in `render.yaml`), because Render adds its own proxy address to the end of `X-Forwarded-For`. `/api/whoami` shows a visitor the address the server sees for them.
- **Private-address guard:** it checks every address and redirect before fetching. A DNS answer that changes between that check and the connection (DNS rebinding) isn't caught. This is acceptable on Render, where nothing private sits next to the app.
- **Save as PDF** uses the browser's print dialog ("Save as PDF" as the printer). There's no server-side PDF.
- **Gemini model name:** `GEMINI_MODEL` (default `gemini-flash-latest`). If Google answers "not found" because a model was retired or renamed, Site Doctor asks Google which models the key can use, switches to the newest Flash model, and logs `AI model ... switched to ...`.
