# Pendant ⇄ server contract

Everything the ESP32 firmware needs. The live, always-correct reference is `GET /docs` (Swagger) on the running server.

Base URL: `https://<your-server>/api/v1`

## 1. Pairing (once, done in the app)

The student logs in to the app → **Add device** → the server returns a token that looks like `kpd_...`.
It is shown **once**. Store it in the pendant (NVS/flash) and send it on every request:

```
Authorization: Bearer kpd_xxxxxxxx
```

A device token can only: start a session, upload audio/photos, finish a session. It cannot read notes, so a lost pendant leaks nothing.
The student can revoke it in the app; the next request then gets `401`.

## 1b. On every Wi-Fi connect

```
GET  /device/hello      -> {"server_time":"2026-12-21T04:35:00Z","consent_recording":true,"user_timezone":"Asia/Kolkata",
                            "recommended":{"chunk_seconds":20,"fmt":"ima_adpcm","sample_rate":16000,"tracks":["teacher","student"]}}
POST /device/heartbeat  {"battery_pct": 72, "firmware": "0.3.1"}
```
Set the pendant's clock from `server_time` (no RTC needed). If `consent_recording` is false, do not record: buzz the "open the app" pattern.

## 2. Recording flow

```
POST /sessions                      {"source":"pendant"}                      -> {"id": "...", "status":"recording"}
POST /sessions/{id}/chunks?seq=0&fmt=ima_adpcm&sample_rate=16000   (body = raw bytes)
POST /sessions/{id}/chunks?seq=1&fmt=ima_adpcm&sample_rate=16000
POST /sessions/{id}/snapshots       (body = JPEG, Content-Type: image/jpeg)   (any time, on a double-press)
POST /sessions/{id}/finish          {"expected_chunks": 2}                    -> status "processing"
```

The server then transcribes, builds notes and creates reminders. The pendant does **not** wait for it: the app polls `GET /sessions/{id}`.

### Two microphones
The teacher mic and the whisper mic are two separate **mono** streams. Send each as its own chunk series with `track=`:

```
POST /sessions/{id}/chunks?seq=0&fmt=ima_adpcm&track=teacher     (the mic facing the teacher)
POST /sessions/{id}/chunks?seq=0&fmt=ima_adpcm&track=student     (the mic facing you)
```
Each track has its own `seq` counter starting at 0. `expected_chunks` in `finish` counts the **teacher** track. The student track is optional: if the student never whispered, skip it. With the shared I2S bus, read the two slots as stereo and split left/right samples into two buffers before encoding each with `firmware/adpcm_encoder.c` (the encoder is mono).

### Button marks
```
POST /sessions/{id}/marks   {"offset_s": 1834.2, "kind": "important"}     short press
POST /sessions/{id}/marks   {"offset_s": 1860.0, "kind": "doubt"}         long press
```
`offset_s` = seconds since the recording started (use `millis()` minus the start time). Retry-safe (same kind within 1 s is not duplicated). The lecture text from the ~25 seconds BEFORE the press is attached to the mark, because people press after hearing something. Marks must arrive before `finish`.

### Photos
`POST /sessions/{id}/snapshots?kind=whiteboard|slide|textbook|notes` with the JPEG as the body. Use `kind=textbook` when the user is photographing a book page. Also allowed with `source=self_study` sessions that have no audio at all.

### Chunk rules
| | |
|---|---|
| Length | 10–30 s per chunk (keeps RAM small and retries cheap) |
| `seq` | 0, 1, 2 … in recording order, no gaps (separate counter per `track`) |
| Format | `ima_adpcm` (recommended: 8 KB/s at 16 kHz) or `pcm16` (32 KB/s) |
| Sample rate | 16000 (`sample_rate=` query) |
| Channels | mono |
| ADPCM state | **predictor=0, step index=0 at the start of every chunk** (see `firmware/adpcm_encoder.c`, verified byte-identical with the server) |
| Max size | 25 MB per chunk |

Optional but recommended: header `X-Content-SHA256: <hex sha256 of the body>`. If Wi-Fi corrupts the upload the server answers `422` and you resend.

### Retrying is always safe
Sending the **same `seq` with the same bytes** again returns `200 {"status":"duplicate"}`. So the rule is simple: *keep resending a chunk until you get 200 or 201, then delete it from the SD card.* Same `seq` with **different** bytes returns `409`.

## 3. Offline recording (SD card → sync later)

1. While offline, write each chunk to the SD card as a file (`<local-session-id>/<seq>.adpcm`) and remember the start time (UTC).
2. When Wi-Fi/hotspot is available:
   - `POST /sessions` with `{"source":"pendant","started_at":"2026-12-21T04:35:00Z"}`. The server matches the class from the timetable using this time.
   - upload every chunk (any order is fine, they are keyed by `seq`), and the photos with `?captured_at=<ISO time>`
   - `POST /sessions/{id}/finish` with `{"expected_chunks": N}`.
   - If chunks are missing the server answers `409 {"detail":{"missing":[3,7]}}` → upload those → finish again.
3. After a `finish` that returns 200, delete the local files.

`started_at` in the future is clamped to "now". The pendant needs a correct clock: get it by NTP when it connects, or from the phone over BLE.

## 4. Status codes

| Code | Meaning | What the firmware does |
|---|---|---|
| 200 / 201 | stored (or duplicate) | delete local copy, continue |
| 400 | empty body / bad length | bug, don't retry |
| 401 | token invalid or revoked | stop uploading, buzz "re-pair" pattern |
| 403 | recording consent not given in the app | tell the user to open the app |
| 409 | session already finished, or `seq` conflict / missing chunks | read `detail` |
| 413 | chunk too large | use shorter chunks |
| 415 | format unknown | send `fmt=` |
| 422 | checksum mismatch | resend |
| 5xx / network error | server or Wi-Fi problem | retry with backoff (2 s, 4 s, 8 s … max 60 s), data stays on SD |

## 5. Suggested pendant feedback (coin motor + LED)

| Event | Motor | LED |
|---|---|---|
| recording started | 1 short buzz | solid on (recording indicator: **keep it, it is the consent signal for people nearby**) |
| photo taken | 2 short buzzes | blink |
| session uploaded | 1 long buzz | off |
| important mark saved | 1 short buzz | blink once |
| doubt mark saved | 2 short buzzes | blink twice |
| error / re-pair | 3 short buzzes | fast blink |
| battery < 15 % | 2 long buzzes | slow blink |

## 6. Browser / desktop capture (PWA)

Two options, same server:

* **REST:** `MediaRecorder` with `timeslice` (e.g. 10 000 ms) → `POST /sessions/{id}/chunks?seq=N` with the blob (`Content-Type: audio/webm`).
* **WebSocket:** `wss://<server>/api/v1/ws/sessions/{id}?token=<jwt>&fmt=webm` → `ws.send(blob)` for each slice (server replies `{"type":"ack","seq":n}`) → `ws.send('{"type":"finish"}')`.

System audio without a bot: `navigator.mediaDevices.getDisplayMedia({audio:true, video:true})`, then mix with the microphone from `getUserMedia`. Chrome on Windows captures whole-screen audio; on macOS only a **tab's** audio can be captured.
