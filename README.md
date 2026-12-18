# KognitPod backend

FastAPI service behind the KognitPod pendant and its web/mobile companion app. It receives lecture audio and board photos, turns them into notes, action items and reminders, and gives the student a pre-class brief and a daily digest.

```
pendant / phone / desktop ──audio chunks + photos──▶  /api/v1  ──▶  speech-to-text ─┐
                                                                    board photo OCR ─┼─▶ LLM ─▶ notes, action items,
                                                                                     │         stressed points, error check
 app ◀── notes · tasks · brief · digest · search · ask · calendar feed ◀─────────────┘
```

## Run it (no API keys needed)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # defaults use the built-in mock AI
uvicorn app.main:app --reload   # http://localhost:8000/docs
python scripts/demo_pendant.py  # in another terminal: acts like a pendant, prints the notes
pytest                          # 47 tests
```

With the mock providers the whole flow works but the "AI" is rule-based. To use real models set these in `.env`:

| Need | Setting | Notes |
|---|---|---|
| Speech to text | `KP_ASR_PROVIDER=openai` + `KP_ASR_BASE_URL` / `KP_ASR_API_KEY` / `KP_ASR_MODEL` | OpenAI or Groq (`https://api.groq.com/openai/v1`, `whisper-large-v3`) |
| Speech to text, local | `KP_ASR_PROVIDER=faster_whisper` | `pip install faster-whisper`, runs on your own machine |
| Notes / briefs / board OCR | `KP_LLM_PROVIDER=anthropic` + `KP_LLM_API_KEY` + `KP_LLM_MODEL` | |
| Same, with Gemini or any OpenAI-compatible | `KP_LLM_PROVIDER=openai` + `KP_LLM_BASE_URL` | e.g. `https://generativelanguage.googleapis.com/v1beta/openai` |

## What it does (your product goals → endpoints)

**App & web outputs**

| Goal | How it works | Endpoints |
|---|---|---|
| Concept blocks | Notes group the class into concepts; each block pairs what the teacher said with the board / textbook photo it came from (photo ids included) | `GET /sessions/{id}` → `note.concept_blocks` |
| Error-checked revision guide | One merged guide per subject: outline, formulas, stressed points, your mock-test mistakes, unanswered doubts. Statements the error check doubted are left out or corrected | `GET /subjects/{id}/guide` |
| Revision cards | Generated after the error check (no cards built on flagged statements); spaced repetition schedules the reviews | `GET /cards?due=true`, `POST /cards/{id}/review` (again/hard/good/easy), `GET /cards/stats` |
| Mock-test error fixes | Upload photos or text of a test: every question, your answer, the right answer, error type, fix; mistakes become cards; weak topics are tracked. Answers the AI had to solve itself are labelled | `POST /test-reviews`, `GET /test-reviews/{id}` |
| Daily digest | What you learned, what is due, tomorrow's classes, cards due (lectures and self-study) | `GET /digest` |
| Calendar deadlines & reminders | Spoken deadlines become tasks with dates; subscribe-able calendar feed with class times, evening-before revision reminders and deadlines | `/tasks`, `GET /calendar/info` |
| 1-tap peer notes | Read-only link a classmate opens with no account (web page + JSON). Transcript, doubts, flags and tasks are never shared; photos only if you opt in; revocable | `POST/DELETE /sessions/{id}/share`, `GET /shared/{token}/view` |
| Note-grounded Q&A | Answers only from your notes, board and textbook photos; cites the sessions | `POST /ask`, `GET /search` |
| Extras for the student | Pre-class brief, home-screen insights (weak topics, streak, open doubts), notes in your language (`PATCH /me {"output_language":"Tamil"}`) | `/brief`, `/brief/next`, `/insights` |

**Pendant & desktop capture**

| Goal | How it works | Endpoints |
|---|---|---|
| Dual microphones | Teacher mic = `track=teacher`, whisper mic = `track=student`; whispers become the student's doubts/reminders and never enter the lecture transcript | `POST /sessions/{id}/chunks?track=` |
| Camera: board and textbook pages | Photo upload with a `kind` hint; read by the vision model; `self_study` sessions can be only textbook pages | `POST /sessions/{id}/snapshots?kind=textbook` |
| Push-button moment marking | Short press = important, long press = doubt, with seconds since recording start; the notes explain each marked moment | `POST /sessions/{id}/marks` |
| Haptic/LED confirmation | Firmware side; the server gives clear status codes and the pendant's clock, consent flag and settings | `GET /device/hello`, `POST /device/heartbeat` (battery) |
| Bot-free desktop assistant | Browser captures tab/system audio and streams it | `WS /ws/sessions/{id}`, or chunk upload |
| Multilingual | Language auto-detected per chunk (or set `language`); notes written in your chosen language | `PATCH /me` |
| Accounts, devices, timetable, privacy | Login, scoped device tokens, timetable from `.ics` or a photo, export/delete everything | `/auth/*`, `/devices`, `/timetable/*`, `/me/export`, `DELETE /me` |

Audio formats accepted: raw `pcm16`, `ima_adpcm` (what the pendant sends), `wav`, `webm`, `ogg`, `mp3`, `m4a`, `flac`. Firmware contract: [docs/FIRMWARE_API.md](docs/FIRMWARE_API.md). C encoder: `firmware/adpcm_encoder.c`.

## Privacy by design (what is actually implemented)

* Raw audio is **deleted right after transcription** unless the user turns `keep_audio` on. Only the transcript and notes remain.
* Recording requires the student to set `consent_recording` in the app first (the API refuses otherwise).
* Every query is filtered by user; tested (`test_users_cannot_see_each_other`).
* Device tokens are scoped (upload only) and stored hashed; passwords use scrypt; revoking a device is instant.
* The student can export all data, delete a recording (with the tasks derived from it) or delete the whole account including files.
* Transcripts and photos are sent to the ASR/LLM provider you configure. Say that honestly in your pitch: "we don't keep raw audio" is true, "nothing leaves the server" is not.

## Deploy (Render)

`render.yaml` is included. You need a **persistent disk** (database + uploaded files live in `/data`). Set `KP_SECRET_KEY` (the blueprint generates one), the two API keys and `KP_CORS_ORIGINS` to your PWA's origin. For more than one server instance, move to Postgres (`KP_DATABASE_URL=postgresql+psycopg://...`, `pip install "psycopg[binary]"`) and swap `app/storage.py` for object storage.

## Layout

```
app/
  main.py, config.py, db.py, models.py, schemas.py, security.py, deps.py
  audio.py              PCM→WAV, IMA-ADPCM decode/encode
  providers/            asr.py, llm.py (+ mock.py), prompts.py  ← all prompts are in one file, tune them there
  pipeline/process.py   transcribe → board OCR → notes → error check → tasks
  pipeline/study.py     brief, digest, search, ask
  routers/              one file per area
tests/                  pytest; run with the mock providers, no network
```

## Upgrading from the first version

The database layout changed (dual-mic tracks, marks, cards, test reviews, sharing). If you have a `data/` folder from earlier demo runs, **delete it** before starting the new version. There is no migration step yet.

## Check everything against your real keys

```bash
python scripts/smoke_all.py --wav lecture.wav --whisper-wav murmur.wav --board whiteboard.jpg --textbook page.jpg --test-sheet mocktest.jpg
```

It runs every feature once and prints PASS / WARN / FAIL per step. Only `--wav` is required.

## Honest status

* **Tested:** the whole API and pipeline with the mock/fake providers (47 tests), the ADPCM format (C and Python give identical bytes), a live server run of every feature (`scripts/smoke_all.py`, mock AI), and, by you, real speech-to-text + real notes + task extraction on a real recording.
* **Not tested with real services yet:** board/textbook photo reading, timetable photo import, concept blocks pairing, marks/doubts wording, flashcards, revision guide, mock-test review, brief/digest/Q&A. The code and prompts exist and the plumbing is tested, but prompt quality on real material is unknown until you run `smoke_all.py`. Expect to tune `providers/prompts.py`.
* **Mock-test review caveat:** when there is no answer key and nothing marked on the sheet, the AI solves the questions itself and may be wrong. Those items are labelled `ai_solved` and their cards say "please verify". Giving an `answer_key` makes the corrections reliable. PDFs are not accepted (export pages as photos).
* **Dual-mic caveat:** the two mics are separate mono streams, so a whisper is only separated from the lecture if the firmware sends the second mic as `track=student`.
* **Not built:** the PWA/mobile screens, pendant firmware, PCB, Google Calendar login (the feed gives reminders without it), college-portal scraping, rate limiting, refresh tokens, a job queue (processing runs in-process; interrupted work resumes on restart), push notifications.
* **Limits to know:** search is keyword scoring (fine for one student's notes); the calendar feed uses UTC recurrence (right for India, no daylight saving); the sharing page is deliberately plain HTML.
