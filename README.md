# KognitPod backend

The server behind the KognitPod study pendant and its web/mobile app. It receives lecture audio and photos of the board or textbook, and turns them into notes, flashcards, reminders, revision guides and a shareable link for classmates.

```
pendant / phone / desktop ──audio + photos + button marks──▶  this server
                                                               │
                      speech-to-text ─┐                        │
                      photo reading ──┼─▶ AI ─▶ notes · concept blocks · flashcards · tasks · guide
                                      │
   app ◀── notes · cards · brief · digest · Q&A · calendar link · share link ◀─┘
```

---

## 1. Which zip do I use?

**Only `kognitpod-backend-v2.zip`.** It contains everything from the first zip plus all the new features. The first zip (`kognitpod-backend.zip`) is outdated: don't run it, you can keep it or delete it.

If you already ran the first version: **delete the `data` folder** inside the project folder before starting v2 (it only holds old test users). Keep your `.env` file and your `venv` folder.

---

## 2. Run it on Windows (PowerShell)

You need Python 3.11 or newer (`python --version` to check).

```powershell
# 1. go into the project folder (the one that contains the "app" folder)
cd C:\Users\Leharin\Downloads\kognitpod-backend\kognitpod-backend

# 2. make a virtual environment (first time only)
python -m venv venv

# 3. turn it on (do this every time you open a new terminal)
.\venv\Scripts\Activate.ps1
#    if PowerShell says "running scripts is disabled", run this once and try again:
#    Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass

# 4. install the packages (first time only)
pip install -r requirements.txt

# 5. make your settings file (first time only)
copy .env.example .env

# 6. start the server
uvicorn app.main:app --reload
```

Now open these in the browser:

| Address | What it is |
|---|---|
| http://localhost:8000/health | should show `{"status":"ok", ...}` |
| http://localhost:8000/docs | every endpoint, with a "Try it out" button. Give this link to whoever builds the app screens |

With the default settings the AI is a **mock** (simple rules, no keys needed), so the whole flow works but the notes are fake-ish. To see it work, open a second terminal (activate the venv there too) and run:

```powershell
python scripts/demo_pendant.py                      # acts like a pendant using a synthetic tone (the guard will say "no speech", that is correct)
python scripts/demo_pendant.py --wav Recording.wav  # uses your own recording
```

Mac / Linux: same steps, but `python3 -m venv venv`, `source venv/bin/activate` and `cp .env.example .env`.

### Make the AI real

Open `.env` in a text editor and fill it in. Cheapest setup (Groq for speech + Gemini for notes):

```
KP_ASR_PROVIDER=openai
KP_ASR_BASE_URL=https://api.groq.com/openai/v1
KP_ASR_API_KEY=your-groq-key
KP_ASR_MODEL=whisper-large-v3

KP_LLM_PROVIDER=openai
KP_LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai
KP_LLM_API_KEY=your-gemini-key
KP_LLM_MODEL=a-current-gemini-flash-model-name
```

Using Claude instead: `KP_LLM_PROVIDER=anthropic`, `KP_LLM_API_KEY=...`, `KP_LLM_MODEL=...`. Model names and free-tier limits change, so check each provider's page. Restart the server after editing `.env`. `http://localhost:8000/health` must then say `"asr":"openai"` and `"llm":"openai"` (or `anthropic`), not `mock`. Never put `.env` on GitHub (it is already in `.gitignore`).

All settings:

| Setting | Meaning | Default |
|---|---|---|
| `KP_ENV` | `dev` or `prod` (prod refuses to start with a weak secret) | dev |
| `KP_SECRET_KEY` | long random string for login tokens | dev value |
| `KP_DATABASE_URL` | database | `sqlite:///./data/kognitpod.db` |
| `KP_DATA_DIR` | where uploaded files live | `./data` |
| `KP_CORS_ORIGINS` | address(es) of your web app, or `*` while developing | `*` |
| `KP_DEFAULT_TIMEZONE` | for new users | Asia/Kolkata |
| `KP_ASR_*`, `KP_LLM_*` | speech and AI services (see above) | mock |
| `KP_STORAGE` | `local` (files on disk) or `db` (files inside the database; use on hosts without a disk) | local |
| `KP_DEFAULT_KEEP_AUDIO` | keep raw audio after transcription? | false (deleted) |

---

## 3. Check that everything works

**Automatic tests** (no internet, no keys; they use the mock AI):

```powershell
pytest
```
Expected: `61 passed`.

**Real check** with your real keys. This runs every feature once and prints PASS / WARN / FAIL for each step:

```powershell
python scripts/smoke_all.py --wav lecture.wav
# optional extras that switch on more steps:
python scripts/smoke_all.py --wav lecture.wav --whisper-wav murmur.wav --board whiteboard.jpg --textbook page.jpg --test-sheet mocktest.jpg
```
`lecture.wav` must be a 16-bit WAV. Send the output (or the FAIL/WARN lines) to whoever is tuning the AI prompts.

---

## 4. Status: what is done and what is not

### A. Done and proven with the real AI (you ran it)
- [x] Sign up, log in, pair a pendant (device token)
- [x] Upload audio in chunks, finish, wait for processing
- [x] Real speech-to-text and real notes (title, summary, key points)
- [x] Homework / deadline found in speech becomes a task with a date
- [x] Calendar link is generated
- [x] A silent or noise-only recording fails with "No speech detected" instead of inventing notes

### B. Built and tested, but only with the mock AI (real AI untested)
- [ ] Concept blocks (speech paired with board / textbook photo)
- [ ] Reading photos of the board / textbook pages
- [ ] Error-check flags
- [ ] Flashcards + spaced repetition reviews (the scheduling logic is tested; the card quality is not)
- [ ] Revision guide per subject
- [ ] Mock-test error fixes (photos or text)
- [ ] Pre-class brief, daily digest, search, ask-your-notes
- [ ] Button marks → "marked moments" and "doubts"; whisper mic → doubts
- [ ] Timetable import from a photo
- [ ] Notes in the student's chosen language
- [ ] 1-tap share link (the privacy rules are tested; it just needs a look in a phone browser)
- [ ] Subscribing to the calendar link in Google Calendar (the file is tested; no real calendar app has opened it yet)

These work in the plumbing; whether the AI's output is *good* on real classes is what `smoke_all.py` will show. Expect to tune the prompts in `app/providers/prompts.py`.

### C. Not built yet
- [ ] The app screens (web/mobile PWA). Right now there is only the API
- [ ] Pendant firmware (the contract is ready: `docs/FIRMWARE_API.md`)
- [ ] PCB design
- [ ] Google Calendar login (not needed: the subscribe link gives reminders)
- [ ] Reading college portals (no public APIs; import the timetable file/photo instead)
- [ ] Rate limiting, refresh tokens, push notifications, a job queue (jobs run inside the server and resume after a restart)

### D. Known limits
- Mock-test review: with no answer key and nothing marked on the sheet, the AI solves the questions itself and can be wrong. Those items are labelled `ai_solved` and their cards say "please verify". Pasting an answer key fixes it. PDFs are not accepted (export pages as photos).
- Whisper-mic separation only works if the firmware sends the second mic as `track=student`.
- Search is keyword based: fine for one student's notes.
- The calendar link uses UTC recurrence: correct for India (no daylight saving).

---

## 5. To-do list

### Before 19 Dec
1. [ ] Put real keys in `.env`, run `smoke_all.py` with a real class recording, a whiteboard photo, a textbook photo and a mock-test photo
2. [ ] Read the results, fix prompts in `app/providers/prompts.py` where notes/cards/test-review are weak, run again
3. [ ] Check "tomorrow evening" now gives an evening time on the task (the prompt was updated; verify)
4. [ ] Deploy to Render (section 8) so teammates have a shared URL; run `smoke_all.py --base-url https://your-app...` against it
5. [ ] Send the `/docs` link and `docs/FIRMWARE_API.md` to the app and firmware teammates
6. [ ] Subscribe the calendar link in Google Calendar on a phone and confirm the events show
7. [ ] Open a share link on a phone and check how it looks

### Buildathon (20–27 Dec)
8. [ ] Build the PWA (record, notes, cards, tests, share) against this API
9. [ ] Pendant firmware: Wi-Fi + `/device/hello`, record two mics, ADPCM encode (`firmware/adpcm_encoder.c`), upload, button marks, vibration + LED
10. [ ] SD-card offline mode and sync
11. [ ] PCB, then replace the wired build
12. [ ] Real classroom test with fan noise at 2–3 m: this decides the notes' quality

---

## 6. What it does: your goals → endpoints

**App & web outputs**

| Goal | How | Endpoints |
|---|---|---|
| Concept blocks | each concept pairs what was said with the board/textbook photo | `GET /sessions/{id}` → `note.concept_blocks` |
| Revision guide | merged per subject: outline, formulas, stressed points, your test mistakes, open doubts | `GET /subjects/{id}/guide` |
| Revision cards | made after the error check; spaced repetition | `GET /cards?due=true`, `POST /cards/{id}/review` (again/hard/good/easy) |
| Mock-test error fixes | photos/text → per-question breakdown, fixes, weak topics, cards | `POST /test-reviews`, `GET /test-reviews/{id}` |
| Daily digest | learned, due, tomorrow, cards due | `GET /digest` |
| Deadlines & reminders | spoken deadlines → tasks; calendar feed | `/tasks`, `GET /calendar/info` |
| 1-tap peer notes | read-only link, no account needed, revocable | `POST/DELETE /sessions/{id}/share`, `GET /shared/{token}/view` |
| Note-grounded Q&A | answers only from your notes | `POST /ask`, `GET /search` |
| Extras | pre-class brief, insights (weak topics, streak) | `/brief`, `/brief/next`, `/insights` |
| Own study schedule (not the college timetable) | each subject has a confidence (1-5) and optional exam date; with mock-test mistakes, forgotten/overdue cards and unanswered doubts these give a "need" score; the weekly study budget is shared out by need and placed in your free windows around your classes; re-plan any time, your own/moved/finished blocks are kept; blocks also appear in the calendar feed | `PATCH /subjects/{id}`, `GET/PUT /study-plan/settings`, `GET /study-plan/needs`, `GET /study-plan`, `POST /study-plan/generate`, `POST/PATCH/DELETE /study-plan/blocks` |
| Language | `PATCH /me {"output_language": "Tamil"}` sets the language for new notes, cards, guide, brief, digest and Ask. Old notes keep the language they were written in (`note.language`); the app's "Rewrite in my language" button calls `POST /sessions/{id}/reprocess`. The share page uses matching labels (English, Tamil, Hindi; others fall back to English) | `/me`, `/sessions/{id}/reprocess` |

**Pendant & desktop**

| Goal | How | Endpoints |
|---|---|---|
| Two microphones | teacher = `track=teacher`, whisper = `track=student` | `POST /sessions/{id}/chunks?track=` |
| Camera | photo with `kind=whiteboard/slide/textbook/notes` | `POST /sessions/{id}/snapshots?kind=` |
| Button marking | short press = important, long press = doubt | `POST /sessions/{id}/marks` |
| Clock, consent, battery | pendant syncs on every Wi-Fi connect | `GET /device/hello`, `POST /device/heartbeat` |
| Bot-free desktop | browser streams tab/system audio | `WS /ws/sessions/{id}` |
| Accounts, timetable, privacy | login, device tokens, `.ics`/photo timetable, export/delete | `/auth/*`, `/devices`, `/timetable/*`, `/me/export`, `DELETE /me` |

Audio formats: `pcm16`, `ima_adpcm` (what the pendant sends), `wav`, `webm`, `ogg`, `mp3`, `m4a`, `flac`.

---

## 7. Privacy: what is actually implemented
- Raw audio is **deleted right after transcription** (unless the user turns on `keep_audio`).
- Recording is refused until the student confirms consent in the app (`consent_recording`).
- Every query is filtered by user (tested). Device tokens can only upload, are stored hashed, and can be revoked instantly. Passwords use scrypt.
- Students can export all data, delete a recording (and the tasks and cards made from it), or delete the whole account including files.
- Share links never include the transcript, doubts, flags or tasks; photos only if the owner opts in.
- Transcripts and photos are sent to the speech/AI provider you configure. Say that honestly: "we don't keep raw audio" is true; "nothing leaves our server" is not.

---

## 8. Deploy (Render)

### Option A: Render free tier (what the team uses) + free Postgres
A free Render web service has **no persistent disk**: anything stored in files or in the default SQLite database is wiped on every redeploy and whenever the service sleeps and restarts. So keep the data in a free external Postgres instead:

1. Make a free Postgres database at https://neon.tech (or Supabase). Copy its connection string (starts with `postgresql://`).
2. On Render, open your web service -> Environment and set:
   - `KP_DATABASE_URL` = the connection string (the app switches it to the right driver itself)
   - `KP_STORAGE` = `db` (photos and audio-in-transit are stored in that same database, nothing on the disk)
   - `KP_ENV` = `prod`, `KP_SECRET_KEY` = a long random string, `KP_CORS_ORIGINS` = your frontend's address (never `*` in production)
   - `KP_ASR_*` and `KP_LLM_*` = your provider settings (section 2)
3. Build command `pip install -r requirements.txt`; start command `uvicorn app.main:app --host 0.0.0.0 --port $PORT`.
4. Redeploy, open `https://<your-app>.onrender.com/health`, then run `python scripts/smoke_all.py --wav lecture.wav --base-url https://<your-app>.onrender.com`.
5. Free-tier behaviour to expect: the first request after ~15 minutes idle takes up to a minute (the app is waking up). A lecture being processed at the moment it sleeps is resumed when the app wakes. The pendant firmware must retry for ~60 seconds on its first request.

Free databases have size limits (Neon free: 0.5 GB). Photos are small, and raw audio is deleted after transcription, so this is plenty for a demo. Check the provider's page for current limits.

### Option B: Render Blueprint (paid plan with a disk)
1. Push the project to GitHub (without `.env` and without `data/`).
2. On Render: New -> Blueprint -> pick the repo (`render.yaml` is included). Needs at least the **starter** plan and the **persistent disk**.
3. Set the environment variables: `KP_SECRET_KEY` (auto-generated), `KP_ASR_API_KEY`, `KP_LLM_API_KEY`, `KP_CORS_ORIGINS`.

More than one server instance: use Postgres plus `KP_STORAGE=db` (or replace `app/storage.py` with cloud storage such as S3).

## 9. Troubleshooting

| Problem | Fix |
|---|---|
| `no such column` / database errors after updating | new plain columns are added automatically at startup. If it still fails (e.g. you are coming from the very first zip), delete the `data` folder and restart |
| `/health` still says `mock` | `.env` is not in the project folder, has a typo, or the server was not restarted |
| Session `failed`: "AI service error ... 401/403" | wrong or missing API key |
| "AI service error ... 404" | wrong model name or base URL |
| "AI service error ... 429" | rate limit; wait a minute and `POST /sessions/{id}/reprocess` |
| "No speech detected" | microphone too quiet or too far, or the file is silent; record again closer |
| `WAV must be 16-bit` | convert the file to 16-bit PCM WAV |
| Session stuck on `processing` | check the server terminal for the error; restarting the server resumes it |
| PowerShell blocks `Activate.ps1` | `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` |
| Port 8000 in use | `uvicorn app.main:app --port 8001` and use that port everywhere |
| `403 Recording consent has not been given` | in the app / `PATCH /me` set `consent_recording` to true |

---

## 10. Folder map

```
app/
  main.py, config.py, db.py, models.py, schemas.py, security.py, deps.py
  audio.py              audio helpers (PCM, IMA-ADPCM)
  providers/            speech + AI connections, mock, and prompts.py  (all prompts are here: tune them here)
  pipeline/
    studyplan.py        the personal study schedule (need scores + placing blocks)
    process.py          recording -> transcript -> photo text -> notes -> error check -> cards + tasks
    cards.py            flashcards + spaced repetition
    testreview.py       mock-test review
    study.py            brief, digest, guide, insights, search, ask
  routers/              one file per area of the API
client/                 kognitpod-api.js (JS client for the app screens) + smoke.mjs (checks it against a running server)
docs/FIRMWARE_API.md    contract for the pendant firmware
firmware/adpcm_encoder.c  audio encoder for the pendant (matches the server exactly)
scripts/                demo_pendant.py, smoke_all.py
tests/                  61 automatic tests
Dockerfile, render.yaml, requirements.txt, .env.example
```

---

## 11. Connecting the app screens (frontend)

`client/kognitpod-api.js` is a dependency-free ES module with one method per endpoint. Copy it into the frontend.

```js
import { KognitPod } from "./kognitpod-api.js";
const api = new KognitPod({ baseUrl: "https://your-app.onrender.com", onUnauthorized: () => showLogin() });

await api.login(email, password);                         // token is kept in localStorage
const lectures = await api.sessions.list();               // Lectures screen
const s = await api.sessions.get(id);                     // Lecture detail (s.note when ready)
const due = await api.cards.list({ due: true });          // Cards review
await api.cards.review(card.id, "good");                  // again | hard | good | easy
await api.updateMe({ output_language: "Tamil" });         // Settings
await api.sessions.reprocess(id);                         // "Rewrite in my language" / retry

const rec = await api.startRecording({ subject_id });     // Record screen (phone/laptop mic, uploads every 30 s)
rec.mark("important"); rec.mark("doubt");
const done = await api.sessions.waitUntilReady((await rec.stop()).id, { onUpdate: showProgress });
```

Every call throws `ApiError` with a plain-language `message` (and `status`; `0` means the server could not be reached), ready to show in the error/offline states of the design. Photos of the board need the login header, so load them with `api.sessions.photoBlob(id, snapId)` and `URL.createObjectURL`.

Check the client against a running server: `node client/smoke.mjs http://localhost:8000` (Node 18+).
For a browser to call the server, put the frontend's address in `KP_CORS_ORIGINS`.
