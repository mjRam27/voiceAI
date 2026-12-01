# Manoj's Voice Agents: a voice agent that creates verified contacts in EspoCRM

You talk to the agent ("Create a contact for John Smith"), it asks for whatever is missing,
accepts corrections at any point up to the moment it clicks **Save**, and drives a real
Chromium browser through EspoCRM's public demo. It says the contact was created only after
the record has been read back from EspoCRM and matched field by field. One workflow,
**Create Contact**, built to be reliable rather than broad.

**Live demo:** https://voiceai-495529535038.europe-west3.run.app ·
**Technical notes (PDF):** [docs/TECHNICAL_NOTES.pdf](docs/TECHNICAL_NOTES.pdf), covering the stack,
the architecture, and how the agent reads and interacts with the interface.

Around that core is a deployable web app:

- **Welcome page** (`/`): animated intro, a five-step guide, and a Skip button.
- **Sign-in** (`/login`): Google or a 6-digit email code sent with Resend.
- **Live demo** (`/app`):
  - a **sample CRM with 1,024 contacts** that the agent tours with an on-screen cursor;
  - a **live view of the EspoCRM browser**;
  - the voice orb, suggestion buttons, a 6-minute timer, and the task flow.
- **How it's built** (`/build`): architecture and decisions, with a slot for a walkthrough video.

![live demo](docs/ui.png)

## Architecture

```text
 Microphone ─► LiveKit room ─► Silero VAD + OpenAI STT ─► LLM (OpenAI or Anthropic)
                    ▲                                         │ decides WHAT (tool calls)
                    │                                         ▼
  Web UI ◄── data channel ◄── workflow events ◄── CRMToolkit (typed, business-level tools)
 (orb + task flow)                                    │  owns ContactWorkflow state machine
                    ▲                                 │  decides IF an action is allowed
  Speaker ◄── TTS ◄─┘                                 ▼
                                       create_contact()  (deterministic Playwright)
                                                      │  decides HOW: navigate, fill,
                                                      │  pre-save check, Save
                                                      ▼
                                                  EspoCRM demo
                                                      │
                                       verify_contact_exists()
                                       record page + REST read-back + search
                                                      │
                                                      ▼
                                     ContactResult (success derived from verification)
                                     ─► code-written sentence ─► LLM ─► TTS
```

| Layer | File | Responsibility |
|---|---|---|
| Voice | [app/agent/voice_agent.py](app/agent/voice_agent.py) | LiveKit session (STT, LLM, TTS, VAD, interruptions); `CRMAgent` exposes the tools |
| Prompt | [app/agent/prompts.py](app/agent/prompts.py) | Short, rule-based system prompt |
| State | [app/agent/state.py](app/agent/state.py) | `ContactWorkflow` state machine, validation, corrections, cancel, save lock |
| Models | [app/agent/models.py](app/agent/models.py) | Pydantic `ContactDraft`, `WorkflowStatus`, `ContactResult`, `ContactVerificationResult` |
| Tools | [app/tools/crm_tools.py](app/tools/crm_tools.py) | The only surface the LLM can act through; runs the commit as a background task |
| Browser | [app/browser/contacts.py](app/browser/contacts.py) | Page object and `create_contact()`: navigate, fill, check, save, duplicates |
| Verification | [app/browser/verification.py](app/browser/verification.py) | Independent proof the record exists and matches |
| Selectors | [app/browser/selectors.py](app/browser/selectors.py) | Every EspoCRM selector, in one place |
| Session | [app/browser/session.py](app/browser/session.py) | Long-lived Chromium, login, crash recovery |
| Text mode | [app/text_mode.py](app/text_mode.py) | The same `CRMAgent` in a LiveKit session with no audio |
| Web UI | [app/web/](app/web/) | Token endpoint + one static page (orb + task flow) |

The full design, the decisions behind it, and the bugs found while building it are in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Why this architecture

- **The LLM handles language and intent only.** It turns speech into tool calls such as
  `set_contact_details(last_name="Smyth")`. It never sees a DOM element and cannot click.
- **Deterministic code handles the browser.** `create_contact()` is plain Playwright with
  centralized selectors, timeouts and typed errors. It behaves the same every time.
- **State lives outside the LLM.** `ContactWorkflow` holds the draft, its status and a
  correction history. The model can forget or misremember; the app can't. Whether the draft
  is complete is decided by `missing_required_fields()`, not by the model.
- **Success is proven, not assumed.** `ContactResult.success` is a derived property. It is true
  only when verification found the record and the name and email match. Clicking Save proves
  nothing.
- **The model doesn't word the claim.** Tool results carry a `say` sentence written by code
  from verified facts ("Done. I verified that John Smyth was saved with john@example.com.").
  The prompt tells the model to convey it without changing facts.

## Supported workflow: Create Contact

Required fields: first name, last name, email. Values are validated before they enter state:
emails with `email-validator`, names limited to letters, digits, spaces and `. ' - _`, at most
100 characters (EspoCRM's limit). The agent never invents values; a missing field is asked
for.

Lifecycle (the status shown in the UI's task flow):

```text
COLLECTING ─► READY ─► EXECUTING ─► SAVING ─► VERIFYING ─► COMPLETED
   ▲  │          │  ▲      │  (form open,     (Save clicked:
   └──┘          │  │      │   corrections     point of no return)
 corrections     │  └ duplicate found (nothing saved, ask the user)
                 └──────────┴──► CANCELLED (any time before SAVING)
                     any error ─► FAILED ─► fix details / retry
```

## The web app

| Feature | How it works | Main files |
|---|---|---|
| Guided CRM tour | Tour tools (`show_screen`, `point_at`, `search_contacts`, `open_record`, `suggest_next`) send UI commands over the data channel; the page navigates, moves the agent cursor and highlights elements. Facts come from the seeded dataset, so the agent never invents numbers. | `app/demo/`, `static/js/crm.js` |
| Live EspoCRM view | Deployed, the browser runs headless, so while a contact is being created a JPEG frame is captured about every 0.7 s and the page shows it live. | `app/browser/frames.py` |
| 6-minute sessions and idle end | `SessionPolicy`: warns 30 s before the cap and ends at 6 min. When the user goes quiet, the agent asks **one** question with suggestion buttons; after 20 s more of silence it says goodbye and closes the room. Never fires while the browser is busy. | `app/agent/session_policy.py` |
| Fallback voice | If LiveKit isn't configured or can't connect, the page switches to the browser's speech recognition and speech synthesis. Text goes over HTTP to the **same** `CRMAgent` and tools, running in a room-less session, and events come back over Server-Sent Events. | `app/web/fallback.py`, `static/js/voice.js` |
| Sign-in and protection | Google OAuth (PKCE) or Resend email codes; signed HttpOnly cookies; same-origin checks on POSTs; CSP; rate limits; per-user daily cap; global concurrency cap. Keys never reach the browser. | `app/web/auth.py`, `app/web/server.py`, `app/runtime.py` |

### Accounts, history, import, email and the browser shortcut

| Feature | How it works | Main files |
|---|---|---|
| **Free minutes** | Each account gets `FREE_MINUTES` (default 10) across voice, browser voice and the shortcut. Sessions are capped at whatever is left. When none is left, an Upgrade screen offers an email to you, and you add time with `python run.py --grant user@x.com 30`. `python run.py --usage` lists everyone's usage. A heartbeat every 10 s keeps billed time right even after a crash. | `app/storage.py`, `app/agent/recorder.py` |
| **History and memory** | Every message is saved per account, along with a factual summary of verified outcomes. The agent gets a short recap of the user's last sessions, labelled as background, not instructions. Users see their history in the History tab and can delete it. | `app/storage.py`, `app/agent/crm_agent.py` |
| **Import contacts** | CSV upload: headers are auto-mapped (e.g. "Work Email" → email), with a live preview sorted by last name, duplicates (in the file and against existing contacts) and invalid rows counted, and a mapping you can change. The server re-validates every row and saves them to the account, and the agent's counts include them. | `static/js/crm.js`, `app/demo/contacts_import.py` |
| **Settings** | Team, Pipeline (stage win probabilities), Email (Connect Gmail), Integrations, Billing (minutes left, Upgrade). | `static/js/crm.js` |
| **Gmail** | Connect via Google OAuth (gmail.readonly + gmail.send, with PKCE). Tokens are stored AES-GCM encrypted. Read your inbox, open messages (shown as plain text, never HTML), reply and compose: **from the Inbox screen only**. Capped at 20 sends a day. The voice agent has no email tools. | `app/web/mail.py` |
| **Browser shortcut** | A bookmarklet and a downloadable Chrome extension open a walkthrough panel on **any website**. It sends a text outline of the visible page (labels only, never field values) and the agent highlights and scrolls to elements to guide you, but **never clicks, types or submits**. Page text is treated as untrusted. Auth is a personal, revocable token. | `app/web/shortcut.py`, `app/agent/page_guide.py`, `static/widget/widget.js` |

## Interruption handling

| Scenario | What happens |
|---|---|
| **A. Correction before execution** ("actually it's Smyth") | `set_contact_details` overwrites the field, bumps the draft version and records `Smith → Smyth`. Only the current draft is ever sent to the browser. |
| **B. Correction while the form is being filled** | The commit runs as a background task. Just before Save, the browser code calls `workflow.lock_for_save(filled)`. If the draft changed since the form was filled, it gets the new draft back, re-fills only the changed fields, re-checks the DOM values and checks again. The check and the switch to `SAVING` happen in one synchronous call, so nothing can slip in between the check and the click. A short review pause (`SAVE_REVIEW_SECONDS`, default 1.5 s) gives a spoken correction time to land. |
| **C. Cancel** ("don't create it") | Before commit: status `CANCELLED`, the browser is never touched. During fill: the browser task's next checkpoint raises `WorkflowCancelled` and the form is discarded with EspoCRM's own Cancel button, so Save is never clicked. After Save: cancel is refused honestly ("too late, I'm verifying it"). |
| **D. User talks over the agent** | LiveKit interruption is enabled (`min_duration` 0.4 s): TTS stops as soon as the user speaks. If a voice turn is cut off while a browser action runs, the action isn't killed half-way: LiveKit 1.9 lets the interrupted tool keep running and delivers its result later, and the commit is also wrapped in `asyncio.shield` with a fallback that announces an unclaimed result. |
| **Follow-up questions mid-workflow** | The commit tool calls `context.update(...)` right away, which hands the turn back to the LLM. The agent says "Creating it now" and keeps listening; `get_contact_workflow_state` answers "what are you doing?" from real state. |

Concurrency: one `asyncio.Lock` around all browser mutations, a single commit task (a second
commit call joins the running one instead of starting another), and synchronous state
transitions on the single event loop.

## Verification

After Save, `verify_contact_exists()` checks three independent sources:

1. **Record page**: the browser is on `#Contact/view/<id>` and the rendered name and email
   cells match.
2. **REST read-back**: `GET api/v1/Contact/<id>` through the browser context's authenticated
   cookie. This is a fresh server read that doesn't depend on the DOM.
3. **Search**: `GET api/v1/Contact?where[emailAddress]=...` must return that same id.

The agent may say "Done" only if `exists and name_matches and email_matches`. Any mismatch is
reported as `verification_failed` with the reason ("stored name is 'John Smith'"), and the
agent says it couldn't confirm the record.

**Duplicates.** EspoCRM shows "The record you are creating might already exist" when the name
or email is already in use, which is likely on a shared demo where many people try "John
Smith". The agent never silently creates a duplicate: it reports `duplicate_found` (nothing
saved), asks, and only on a yes calls `commit_contact_creation(allow_duplicate=true)`, which
clicks **Create** in that dialog.

## Running locally

Prerequisites: Python 3.12+, and for voice mode a LiveKit Cloud project (the free tier is
enough) and an OpenAI API key.

```bash
python -m venv .venv
source .venv/bin/activate            # Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
playwright install chromium

cp .env.example .env                 # Windows: copy .env.example .env   then fill in the keys

python run.py                        # demo mode: visible browser + voice agent + web UI
```

> **Windows + Git Bash + Anaconda:** if your prompt shows `(base)`, Anaconda's `cygpath` can break
> `source .venv/Scripts/activate`, and `python` stays Anaconda's. Skip activation and run
> `.venv/Scripts/python.exe run.py` (PowerShell: `.\.venv\Scripts\python.exe run.py`).

`python run.py` starts the token/UI server on http://127.0.0.1:8080, opens it, and starts the
LiveKit agent worker. Press **Start talking**. When the session starts, a Chromium window
opens, logs in to the demo and waits. You can also type into the box under the orb; typed
messages go to the same agent.

| Command | What it does | Needs |
|---|---|---|
| `python run.py` / `--demo` | Visible browser + voice + web app (opens a tab). Without LiveKit keys it still serves the app in browser-voice fallback mode | LiveKit + OpenAI keys (fallback: LLM key) |
| `python run.py --voice` | Same, without opening a tab (what the Docker image runs) | same |
| `python run.py --text` | Type in the terminal. Same `CRMAgent`, tools and state machine | LLM key only |
| `python run.py --console` | Talk through the terminal's mic/speaker (LiveKit console) | LiveKit + OpenAI keys |
| `python run.py --web-only` | Serve only the web app; `http://127.0.0.1:8080/app?preview` replays a sample tour | nothing |
| add `--headless` | Hide the automated browser | |
| `python scripts/inspect_espocrm.py --headed` | Re-check every selector against the live demo (never saves) | nothing |

Locally, with no `PUBLIC_BASE_URL` and no sign-in configured, sign-in is skipped automatically
("Local dev"). Once deployed, sign-in is always required. Deployment: [docs/DEPLOY.md](docs/DEPLOY.md).

## Environment variables

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `LIVEKIT_URL` | voice | none | e.g. `wss://your-project.livekit.cloud` |
| `LIVEKIT_API_KEY` | voice | none | LiveKit project key (used server-side only) |
| `LIVEKIT_API_SECRET` | voice | none | LiveKit project secret (never sent to the browser) |
| `OPENAI_API_KEY` | voice; text if `LLM_PROVIDER=openai` | none | STT, TTS and the default LLM |
| `LLM_PROVIDER` | no | `openai` | `openai` or `anthropic` |
| `LLM_MODEL` | no | `gpt-4.1-mini` / `claude-opus-5-5` | Model override |
| `ANTHROPIC_API_KEY` | if `LLM_PROVIDER=anthropic` | none | Claude as the reasoning model |
| `STT_MODEL` / `TTS_MODEL` / `TTS_VOICE` | no | `gpt-transcribe` / `gpt-4o-mini-tts` / `alloy` | Voice models |
| `STT_LANGUAGES` | no | `en,de` | Languages the user may speak; keeps accented English from being written in another script |
| `ESPOCRM_URL` | no | `https://demo.us.espocrm.com/` | Target instance |
| `ESPOCRM_USERNAME` / `ESPOCRM_PASSWORD` | private instance only | none | The public demo pre-fills `admin` |
| `HEADLESS` | no | `false` | Show or hide the automated browser |
| `BROWSER_SLOW_MO_MS` | no | `120` | Slows headed actions so people can follow along |
| `BROWSER_TIMEOUT_MS` | no | `15000` | Per-action timeout |
| `SAVE_REVIEW_SECONDS` | no | `1.5` | Pause between "form filled" and Save in which corrections still land |
| `WEB_HOST` / `WEB_PORT` | no | `127.0.0.1` / `8080` | UI server (`PORT` is honoured too, for PaaS hosts) |
| `LOG_LEVEL` | no | `INFO` | Logging level |
| `PUBLIC_BASE_URL` | when deployed | none | `https://…`; turns on Secure cookies and enforces sign-in |
| `SESSION_SECRET` | when deployed | random per start | Signs session cookies |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | for Google sign-in | none | Redirect URI `<PUBLIC_BASE_URL>/auth/google/callback` |
| `RESEND_API_KEY` / `RESEND_FROM` | for email codes | none | `RESEND_FROM` must use a domain verified in Resend |
| `ALLOWED_EMAILS` | no | anyone | Comma-separated emails and/or `@domains` |
| `CONTACT_EMAIL` | no | hidden | The "Email me" link |
| `BUILD_VIDEO_URL` | no | placeholder | YouTube/Loom/Vimeo/Drive link or `.mp4`; or put `app/web/static/media/build.mp4` |
| `MAX_SESSION_SECONDS` | no | `360` | Hard cap per conversation |
| `IDLE_NUDGE_SECONDS` / `IDLE_END_SECONDS` | no | `40` / `20` | Quiet time before the single check-in (once per session), then before ending |
| `MAX_CONCURRENT_SESSIONS` | no | `3` | Server-wide cap (each session runs a Chromium) |
| `SESSIONS_PER_USER_PER_DAY` | no | `10` | Per-user daily cap |
| `FREE_MINUTES` | no | `10` | Free talk time per account |
| `ADMIN_EMAILS` | no | none | Accounts with unlimited minutes |
| `DATA_DIR` | no | `data` | SQLite location (accounts, history, imports, mail tokens). Persistent disk when deployed |
| `AUTH_DEV_BYPASS` | no | `auto` | `false` makes sign-in required locally too |

## Tests

```bash
pytest                          # everything (74 tests, about 70 s; needs network)
pytest -m "not integration"     # unit + agent-loop tests only, offline, ~2 s
pytest -m integration           # real Chromium against the live EspoCRM demo
```

- **State and validation**: create, update each field, a correction overwrites and is
  recorded, cancel, the lock after Save, missing or invalid email, complete draft.
- **Interruption**: John Smith → Smyth before commit and *while the form is open*; cancel
  before commit never reaches the browser; cancel while the form is open never clicks Save; an
  interrupted voice turn doesn't abort the browser task; a double commit joins the running one.
- **Verification**: no verification means no success; any failed check means not verified;
  name mismatch and missing record are detected; duplicates need explicit confirmation.
- **Sample CRM and session policy**: 1,024 unique, reproducible contacts; tour tools refuse unknown
  screens and targets; nudge once, then end after silence; never end while the browser is busy; the 6-minute cap.
- **Web**: signed cookies resist tampering, the email-code flow, CSRF blocking, sign-in required when
  deployed, concurrency and daily limits, no secrets in `/api/config`, and a full fallback conversation
  over HTTP + SSE.
- **Agent loop**: the real LiveKit `AgentSession` + `CRMAgent` driven by a scripted test LLM
  (a test double, [tests/scripted_llm.py](tests/scripted_llm.py)) runs the assignment's exact
  conversation and checks that no message claims success before the verified result.
- **Browser integration** (live demo, `CedricDemo_<timestamp>` names, cleaned up afterwards):
  end-to-end create + re-verify, a correction landing during the review window, a cancel
  during fill that leaves no record, duplicate dialog → confirm → second record, an
  unreachable CRM failing cleanly, and the full spec conversation through the agent loop
  against the real demo.

## Manual demo script

| # | You say | Expected |
|---|---|---|
| 1 | "Create a contact for John Smith." | "Sure, what's John's email?" Task flow: *Collect details* waiting for email. |
| 2 | "john@example.com" | Reads it back and asks to confirm. Draft shows all three fields. |
| 3 | "Actually, change Smith to Smyth." | Draft shows ~~Smith~~ Smyth; it reads back the corrected details. |
| 4 | "Yes, go ahead." | "Creating it now." The browser opens Contacts, fills the form, pauses briefly, saves. |
| 4b | *(optional, during the pause)* "Wait, the first name is Jon." | *Final check before Save* shows "Applying your correction"; the form is re-filled before Save. |
| 5 | | "Done. I verified that John Smyth was saved with john@example.com." The result card links to the record. |
| 6 | "Create Alice Jones with alice@example.com." → "Actually, cancel that." | "Cancelled, nothing was saved." No record exists. |
| 7 | "Move the Acme deal to closed won." | "This prototype can only create contacts for now." |
| 8 | "Create Bob Lee, email bob at nowhere." | Asks for a valid email; nothing is sent to the browser. |
| 9 | Speak while the agent is talking | It stops speaking and listens. |
| 10 | "John Smyth, john@example.com" again | EspoCRM flags a duplicate; the agent asks before creating a second one. |

## Logging and timing

Structured `key=value` logs with secret redaction; emails are masked (`j***@example.com`).

```text
10:41:02 INFO  crm.workflow workflow=3f9c2a1b field=last_name old=Smith new=Smyth status=ready
10:41:05 INFO  crm.browser action=fill_form status=completed duration_ms=1102
10:41:06 INFO  crm.browser action=resync_form fields=first_name
10:41:07 INFO  crm.browser action=save status=completed duration_ms=895
10:41:08 INFO  crm.browser action=verification result=success record_id=692c... mismatches=none
10:41:08 INFO  crm.tools workflow=3f9c2a1b action=workflow outcome=created_and_verified total_ms=7410
10:41:08 INFO  crm.agent metric=end_of_utterance ms=412
```

Measured: every browser step, verification, tool duration, total workflow time, and from
LiveKit metrics end-of-utterance delay, transcription delay, LLM time-to-first-token and TTS
time-to-first-audio. The latency numbers also appear in the UI.

## Limitations

- Only contact creation (first name, last name, email). No editing, deleting or other entities.
- Selectors target the current EspoCRM UI. They use EspoCRM's metadata `data-name`
  attributes, which are fairly stable, but a major UI change would need
  `scripts/inspect_espocrm.py` and an update to `selectors.py`.
- The public demo is shared: anyone can create or delete records, so duplicates are common.
  The demo may be reset periodically.
- One browser per conversation, in-memory state: no persistence, no horizontal scaling, no
  resuming after a restart.
- Accounts, minutes, history and imports are in SQLite (one instance; mount a disk when
  deployed). Live-session limits and email codes are in memory, so a restart resets them.
- Gmail's read scope is "restricted": until Google verifies the app, only test users added
  in the Google Cloud console can connect Gmail.
- The shortcut's bookmarklet is blocked by sites with strict Content-Security-Policy (the
  extension works there). Voice in the shortcut needs Chrome or Edge.
- The sample CRM is read-only demo data; only EspoCRM gets real writes.
- Fallback voice needs Chrome or Edge for speech recognition (others can type). It doesn't
  listen while it's speaking, so tap the orb to interrupt it.
- STT can mishear unusual names or emails. The agent reads details back before saving, and the
  user can spell them, but there's no phonetic confirmation step.
- Voice and the LiveKit path were built against livekit-agents 1.9 and verified offline (real
  `AgentSession`, scripted LLM). The live audio path needs real keys to run.

## What I'd build next

1. Opportunity stage updates as a second workflow, which would force the generic part out of
   the contact-specific code: workflow definitions (fields, validation, page object, verifier)
   as data.
2. A planner that maps intents to known workflows, while the deterministic executor stays.
3. Accessibility-tree observation as a fallback when a selector fails, used to suggest a
   repair rather than to click freely.
4. Tracing (OpenTelemetry spans per turn, tool and browser step) and a latency dashboard.
5. Multi-tenant sessions: browser pool, per-user CRM credentials, persisted workflow state so
   a dropped call can resume.
6. Stronger recovery: retry from the last safe step after a page crash, and detect a session
   expiry mid-fill.
7. Spelling mode for names and emails ("S-M-Y-T-H"), and phonetic read-back.
