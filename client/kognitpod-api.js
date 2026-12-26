// KognitPod API client: plain ES module, no dependencies. Works in any frontend (React, Vue, plain JS, PWA).
//
//   import { KognitPod } from "./kognitpod-api.js";
//   const api = new KognitPod({ baseUrl: "https://your-app.onrender.com" });
//   await api.login("a@b.com", "password123");
//   const lectures = await api.sessions.list();
//
// Every method returns parsed JSON (or null for 204) and throws ApiError on failure:
//   err.status (HTTP code), err.message (the server's plain-language reason), err.body (raw detail).

export class ApiError extends Error {
  constructor(status, message, body) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.body = body;
  }
}

const TOKEN_KEY = "kognitpod_token";

function safeStorage() {
  try { return globalThis.localStorage || null; } catch { return null; }
}

export class KognitPod {
  constructor({ baseUrl = "http://localhost:8000", onUnauthorized } = {}) {
    this.baseUrl = baseUrl.replace(/\/+$/, "");
    this.api = this.baseUrl + "/api/v1";
    this.onUnauthorized = onUnauthorized; // called on any 401 (e.g. send the user to the login screen)
    this.token = safeStorage()?.getItem(TOKEN_KEY) || null;
    this._bind();
  }

  // ------------------------------------------------------------ core
  setToken(t) {
    this.token = t;
    const s = safeStorage();
    try { t ? s?.setItem(TOKEN_KEY, t) : s?.removeItem(TOKEN_KEY); } catch { /* private mode */ }
  }
  get loggedIn() { return !!this.token; }

  async _req(method, path, { query, json, form, body, headers = {}, raw = false } = {}) {
    let url = this.api + path;
    if (query) {
      const q = new URLSearchParams();
      for (const [k, v] of Object.entries(query)) if (v !== undefined && v !== null) q.set(k, String(v));
      if ([...q].length) url += "?" + q;
    }
    const h = { ...headers };
    if (this.token) h.Authorization = "Bearer " + this.token;
    let payload = body;
    if (json !== undefined) { h["Content-Type"] = "application/json"; payload = JSON.stringify(json); }
    if (form) payload = form; // FormData: the browser sets the multipart boundary itself
    let res;
    try {
      res = await fetch(url, { method, headers: h, body: payload });
    } catch (e) {
      throw new ApiError(0, "Cannot reach the server. Check your internet connection and try again.", String(e));
    }
    if (res.status === 401) this.onUnauthorized?.();
    if (!res.ok) {
      let detail = null;
      try { detail = await res.json(); } catch { /* not json */ }
      const d = detail?.detail;
      const msg = typeof d === "string" ? d
        : Array.isArray(d) ? d.map((x) => x.msg).join("; ")
        : d?.message || `Request failed (${res.status})`;
      throw new ApiError(res.status, msg, detail);
    }
    if (res.status === 204) return null;
    if (raw) return res;
    const ct = res.headers.get("content-type") || "";
    return ct.includes("json") ? res.json() : res.text();
  }

  _bind() {
    const r = (m, p, o) => this._req(m, p, o);
    const enc = encodeURIComponent;

    // ---------------------------------------------------------- account
    this.register = async ({ email, password, name = "", timezone, consent_recording = false }) => {
      const out = await r("POST", "/auth/register", { json: { email, password, name, timezone, consent_recording } });
      this.setToken(out.access_token);
      return out.user;
    };
    this.login = async (email, password) => {
      const out = await r("POST", "/auth/login", { json: { email, password } });
      this.setToken(out.access_token);
      return out.user;
    };
    this.logout = () => this.setToken(null);
    this.me = () => r("GET", "/me");
    // fields: name, timezone, consent_recording, keep_audio, output_language
    this.updateMe = (fields) => r("PATCH", "/me", { json: fields });
    this.exportMyData = () => r("GET", "/me/export");
    this.deleteAccount = async (password) => { await r("DELETE", "/me", { json: { password } }); this.setToken(null); };

    // ---------------------------------------------------------- pendant
    this.devices = {
      list: () => r("GET", "/devices"),
      pair: (name = "KognitPod") => r("POST", "/devices", { json: { name } }), // returns {..., token} ONCE
      revoke: (id) => r("DELETE", `/devices/${enc(id)}`),
    };

    // ---------------------------------------------------------- lectures
    this.sessions = {
      list: (opts = {}) => r("GET", "/sessions", { query: opts }),
      get: (id) => r("GET", `/sessions/${enc(id)}`),           // includes .note when ready
      note: (id) => r("GET", `/sessions/${enc(id)}/note`),     // full note incl. transcript
      transcript: (id) => r("GET", `/sessions/${enc(id)}/transcript`),
      create: ({ source = "phone", title = "", subject_id, language, started_at } = {}) =>
        r("POST", "/sessions", { json: { source, title, subject_id, language, started_at } }),
      uploadChunk: (id, seq, blob, { fmt, track = "teacher" } = {}) =>
        r("POST", `/sessions/${enc(id)}/chunks`, {
          query: { seq, fmt, track },
          body: blob,
          headers: { "Content-Type": "application/octet-stream" },
        }),
      uploadPhoto: (id, blob, kind) =>
        r("POST", `/sessions/${enc(id)}/snapshots`, { query: { kind }, body: blob, headers: { "Content-Type": blob.type || "image/jpeg" } }),
      mark: (id, offset_s, kind = "important", label = "") =>
        r("POST", `/sessions/${enc(id)}/marks`, { json: { offset_s, kind, label } }), // kind: important | doubt
      finish: (id, expected_chunks) => r("POST", `/sessions/${enc(id)}/finish`, { json: expected_chunks == null ? {} : { expected_chunks } }),
      reprocess: (id) => r("POST", `/sessions/${enc(id)}/reprocess`), // retry a failed one, or "Rewrite in my language"
      remove: (id) => r("DELETE", `/sessions/${enc(id)}`),
      // photo bytes need the login header, so fetch as a blob and use URL.createObjectURL(blob) in <img>
      photoBlob: async (id, snapId) => (await r("GET", `/sessions/${enc(id)}/snapshots/${enc(snapId)}/image`, { raw: true })).blob(),
      share: (id, include_images = false) => r("POST", `/sessions/${enc(id)}/share`, { json: { include_images } }),
      unshare: (id) => r("DELETE", `/sessions/${enc(id)}/share`),
      cards: (id) => r("GET", `/sessions/${enc(id)}/cards`),
      // Poll until the AI is done. onUpdate(session) is called each time. Resolves with the final session.
      waitUntilReady: async (id, { everyMs = 2000, timeoutMs = 5 * 60 * 1000, onUpdate } = {}) => {
        const t0 = Date.now();
        for (;;) {
          const s = await r("GET", `/sessions/${enc(id)}`);
          onUpdate?.(s);
          if (s.status === "ready" || s.status === "failed") return s;
          if (Date.now() - t0 > timeoutMs) throw new ApiError(0, "Processing is taking longer than usual. Check back in a minute.", s);
          await new Promise((res) => setTimeout(res, everyMs));
        }
      },
    };

    // ---------------------------------------------------------- study
    this.cards = {
      list: (opts = {}) => r("GET", "/cards", { query: opts }), // {due:true, subject_id, source, topic, limit}  (topic: a weak topic name)
      stats: () => r("GET", "/cards/stats"),
      create: (c) => r("POST", "/cards", { json: c }),
      update: (id, c) => r("PATCH", `/cards/${enc(id)}`, { json: c }),
      review: (id, rating) => r("POST", `/cards/${enc(id)}/review`, { json: { rating } }), // again|hard|good|easy
      remove: (id) => r("DELETE", `/cards/${enc(id)}`),
    };
    this.tasks = {
      list: (opts = {}) => r("GET", "/tasks", { query: opts }),
      create: (t) => r("POST", "/tasks", { json: t }),
      update: (id, t) => r("PATCH", `/tasks/${enc(id)}`, { json: t }), // e.g. {done:true}
      remove: (id) => r("DELETE", `/tasks/${enc(id)}`),
    };
    this.subjects = {
      list: () => r("GET", "/subjects"),
      create: (s) => r("POST", "/subjects", { json: s }),
      update: (id, s) => r("PATCH", `/subjects/${enc(id)}`, { json: s }),
      remove: (id) => r("DELETE", `/subjects/${enc(id)}`),
      guide: (id, refresh = false) => r("GET", `/subjects/${enc(id)}/guide`, { query: { refresh } }),
    };
    this.timetable = {
      list: () => r("GET", "/timetable"),
      next: () => r("GET", "/timetable/next"),
      addSlot: (slot) => r("POST", "/timetable/slots", { json: slot }),
      updateSlot: (id, fields) => r("PATCH", `/timetable/slots/${enc(id)}`, { json: fields }), // {room?, start_time?, end_time?, weekday?, subject_id?}
      removeSlot: (id) => r("DELETE", `/timetable/slots/${enc(id)}`),
      importIcs: (file) => { const f = new FormData(); f.append("file", file); return r("POST", "/timetable/import-ics", { form: f }); },
      importImage: (file) => { const f = new FormData(); f.append("file", file); return r("POST", "/timetable/import-image", { form: f }); },
    };
    this.brief = (subject_id, refresh = false) => r("GET", "/brief", { query: { subject_id, refresh } });
    this.briefNext = (refresh = false) => r("GET", "/brief/next", { query: { refresh } });
    this.digest = (date, refresh = false) => r("GET", "/digest", { query: { date, refresh } });
    this.search = (q, subject_id, limit) => r("GET", "/search", { query: { q, subject_id, limit } });
    this.ask = (question, subject_id) => r("POST", "/ask", { json: { question, subject_id } });
    this.insights = () => r("GET", "/insights");
    this.calendarInfo = () => r("GET", "/calendar/info"); // contains the subscribe link

    // The student's OWN study schedule (separate from the college timetable): time shared out by how each subject is going.
    this.studyPlan = {
      settings: () => r("GET", "/study-plan/settings"),                                  // {weekly_hours, windows, custom_windows}
      saveSettings: (s) => r("PUT", "/study-plan/settings", { json: s }),                // {weekly_hours?, windows?: [{weekday,start,end}]}
      needs: () => r("GET", "/study-plan/needs"),                                        // per subject: need, reasons, suggested hours/week
      list: (from, to) => r("GET", "/study-plan", { query: { from, to } }),              // blocks for the week view
      generate: (days = 7) => r("POST", "/study-plan/generate", { json: { days } }),     // re-plan; manual/moved/done blocks are kept
      addBlock: (b) => r("POST", "/study-plan/blocks", { json: b }),                     // {subject_id, start_at, end_at, note?}
      updateBlock: (id, b) => r("PATCH", `/study-plan/blocks/${enc(id)}`, { json: b }),  // move it, or {status: done|skipped|planned}
      removeBlock: (id) => r("DELETE", `/study-plan/blocks/${enc(id)}`),
    };

    this.testReviews = {
      list: () => r("GET", "/test-reviews"),
      get: (id) => r("GET", `/test-reviews/${enc(id)}`),
      // photos: array of File/Blob; any of typed_text / answer_key / subject_id / title optional
      create: ({ photos = [], typed_text = "", answer_key = "", subject_id, title = "" } = {}) => {
        const f = new FormData();
        photos.forEach((p) => f.append("files", p));
        f.append("typed_text", typed_text);
        f.append("answer_key", answer_key);
        f.append("title", title);
        if (subject_id) f.append("subject_id", subject_id);
        return r("POST", "/test-reviews", { form: f });
      },
      reprocess: (id) => r("POST", `/test-reviews/${enc(id)}/reprocess`),
      remove: (id) => r("DELETE", `/test-reviews/${enc(id)}`),
      waitUntilReady: async (id, { everyMs = 2000, timeoutMs = 3 * 60 * 1000 } = {}) => {
        const t0 = Date.now();
        for (;;) {
          const t = await r("GET", `/test-reviews/${enc(id)}`);
          if (t.status === "ready" || t.status === "failed") return t;
          if (Date.now() - t0 > timeoutMs) throw new ApiError(0, "Still processing. Check back in a minute.", t);
          await new Promise((res) => setTimeout(res, everyMs));
        }
      },
    };

    // public share page (no login): https://server/api/v1/shared/{token}/view
    this.shareViewUrl = (token) => `${this.api}/shared/${enc(token)}/view`;
    this.health = () => fetch(this.baseUrl + "/health").then((x) => x.json());
  }

  // ------------------------------------------------------------ phone / laptop recording
  // Records the microphone in 30-second standalone pieces (each piece is a complete audio file, so the server can
  // transcribe it on its own) and uploads each one as soon as it is ready.
  //   const rec = api.startRecording({ subject_id, onChunk, onError });
  //   rec.mark("important") / rec.mark("doubt");  const session = await rec.stop();   // stop() also finishes the lecture
  async startRecording({ subject_id, title = "", segmentMs = 30000, onChunk, onError } = {}) {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const session = await this.sessions.create({ source: "phone", title, subject_id });
    const mime = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"].find((m) => globalThis.MediaRecorder?.isTypeSupported?.(m)) || "";
    const fmt = mime.includes("mp4") ? "m4a" : "webm";
    const t0 = Date.now();
    let seq = 0, stopped = false, current = null, timer = null;
    const pending = [];

    const startSegment = () => {
      const rec = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
      const parts = [];
      rec.ondataavailable = (e) => e.data.size && parts.push(e.data);
      rec.onstop = () => {
        const blob = new Blob(parts, { type: rec.mimeType || mime });
        if (blob.size) {
          const n = seq++;
          pending.push(
            this.sessions.uploadChunk(session.id, n, blob, { fmt }).then(() => onChunk?.(n)).catch((e) => onError?.(e))
          );
        }
        if (!stopped) startSegment();
      };
      rec.start();
      current = rec;
      timer = setTimeout(() => rec.state === "recording" && rec.stop(), segmentMs);
    };
    startSegment();

    return {
      session,
      mark: (kind = "important", label = "") =>
        this.sessions.mark(session.id, (Date.now() - t0) / 1000, kind, label).catch((e) => onError?.(e)),
      stop: async () => {
        stopped = true;
        clearTimeout(timer);
        await new Promise((res) => { const prev = current.onstop; current.onstop = (e) => { prev(e); res(); }; current.stop(); });
        stream.getTracks().forEach((t) => t.stop());
        await Promise.all(pending);
        return this.sessions.finish(session.id, seq);
      },
    };
  }
}

export default KognitPod;
