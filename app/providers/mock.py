"""Offline stand-in for the LLM. It is rule-based, so tests and demos run with no API key and produce plausible output."""
import re

_ACTION = re.compile(r"\b(homework|assignment|submit|submission|exam|test|quiz|deadline|due|read chapter)\b", re.I)
_STRESS = re.compile(r"\b(important|remember|exam|don'?t forget|will come|must know)\b", re.I)
_DATE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text or "") if s.strip()]


def _kind(s: str) -> str:
    low = s.lower()
    if "exam" in low or "test" in low or "quiz" in low:
        return "exam"
    if "homework" in low or "assignment" in low:
        return "homework"
    if "deadline" in low or "due" in low or "submit" in low:
        return "deadline"
    return "other"


class MockLLM:
    name = "mock"
    model = "mock"

    def run_task(self, task: str, payload: dict) -> dict:
        return getattr(self, f"_{task}")(payload)

    def _notes(self, p: dict) -> dict:
        transcript = p.get("transcript") or ""
        extra_actions = []
        if not transcript and p.get("parts"):  # long lecture: the pipeline passes per-part summaries
            transcript = " ".join(pt.get("summary", "") + " " + " ".join(pt.get("key_points", [])) for pt in p["parts"])
            for pt in p["parts"]:
                extra_actions += pt.get("action_items", [])
        photos = p.get("board_photos", [])
        board_text = " ".join(ph.get("text", "") for ph in photos)
        text = " ".join(x for x in (transcript, board_text) if x)
        sents = _sentences(text)
        actions = list(extra_actions)
        for s in sents:
            if _ACTION.search(s):
                m = _DATE.search(s)
                actions.append({"title": s[:120], "due": m.group(1) if m else None, "kind": _kind(s), "evidence": s[:160]})
        t_sents = _sentences(transcript)
        blocks = [
            {"title": s[:60], "explanation": s, "formulas": [], "diagram": "", "sources": ["audio"], "board_refs": [], "stressed": bool(_STRESS.search(s))}
            for s in t_sents[:3]
        ]
        for ph in photos:  # pair the first block with each photo, like a real "concept block"
            if blocks:
                blocks[0]["board_refs"].append(ph["index"])
                blocks[0]["sources"].append("textbook" if ph.get("kind") == "textbook" else "board")
                blocks[0]["diagram"] = ph.get("text", "")[:100]
            else:
                blocks.append({"title": f"Page {ph['index']}", "explanation": ph.get("text", ""), "formulas": [], "diagram": "",
                               "sources": ["textbook" if ph.get("kind") == "textbook" else "board"], "board_refs": [ph["index"]], "stressed": False})
        moments, doubts = [], []
        for m in p.get("marks", []):
            if m.get("kind") == "doubt":
                doubts.append({"question": f"What does this mean: {m.get('context', '')[:80]}?", "answer": "", "covered": False, "source": "mark"})
            else:
                moments.append({"at_s": m.get("at_s"), "what_was_said": m.get("context", "")[:200], "why_it_matters": "You marked this as important."})
        for sv in _sentences(p.get("student_voice", "")):
            doubts.append({"question": sv, "answer": "", "covered": False, "source": "whisper"})
        return {
            "title": " ".join(text.split()[:6]) or "Untitled session",
            "summary": " ".join(sents[:3])[:700],
            "key_points": sents[:5],
            "concept_blocks": blocks,
            "action_items": actions,
            "stressed": [s for s in sents if _STRESS.search(s)][:5],
            "marked_moments": moments,
            "doubts": doubts,
            "revision_topics": [s[:80] for s in sents[:3]],
            "glossary": [],
            "_language": p.get("output_language"),
        }

    def _partial(self, p: dict) -> dict:
        sents = _sentences(p.get("text", ""))
        return {
            "summary": " ".join(sents[:3]),
            "key_points": sents[:5],
            "stressed": [s for s in sents if _STRESS.search(s)][:3],
            "action_items": [
                {"title": s[:120], "due": (_DATE.search(s).group(1) if _DATE.search(s) else None), "kind": _kind(s), "evidence": s[:160]}
                for s in sents
                if _ACTION.search(s)
            ],
        }

    def _errors(self, p: dict) -> dict:
        if "FLAGME" in p.get("transcript", ""):
            return {"flags": [{"quote": "FLAGME", "issue": "mock flagged phrase", "suggestion": "check it", "confidence": "low"}]}
        return {"flags": []}

    def _board(self, p: dict) -> dict:
        return {"kind": "whiteboard", "text": "[mock board text] x^2 + y^2 = z^2"}

    def _brief(self, p: dict) -> dict:
        notes = p.get("notes", [])
        subject = p.get("subject") or "this subject"
        topics = []
        for n in notes:
            topics += n.get("stressed", []) + n.get("revision_topics", [])
        seen, uniq = set(), []
        for t in topics:
            if t not in seen:
                seen.add(t)
                uniq.append(t)
        return {
            "headline": f"Revise {subject} before your next class",
            "quick_recap": notes[0]["summary"] if notes else "No recorded classes yet.",
            "must_revise": [{"topic": t, "why": "stressed or flagged for revision", "minutes": 5} for t in uniq[:5]],
            "self_test": [f"Explain: {t}" for t in uniq[:4]],
        }

    def _digest(self, p: dict) -> dict:
        sessions = p.get("sessions", [])
        return {
            "headline": f"{len(sessions)} class(es) captured today",
            "summary": " ".join(s.get("summary", "") for s in sessions)[:500] or "Nothing recorded today.",
            "learned_today": [kp for s in sessions for kp in s.get("key_points", [])][:8],
            "due_soon": [f"{t['title']} ({t['due']})" for t in p.get("due_tasks", [])],
            "tomorrow": [f"{c['subject']} at {c['start']}" for c in p.get("tomorrow_classes", [])],
            "focus_tip": "Revise the stressed points before sleeping.",
        }

    def _ask(self, p: dict) -> dict:
        ctx = p.get("context", [])
        if not ctx:
            return {"answer": "I could not find this in your notes.", "sources": []}
        return {"answer": f"From your notes: {ctx[0].get('summary', '')}", "sources": [ctx[0]["session_id"]]}

    def _cards(self, p: dict) -> dict:
        flagged = " ".join(f.get("quote", "") for f in p.get("flags", []))
        cards = []
        for kp in p.get("key_points", []) + p.get("stressed", []):
            if kp and kp not in flagged and not (flagged and flagged in kp):
                cards.append({"front": f"Explain: {kp[:70]}", "back": kp, "topic": "mock"})
        for g in p.get("glossary", []):
            cards.append({"front": f"Define {g['term']}", "back": g.get("definition", ""), "topic": g["term"]})
        return {"cards": cards[:12]}

    def _testreview(self, p: dict) -> dict:
        return {
            "summary": "Mock review: one question right, one wrong.",
            "score_text": "1/2",
            "items": [
                {"question": "Q1 mock", "your_answer": "A", "correct_answer": "A", "correct": True, "error_type": "", "topic": "Mock Topic", "fix": "", "answer_source": "key"},
                {"question": "Q2 mock", "your_answer": "B", "correct_answer": "C", "correct": False, "error_type": "careless", "topic": "Mock Topic", "fix": "Re-read the sign.", "answer_source": "key"},
            ],
            "weak_topics": ["Mock Topic"],
            "advice": ["Practise 5 more Mock Topic problems."],
        }

    def _guide(self, p: dict) -> dict:
        notes = p.get("notes", [])
        return {
            "title": f"Revision guide: {p.get('subject') or 'subject'}",
            "overview": " ".join(n.get("summary", "") for n in notes)[:600],
            "outline": [{"topic": n.get("title", ""), "key_ideas": n.get("key_points", [])[:4]} for n in notes],
            "formulas_definitions": [f"{g['term']}: {g['definition']}" for n in notes for g in n.get("glossary", [])],
            "common_mistakes": [m for m in p.get("mistakes", [])][:8],
            "stressed": [x for n in notes for x in n.get("stressed", [])][:8],
            "exam_tips": ["Revise the stressed points first."],
            "open_doubts": [d for d in p.get("open_doubts", [])][:8],
        }

    def _timetable(self, p: dict) -> dict:
        return {"slots": [{"subject": "Mock Subject", "teacher": "", "weekday": 0, "start": "09:00", "end": "10:00", "room": "101"}]}
