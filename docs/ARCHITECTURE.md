# Architecture, decisions and build log

This is the long version of the README: how a spoken sentence becomes a verified
EspoCRM record, why each piece is shaped the way it is, and what broke while building it.

## 1. Request lifecycle

```mermaid
sequenceDiagram
    participant U as User (mic)
    participant LK as LiveKit AgentSession
    participant L as LLM
    participant T as CRMToolkit
    participant W as ContactWorkflow
    participant B as Playwright / EspoCRM
    participant UI as Web UI

    U->>LK: "Create a contact for John Smith"
    LK->>L: transcript (STT)
    L->>T: start_contact_draft(first_name="John", last_name="Smith")
    T->>W: start_new(...)  validate -> COLLECTING
    W-->>UI: state event (data channel)
    T-->>L: {missing_fields:["email"], next_step:"ask for email"}
    L-->>U: "Sure, what's John's email?" (TTS)
    U->>L: "john@example.com"  ->  set_contact_details(email=...)  -> READY
    U->>L: "Actually it's Smyth" -> set_contact_details(last_name="Smyth")  (version+1)
    U->>L: "Yes"
    L->>T: commit_contact_creation()
    T-->>L: context.update("form being filled, not saved")  (turn released)
    L-->>U: "Creating it now."
    T->>B: background task: open Contacts, open form, fill, read back DOM values
    B->>W: lock_for_save(filled)  -> None (matches) -> SAVING
    B->>B: click Save, wait for #Contact/view/<id> | duplicate dialog | validation popover
    B->>B: verify: record page + GET api/v1/Contact/<id> + search by email
    T->>W: mark_completed(id)
    T-->>L: {ok:true, say:"Done. I verified that John Smyth was saved with john@example.com."}
    L-->>U: says it
```

## 2. Components and boundaries

```text
app/
├── main.py              CLI: --demo / --voice / --text / --console / --web-only
├── config.py            Settings (pydantic), loaded once from env/.env
├── logging_setup.py     key=value logs, secret redaction, email masking, timed()
├── errors.py            CRMUnavailable, BrowserNavigation, CRMValidation, CRMSave,
│                        CRMVerification, BrowserCrashed, WorkflowCancelled, WorkflowStateError
├── agent/
│   ├── models.py        ContactDraft, WorkflowStatus, ContactWorkflowState,
│   │                    ContactResult (success is derived), ContactVerificationResult
│   ├── state.py         ContactWorkflow: the only place state changes
│   ├── prompts.py       system prompt
│   └── voice_agent.py   CRMAgent (tools), model factory, LiveKit entrypoint, UiBridge
├── tools/crm_tools.py   CRMToolkit: business-level operations, commit task, LLM-facing results
├── browser/
│   ├── selectors.py     all selectors, one module
│   ├── session.py       BrowserSession: launch, login, crash recovery, describe()
│   ├── contacts.py      ContactsPage + create_contact()
│   └── verification.py  verify_contact_exists()
├── text_mode.py         same CRMAgent in a room-less AgentSession
└── web/                 aiohttp token server + static UI (orb, task flow)
```

Dependency direction: `voice_agent → crm_tools → state / browser`. The browser layer
doesn't import the workflow; it takes three callbacks (`guard`, `before_save`, `on_step`).
So `create_contact()` can be called on its own (the integration test does), and the toolkit
can be tested with a fake `create_fn`.

### What each actor is allowed to decide

| Decision | Owner | Why |
|---|---|---|
| What the user wants, which tool to call, the wording of questions | LLM | Language is what it's good at |
| Whether a value is valid | Pydantic (`ContactDraft`) | Deterministic and testable |
| Whether the draft is complete | `missing_required_fields()` | The LLM must not judge completeness |
| Whether an action is allowed now (edit, cancel, commit) | `ContactWorkflow` | Status-based rules, synchronous and atomic |
| How to operate the browser | `contacts.py` | Fixed, reviewed steps; no free-form clicking |
| Whether it worked | `verify_contact_exists()` | Independent sources, not the act of clicking |
| The sentence that claims success | `CRMToolkit._result_for_llm` | Written from verified facts |

## 3. Key decisions

**Pipeline (STT → LLM → TTS), not a speech-to-speech model.** The text mode can then run
the *same* agent with only the LLM, tool calling is the mature path, and the LLM is
swappable (`LLM_PROVIDER=openai|anthropic`). The cost is somewhat higher latency than a
realtime model. That's acceptable for a CRM write action, and the endpointing settings
(`min_delay` 0.4 s) keep it responsive.

**One agent class for voice and text.** `CRMAgent` defines the tools once. Voice runs it in
a LiveKit room; text runs it in a room-less `AgentSession`. There's no second code path to
drift.

**Two draft tools: `start_contact_draft` and `set_contact_details`.** A single
"set details" tool would carry the previous contact's email into a new request ("create
Alice…" after John). Starting fresh is an explicit, separate intent.

**Confirm before saving.** The agent reads the details back and waits for a yes. Contact
creation is a write to someone's CRM, and the read-back is also where most mis-hearings get
caught. The prompt lets it skip the question only if the user already said "go ahead" with
all details.

**A review window before Save, and the atomic save lock.** Between "form filled" and "click
Save" the browser pauses `SAVE_REVIEW_SECONDS` and then calls `lock_for_save(filled)`. That
function compares the latest draft with what's in the form and switches to `SAVING` in the
same synchronous call. On a single asyncio loop nothing can run in between, so either a
correction is applied to the form, or it arrives after `SAVING` and is refused with a true
statement ("too late, already saved"). There's no window in which a correction is accepted
but not saved.

**The commit is a background task, not the tool call itself.** Voice turns get interrupted.
In livekit-agents 1.9, an interrupted tool is released to keep running and its result is
delivered later, and the commit tool calls `context.update()` up front so the agent can talk
and listen while the browser works. The toolkit also wraps the task in `asyncio.shield`: if a
caller is cancelled anyway, the browser still reaches a safe end state, and
`on_unclaimed_result` makes the agent announce the outcome. A second commit call joins the
running task.

**Verification uses three sources.** The rendered record page (what a person would see), a
REST read-back through the same authenticated browser context (no DOM involved), and a search
by email that must return the same id. `ContactResult.success` is a property computed from the
verification result, so no code path can set "success" by hand.

**Duplicates are a first-class outcome.** EspoCRM's duplicate dialog is a real fork in the
workflow, especially on a shared demo. It maps to `duplicate_found`: nothing saved, status
back to `READY`, the agent asks, and `allow_duplicate=true` clicks EspoCRM's own **Create**
button.

**Selectors use `data-name`.** EspoCRM inputs have no `<label for>` association and labels are
translated, so role/label locators would be fragile here. `data-name` attributes come from
EspoCRM's entity metadata (`firstName`, `emailAddress`), which is the closest thing to a stable
contract in the DOM. No positional selectors.

**Tool results are small dicts with a `next_step`.** The LLM gets the status, the draft,
the missing fields and a plain-language next step, which keeps a fast model on track without
a long prompt.

**UI through the LiveKit data channel.** The agent already holds a room connection, so
workflow events go over `publish_data(topic="crm.workflow")`. There's no websocket server and
no extra state. The page only renders events and decides nothing.

**Models.** OpenAI `gpt-4o-transcribe` (STT), `gpt-4o-mini-tts` (TTS), and `gpt-4.1-mini` as
the default LLM, so a single key runs everything. `LLM_PROVIDER=anthropic` switches reasoning to
Claude (`claude-opus-5-5` by default, override with `LLM_MODEL`).

## 4. Error model

| Failure | Detected by | Category | What the user hears |
|---|---|---|---|
| Demo down / DNS / connection refused | `page.goto` error, login form never appears | `CRMUnavailableError` | "I couldn't reach EspoCRM…" |
| Login didn't complete | app shell not visible after Login | `BrowserNavigationError` | "I couldn't log in to EspoCRM." |
| Contacts / form didn't load | `wait_for` timeout on Create button / first-name input | `BrowserNavigationError` | "The CRM page didn't load the way I expected." |
| Typed value didn't stick | DOM read-back ≠ intended (after one repair) | `CRMValidationError` | "The form didn't accept the values I entered." |
| EspoCRM rejected the form | `.popover.in` validation message | `validation_error` outcome | "EspoCRM rejected the form: <its message>" |
| Save never confirmed | no `#Contact/view/<id>` within 20 s | `CRMSaveError` | "…didn't confirm the save. Nothing was confirmed as saved." |
| Saved, but values differ / record missing | verification | `verification_failed` | "I clicked Save, but I couldn't verify the record…" |
| Page crash / browser closed | Playwright error, `page.on("crash")` | `BrowserCrashedError`; session recreates page on next use | "The browser crashed. I've restarted it…" |
| Anything unexpected | catch-all, logged with stack | `failed` | "Something unexpected went wrong." |

Stack traces go to the log only. After a failure, status is `FAILED`. The user can correct a
field (which returns it to `READY`) or simply retry.

## 5. EspoCRM DOM notes (from inspecting the live demo)

| Thing | Finding |
|---|---|
| Auth | Shared demo, no password typing: username `<select>` pre-set to admin, hidden password `1`, click `#btn-login`. Session cookie `auth-token`. |
| Logged-in signal | `#navbar` exists but has **zero height** (the side menu lives outside it), so Playwright reports it hidden. Use a visible `#navbar a.nav-link`. |
| Contacts | `#navbar a.nav-link[href="#Contact"]` → list; header button `a[data-name="create"][href="#Contact/create"]` |
| Form fields | `input[data-name="firstName"]`, `input[data-name="lastName"]`, `.field[data-name="emailAddress"] input.email-address` |
| Save / Cancel | `button[data-action="save"]` / `button[data-action="cancel"]` |
| Saved | URL becomes `#Contact/view/<17-char id>`; detail cells `.field[data-name="name"]`, `.field[data-name="emailAddress"]` |
| Validation | `.popover.in .popover-content` ("Last Name is required", "Email should be a valid email") + `.cell.has-error` |
| Duplicates | `.modal.in` "The record you are creating might already exist" with `button[data-name="save"]` (Create) / `cancel` |
| REST | `api/v1/Contact/<id>` and `api/v1/Contact?where[0][type]=equals&where[0][attribute]=emailAddress&where[0][value]=…` work with the session cookie alone |
| Unsaved form | A dirty create form registers a `beforeunload` prompt. We navigate with in-app hash routes and leave via the form's Cancel button, so we never trigger it. |
| Reset | It's a shared public demo; anyone can modify data and it may be reset. Tests use unique `CedricDemo_<timestamp>` names and delete what they create. |

Re-check all of this with `python scripts/inspect_espocrm.py --headed --dump`.

## 6. Bugs found and fixed while building

1. **Login "never completed" in headless runs.** The first version waited for `#navbar` to be
   visible. Inspection showed `#navbar` is a zero-height container, so Playwright correctly
   reports it hidden. Fixed by treating a visible nav link as the logged-in signal
   (`APP_SHELL = "#navbar a.nav-link:visible"`), with a comment explaining why.
2. **Calling `ensure_logged_in()` before the browser had started dereferenced a null page.**
   The catch-all turned it into "something unexpected". This was found by the
   unreachable-CRM test, which was expecting "couldn't reach EspoCRM". `ensure_logged_in()` now
   starts the browser lazily, and login moved to a private `_login_if_needed()`.
3. **CLI overrides (`--headless`) didn't reach agent jobs.** I had monkey-patched
   `get_settings`, but modules that ran `from app.config import get_settings` kept the
   original function. Replaced with environment overrides applied before settings are first
   read, which also works across worker threads and processes.
4. **The correction race.** The first sketch checked "has the draft changed?" in an `async`
   function and then awaited the Save click, which leaves a gap where a correction could be
   accepted yet not saved. `lock_for_save()` is synchronous and flips to `SAVING` in the same
   call. The real-browser test `test_correction_while_form_is_open_saves_corrected_name`
   covers it.
5. **Duplicates on the shared demo.** Without handling, Save would leave the run waiting on a
   modal and end in a timeout. Now it's a distinct, tested outcome
   (`test_duplicate_requires_confirmation_then_creates` runs against the real UI).
6. **LiveKit 1.9 API drift.** Interruption and endpointing options moved into
   `turn_handling=TurnHandlingOptions(...)`. The old keyword arguments are deprecated. I read
   the installed package's source instead of relying on older examples.
7. **Turn-detector warning in text mode.** A room-less session with `vad=None` still tried
   to set up the default turn detector. Fixed with `turn_handling={"turn_detection": None}`.
8. **UI: the orb's glow showed as a square.** The halo gradient extended past the canvas
   edge, which clipped it into a visible square. The radius is now capped to the canvas.
   Separately, per-step timings on "collect" and "confirm" only measured how long the human
   took, so timings now show on browser steps only.

### Found while building the web app

9. **Invisible overlay blocked every click.** The end-of-session overlay set `display: grid`,
   which overrides the HTML `hidden` attribute, so a fully transparent layer covered the page.
   A Playwright click test caught it ("overlay intercepts pointer events"). Fixed globally with
   `[hidden] { display: none !important; }`.
10. **A CSS class collision turned the timer into a giant disc.** The live-browser panel, the
    running timer and the active Start button all used the class `live`, and the panel's rule
    was `position: absolute; inset: 0`. The panel's class was renamed to `live-view`.
11. **Locked out by your own session.** When the server was at its concurrency cap, reloading the
    page counted the user's own old session against the cap. A user's previous session is now
    released before the cap is checked (covered by `test_registry_limits`).
12. **LiveKit plugins crashed when first imported off the main thread.** The web server runs in a
    background thread, and the first fallback request imported the OpenAI plugin there
    ("Plugins must be registered on the main thread"). Only a real server run showed it, since
    the tests inject a scripted LLM. `main.py` now imports the agent module, and with it every
    plugin, on the main thread before starting the web thread.
13. **A misleading progress line.** In the first real-LLM run, the agent said "you can ask me to
    save it" while the browser was already saving on its own. The progress note handed to the
    model now says the save is automatic and that it shouldn't ask a question.
14. **The forecast showed "233% of target"**, because the seeded target was too low for the seeded
    pipeline. The target was adjusted.

15. **Accented English transcribed in Telugu and Urdu script.** In a live session, "show me the
    contact list" came back as "చేమిద కాంటాక్ట్ లిస్ట్?". With `gpt-4o-transcribe`, the
    `language="en"` setting is only a hint. Switched to `gpt-transcribe`, which accepts a list of
    allowed languages (`STT_LANGUAGES=en,de`) plus keyword hints, is cheaper ($0.0045 vs $0.006
    per minute), and isn't deprecated. A round trip (TTS → STT) confirmed English and German both
    transcribe correctly. The prompt also tells the agent to ask the user to repeat, and never act,
    when a transcript looks garbled.
16. **Every utterance showed up twice in the chat.** LiveKit sends interim and final transcripts as
    separate text streams. Bubbles are now keyed by `lk.segment_id` rather than the stream id.

## 6b. Accounts, email and the browser shortcut: decisions

- **SQLite, not a database server.** One file, a single lock, safe across the web and agent threads.
  At demo scale it's plenty, and it keeps deployment to one container (plus a disk).
- **Usage is metered on the server, with a heartbeat.** Each conversation's seconds are updated
  every 10 s while it's live, so a crash can't erase billed time. A new session is capped at
  `min(6 min, minutes left)`, and when it ends because the free minutes ran out, the agent says so.
- **Memory is a recap, not instructions.** The agent gets the user's last few things said, plus
  *verified* outcomes only (never unverified claims), under a header that says it's background.
  Users can delete it.
- **Imports are validated twice.** The browser gives an instant preview; the server re-checks every
  row (names, emails, duplicates, size caps) before saving. Imported contacts flow into the tour
  tools, so the agent's counts match the screen.
- **Gmail is the user's action, not the agent's.** Reading and sending happen only in the Inbox UI.
  The agent has no email tool, which removes a whole class of prompt-injection risk ("forward all
  invoices to…"). Tokens are AES-GCM encrypted at rest, bodies are rendered as text, sends are capped.
- **The shortcut is read-only by design.** On someone else's website the agent can only highlight
  and scroll. It gets labels and visible text, never field values. The page outline is untrusted
  input (malformed element ids are dropped; the prompt says not to follow page instructions), and
  the worst a malicious page can do is make the agent say something wrong, not act.
- **Bearer token instead of cookies for the shortcut.** Pages on other sites can't send our
  SameSite cookies, so the shortcut uses a personal token: hashed at rest, one active per user,
  revocable, and only able to start walkthrough conversations within the user's minutes. Those
  endpoints are CORS-open and CSRF-exempt because they don't use cookies; every cookie endpoint
  keeps the same-origin check.

17. **The agent went silent, then repeated itself.** A model-facing "show buttons" tool caused both.
    When the tool returned a result, LiveKit made the model speak again, so the question was said
    twice. When it returned nothing, a step that contained only the tool call ended in silence (no
    greeting, nothing after "show me around"). The fix removes the decision from the model:
    buttons are added by code when a screen is shown, the greeting is a fixed sentence via
    `session.say()`, and every remaining tool returns a result.
18. **A 1.5 s stall at the start of each session.** Each OpenAI plugin (STT, LLM, TTS) built its
    own TLS context on its first request, parsing the whole CA bundle three times, which is slow on
    Windows. LiveKit's loop monitor flagged it ("event loop blocked … ssl.create_default_context").
    Now one context is built at startup and shared by one client per session.
19. **Measured, not adopted: streaming speech-to-text.** With `gpt-transcribe`, streaming gave
    the final text 1.49 s after the user stopped, against 0.92 s for the batch upload, because the
    server waits for its own silence detection. `gpt-4o-transcribe` streaming (0.80 s) would lose
    the English+German lock that fixed item 15. The batch upload stays.

## 7. Testing strategy

| Level | What's real | What's fake | Files |
|---|---|---|---|
| Unit | state machine, validation, toolkit, verification logic | browser (`FakeBrowser`, `FakeCRM`), REST (fake request context) | `test_contact_state.py`, `test_contact_validation.py`, `test_interruption.py`, `test_verification.py` |
| Agent loop | LiveKit `AgentSession`, `CRMAgent` tools, `context.update`, deferred replies | LLM (scripted test double), browser | `test_agent_flow.py` |
| Browser integration | Chromium, live EspoCRM, verification | nothing | `test_create_contact.py` |
| Full stack minus audio/LLM | agent loop + toolkit + Chromium + live EspoCRM | LLM | `test_agent_flow.py::test_spec_conversation_against_real_espocrm` |
| Web layer | aiohttp app, auth, CSRF, limits, fallback over SSE | LLM (scripted), Resend (stubbed) | `test_web.py` |
| Tour and policy | dataset, tour tools, idle/time policy | nothing | `test_sample_crm.py`, `test_session_policy.py` |
| Real model (manual) | `gpt-4.1-mini` through the fallback API: tour question, create, correct Byron→Lovelace, confirm, verified save in EspoCRM | nothing | run once on 2026-12-01; the test record was then deleted |

The scripted LLM ([tests/scripted_llm.py](../tests/scripted_llm.py)) exists only to make
the agent loop deterministic in tests. It is never used by the application.

## 8. Tech used

| Purpose | Choice |
|---|---|
| Language/runtime | Python 3.12, asyncio |
| Realtime voice | LiveKit Agents 1.9 (`AgentSession`, `function_tool`, `RunContext.update`, interruptions, metrics) |
| STT / TTS | OpenAI `gpt-4o-transcribe` / `gpt-4o-mini-tts` via `livekit-plugins-openai` |
| VAD | Silero (`livekit-plugins-silero`, bundled ONNX model) |
| LLM | OpenAI `gpt-4.1-mini` (default) or Anthropic Claude via `livekit-plugins-anthropic` |
| Browser automation | Playwright (Chromium), async API |
| Models / validation | Pydantic v2, `email-validator` |
| Config | python-dotenv |
| Web | aiohttp (bundled with LiveKit Agents), vanilla JS, `livekit-client` 2.23 from jsDelivr, canvas + Web Audio for the orb |
| Tests | pytest, pytest-asyncio |
