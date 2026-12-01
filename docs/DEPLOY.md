# Deploying

The app is one Docker container: the web server (pages, sign-in, LiveKit tokens, browser-voice
fallback), the LiveKit agent worker, and headless Chromium for EspoCRM. Any host that runs a
Docker image with a public HTTPS URL works: Render, Railway, Fly.io, or a small VPS.

## Google Cloud Run (one command)

```bash
gcloud auth login                       # the Google account that owns the project
PROJECT=your-project-id bash deploy/cloudrun.sh
```
The script (run it from the project folder, in Cloud Shell or Git Bash):
- enables the needed APIs, and creates a Cloud Storage bucket plus a service account;
- converts your `.env` into Cloud Run environment variables (the temporary file is never committed
  or uploaded; `.gcloudignore` keeps `.env` and `data/` out of the build upload);
- builds the Dockerfile with Cloud Build and deploys **one always-on instance**: min = max = 1,
  CPU not throttled, 2 vCPU / 2 GiB, gen2, 60-minute request timeout. The voice agent must never
  sleep, and limits live in one process;
- sets `PUBLIC_BASE_URL` to the service URL and prints the two OAuth redirect URIs to add in Google Cloud.

**Health check on Cloud Run:** use `/health`. Cloud Run reserves `/healthz` and answers it with
its own 404 page.

**Data on Cloud Run:** the container disk is temporary. With `DATA_BACKUP_BUCKET` set (the script
does it), the SQLite database is restored from the bucket at start-up and backed up every 60 s and
on shutdown. **Granting minutes:** Cloud Run has no shell, so admins (`ADMIN_EMAILS`) use
**Settings → Billing → Admin** in the app.

**Cost:** always-on 2 vCPU / 2 GiB is roughly $60–100 a month (new accounts get $300 credit). Add
a budget alert. **Moving to Compute Engine later:** the same image works on a VM with a real
disk. Keep `DATA_BACKUP_BUCKET` to bring the data along: the VM restores it on first start.

## Quick path: Railway

Railway builds the repo's Dockerfile, gives you an https URL, has persistent volumes, and bills by
usage (the Hobby plan is $5/month and includes $5 of usage; this app typically uses a few dollars a
month at demo traffic).

1. **railway.com** → sign in with GitHub → **New Project** → **Deploy from GitHub repo** → pick
   `voiceAI` (allow Railway to access the repo). It starts building from the Dockerfile.
2. Open the service → **Settings → Networking → Generate Domain**. Note the URL, e.g.
   `https://voiceai-production.up.railway.app`.
3. **Variables → Raw Editor**: paste your `.env` (all keys), then change or add:
   ```
   PUBLIC_BASE_URL=https://voiceai-production.up.railway.app
   HEADLESS=true
   AUTH_DEV_BYPASS=false
   ```
   Don't set `WEB_HOST`, `WEB_PORT` or `PORT`; Railway and the Dockerfile handle them.
4. **Right-click the service → Attach volume** → mount path **`/srv/data`** (accounts, history,
   imports and Gmail connections live there).
5. **Settings → Deploy → Healthcheck path** `/health`. Under **Resources**, allow at least
   **2 GB memory** (each live conversation runs its own Chromium).
6. **Google Cloud → your OAuth client → Authorized redirect URIs**: add
   `https://<your-domain>/auth/google/callback` and `https://<your-domain>/auth/gmail/callback`.
7. **Redeploy** (Deployments → ⋮ → Redeploy). Open `https://<your-domain>/health`: `{"ok": true}`.
8. **Deploy logs** should show `registered worker` (the voice agent connected to LiveKit) and
   `action=web_ui ... auth=required`.

Your laptop can keep running `python run.py` against the same LiveKit project: each server only
accepts calls from rooms it created, and declines the others so LiveKit passes them on.

Grant minutes on Railway: service → **⋮ → Shell** (or `railway ssh`), then
`python run.py --grant their@email.com 30`.

## 1. Before you deploy

| You need | Where | Env vars |
|---|---|---|
| LiveKit Cloud project | cloud.livekit.io → Settings → API keys | `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` |
| OpenAI key (STT, TTS, default LLM) | platform.openai.com → API keys. **Set a monthly spend limit.** | `OPENAI_API_KEY` |
| Optional: Claude as the LLM | console.anthropic.com | `LLM_PROVIDER=anthropic`, `ANTHROPIC_API_KEY` |
| Session secret | `python -c "import secrets; print(secrets.token_urlsafe(48))"` | `SESSION_SECRET` |
| Your public URL | from the host, e.g. `https://voice-agent.onrender.com` | `PUBLIC_BASE_URL` |
| Google sign-in | console.cloud.google.com → APIs & Services → Credentials → *Create OAuth client ID* → *Web application*. Authorized redirect URI: `<PUBLIC_BASE_URL>/auth/google/callback`. Also fill in the OAuth consent screen (app name, your email). | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` |
| Email-code sign-in (Resend) | resend.com → add and verify your domain (DNS records) → API key. Without a verified domain, Resend only delivers to your own address. | `RESEND_API_KEY`, `RESEND_FROM="Voice Agent <login@yourdomain.com>"` |
| Your email and video | | `CONTACT_EMAIL`, `BUILD_VIDEO_URL` (YouTube/Loom/Vimeo/Drive link or .mp4) |

| Free minutes, admins | | `FREE_MINUTES=10`, `ADMIN_EMAILS=you@yourdomain.com` |

### Gmail ("Connect Gmail" in Settings → Email)
1. In the same Google Cloud project: **APIs & Services → Library → Gmail API → Enable**.
2. OAuth consent screen → **Data access / Scopes**: add `gmail.readonly` and `gmail.send`.
3. Add the redirect URI `<PUBLIC_BASE_URL>/auth/gmail/callback` to the OAuth client.
4. While the app is in **Testing**, add each person who should connect Gmail under **Test users** (up to 100).
   Opening Gmail to everyone requires Google's verification, which includes a security assessment, because
   `gmail.readonly` is a restricted scope.
5. `SESSION_SECRET` must be set and must stay the same: Gmail tokens are encrypted with a key derived from it.

### Persistent data
Accounts, free-minute usage, history, imported contacts and Gmail tokens are stored in SQLite under `DATA_DIR`
(`/srv/data` in the image). Attach a persistent disk there (Render: *Disks* → mount path `/srv/data`; Fly: a volume),
or everything resets on each deploy.

At least one sign-in method (Google or Resend) must be configured once `PUBLIC_BASE_URL` is set,
otherwise nobody can sign in. That's deliberate: the deployed app never runs without sign-in.

## 2. Size the machine

Each live conversation runs its own headless Chromium (~250–400 MB).
`MAX_CONCURRENT_SESSIONS=3` (the default) needs **about 2 GB RAM and 1–2 vCPU**. With 1 GB,
set `MAX_CONCURRENT_SESSIONS=1`.

## 3. Deploy

### Render
1. Push this repo to GitHub (`.env` is git-ignored, so keep it that way).
2. Render → *New* → *Web Service* → connect the repo → **Runtime: Docker**.
3. Instance type with ≥ 2 GB RAM. Health check path: `/health`.
4. Add the environment variables above, plus `HEADLESS=true`.
5. Deploy, then set `PUBLIC_BASE_URL` to the `https://…onrender.com` URL and redeploy.
6. Add `<PUBLIC_BASE_URL>/auth/google/callback` to the Google OAuth client's redirect URIs.

### Railway / Fly.io
Same image. Both inject `PORT`, which the app reads automatically. Fly: `fly launch` (it
detects the Dockerfile), `fly secrets set KEY=value …`, then `fly deploy`.

### Any VPS
```bash
docker build -t voice-agent .
docker run -d --restart unless-stopped -p 8080:8080 --env-file .env voice-agent
```
Put Caddy or nginx in front for HTTPS (`PUBLIC_BASE_URL` must be `https://…`, so session
cookies get the `Secure` flag).

## 4. Check it

1. `https://your-url/health` returns `{"ok": true}`.
2. Open `/`, then *Skip to the demo*. You should be sent to `/login`.
3. Sign in with Google or an email code, press **Start talking**, and say "Show me around".
4. Ask it to create a contact, then open the **EspoCRM · live browser** tab to watch it work.
5. In the host's logs, look for `action=token_issued`, then `crm.workflow … transition=…`, then `verification result=success`.

## 5. Giving someone more minutes (upgrades)

When someone emails you from the Upgrade button, run this against the deployed container (or locally with the same `DATA_DIR`):
```bash
python run.py --grant their@email.com 30   # +30 minutes
python run.py --usage                      # everyone's usage
```
On Render: *Shell* tab. On Fly: `fly ssh console -C "python run.py --grant their@email.com 30"`.

## 6. What protects your API budget

- Each account gets `FREE_MINUTES` of talk time in total; after that it's the Upgrade screen.
- Sign-in is required for everything that costs money. The browser shortcut uses a personal, revocable token.
- Sessions last at most 6 minutes (`MAX_SESSION_SECONDS`). When you go quiet, the agent asks once, then ends after 20 seconds of silence.
- Each person has one live session and a daily cap (`SESSIONS_PER_USER_PER_DAY`), and the server has a concurrency cap.
- Rate limits apply to sign-in, messages and POST requests; same-origin checks block cross-site requests; a strict CSP is set.
- Optional `ALLOWED_EMAILS` (e.g. `@yourcompany.com,reviewer@example.com`) limits who can sign in.
- Also set a monthly spend limit in OpenAI (and Anthropic) billing, as the final backstop.
