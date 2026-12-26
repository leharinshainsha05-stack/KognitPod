// Run:  node client/smoke.mjs http://localhost:8000     (Node 18+). Exercises the JS client against a running server.
import { KognitPod, ApiError } from "./kognitpod-api.js";

const base = process.argv[2] || "http://localhost:8000";
const api = new KognitPod({ baseUrl: base });
let fails = 0;
const ok = (name, cond, extra = "") => { console.log((cond ? "PASS " : "FAIL ") + name + (cond ? "" : "  " + extra)); if (!cond) fails++; };

const email = `js${Date.now()}@example.com`;
const user = await api.register({ email, password: "password123", name: "JS Test", consent_recording: true });
ok("register stores token", api.loggedIn && user.email === email);
ok("me", (await api.me()).email === email);

try { await api.login(email, "wrong-password"); ok("bad login rejected", false); }
catch (e) { ok("bad login rejected with plain message", e instanceof ApiError && e.status === 401 && e.message.length > 3, String(e)); }

await api.updateMe({ output_language: "Tamil" });
ok("language setting saved", (await api.me()).output_language === "Tamil");
await api.updateMe({ output_language: "English" });

const subj = await api.subjects.create({ name: "Data Structures", teacher: "Sugan" });
const s = await api.sessions.create({ source: "phone", subject_id: subj.id });
const n = 16000 * 2, buf = Buffer.alloc(n * 2);
for (let i = 0; i < n; i++) buf.writeInt16LE(Math.round(8000 * Math.sin((2 * Math.PI * 220 * i) / 16000)), i * 2);
const up = await api.sessions.uploadChunk(s.id, 0, new Blob([buf]), { fmt: "pcm16" });
ok("chunk uploaded", !!up);
const up2 = await api.sessions.uploadChunk(s.id, 0, new Blob([buf]), { fmt: "pcm16" });
ok("same chunk again is a harmless duplicate", up2.status === "duplicate", JSON.stringify(up2));
await api.sessions.mark(s.id, 1.5, "important", "key idea");
const fin = await api.sessions.finish(s.id, 1);
ok("finish accepted", ["processing", "ready"].includes(fin.status), fin.status);

const states = [];
const done = await api.sessions.waitUntilReady(s.id, { everyMs: 300, onUpdate: (x) => states.push(x.status) });
console.log("  status sequence:", [...new Set(states)].join(" -> "), done.error ? "| error: " + done.error : "");
ok("session reaches a final state", ["ready", "failed"].includes(done.status));

if (done.status === "ready") {
  const full = await api.sessions.get(s.id);
  ok("note has title + language", full.note?.title && full.note.language === "English", JSON.stringify(full.note?.language));
  ok("list shows lecture", (await api.sessions.list()).some((x) => x.id === s.id));
  const link = await api.sessions.share(s.id);
  const page = await fetch(link.view_url).then((r) => r.text());
  ok("share page renders without login", page.includes("<html"));
  await api.sessions.unshare(s.id);
  ok("cards list works", Array.isArray(await api.cards.list({ due: true })));
  const cards = await api.cards.list();
  if (cards.length) {
    const r = await api.cards.review(cards[0].id, "good");
    ok("card review schedules next", r.next_interval_days >= 0, JSON.stringify(r));
  }
  ok("digest", !!(await api.digest()).headline);
  ok("ask", typeof (await api.ask("binary trees")).answer === "string");
  ok("guide", !!(await api.subjects.guide(subj.id)));
  ok("insights", !!(await api.insights()));
  ok("calendar info", !!(await api.calendarInfo()));
  const tr = await api.testReviews.create({ typed_text: "Q1: 2+2? My answer: 5", subject_id: subj.id });
  const trDone = await api.testReviews.waitUntilReady(tr.id, { everyMs: 300 });
  ok("test review ready", trDone.status === "ready", trDone.status + " " + (trDone.error || ""));
  ok("rewrite in my language (reprocess)", (await api.sessions.reprocess(s.id)).status === "processing");
  await api.sessions.waitUntilReady(s.id, { everyMs: 300 });
}

await api.subjects.update(subj.id, { confidence: 1 });
const plan = await api.studyPlan.generate(7);
ok("study plan generated for a weak subject", plan.created > 0 && plan.needs[0].reasons.length > 0, JSON.stringify(plan.needs?.[0]));
const b0 = plan.blocks[0];
ok("block can be ticked off", (await api.studyPlan.updateBlock(b0.id, { status: "done" })).status === "done");
ok("study plan week view", (await api.studyPlan.list()).length > 0);

const t = await api.tasks.create({ title: "Read chapter 3", kind: "reading" });
await api.tasks.update(t.id, { done: true });
ok("task create + tick off", (await api.tasks.list()).some((x) => x.id === t.id && x.done));
const dev = await api.devices.pair("My pendant");
ok("pair pendant returns one-time token", dev.token?.startsWith("kpd_"));
await api.devices.revoke(dev.id);
ok("export my data", !!(await api.exportMyData()));

const offline = new KognitPod({ baseUrl: "http://localhost:1" }); offline.setToken("x");
try { await offline.me(); ok("offline error is readable", false); }
catch (e) { ok("offline error is readable", e.status === 0 && /internet/.test(e.message)); }

await api.deleteAccount("password123");
ok("delete account logs out", !api.loggedIn);
console.log(fails ? `\n${fails} FAILED` : "\nALL PASSED");
process.exit(fails ? 1 : 0);
