"""Evaluate answers against gold question/answer/citation pairs.

    python evaluate.py gold.json                       # runs the system live on every gold question
    python evaluate.py gold.json --pred answers.json   # scores an existing answer_batch.py output
    python evaluate.py gold.json --pred answers.json --judge   # + LLM-as-judge correctness

gold.json: [{"id": "Q1", "question": "...", "expected_answer": "...", "expected_citations": ["[SQL: payouts:PAY-8801]", ...]}]
(`answer` / `citations` are accepted as aliases.)

Metrics
  answer:    key-fact recall (IDs, numbers, dates, amounts in the gold answer found in the prediction),
             token F1, normalized containment, optional LLM judge (CORRECT=1 / PARTIAL=0.5 / INCORRECT=0)
  citations: strict precision/recall/F1 on normalized citations, and source-level (lenient) P/R/F1 where
             DOC matches on file, LOG on file+line within ±2, SQL/EMAIL/SLACK exact.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import get_settings  # noqa: E402

JUDGE_PROMPT = """You are grading an answer to an enterprise investigation question.
QUESTION: {q}
GOLD ANSWER: {gold}
CANDIDATE ANSWER: {pred}
Is the candidate factually consistent with the gold answer and does it contain its key facts?
Reply with exactly one word: CORRECT, PARTIAL or INCORRECT."""


def _norm_text(s: str) -> str:
    s = re.sub(r"\[(?:DOC|SQL|LOG|EMAIL|SLACK)\s*:[^\]]+\]", " ", s or "")
    s = s.replace("₹", " inr ").replace("*", " ")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9.\-: ]", " ", s.lower())).strip()


def _num_variants(tok: str) -> set[str]:
    t = tok.replace(",", "")
    out = {t}
    try:
        f = float(t)
        out |= {str(int(f)) if f == int(f) else str(f), f"{f:.2f}"}
    except ValueError:
        pass
    return out


def key_facts(s: str) -> list[str]:
    s = re.sub(r"\[(?:DOC|SQL|LOG|EMAIL|SLACK)\s*:[^\]]+\]", " ", s or "")
    facts = re.findall(r"\b[A-Z]{1,5}-\d[\d-]*\b", s)  # IDs
    facts += re.findall(r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?Z?)?", s)  # dates
    facts += re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", s)  # IPs
    rest = re.sub(r"\d{4}-\d{2}-\d{2}(?:T[\d:]+Z?)?|\b[A-Z]{1,5}-\d[\d-]*\b|\b(?:\d{1,3}\.){3}\d{1,3}\b", " ", s)
    facts += [n for n in re.findall(r"\d[\d,]*(?:\.\d+)?", rest) if len(n.replace(",", "")) >= 2]
    return list(dict.fromkeys(facts))


def fact_recall(gold: str, pred: str) -> float | None:
    facts = key_facts(gold)
    if not facts:
        return None
    p = (pred or "").replace(",", "")
    hit = 0
    for f in facts:
        if any(v in p for v in _num_variants(f)) or f.lower() in (pred or "").lower():
            hit += 1
    return hit / len(facts)


def token_f1(gold: str, pred: str) -> float:
    g, p = _norm_text(gold).split(), _norm_text(pred).split()
    if not g or not p:
        return 0.0
    common = Counter(g) & Counter(p)
    n = sum(common.values())
    if n == 0:
        return 0.0
    pr, rc = n / len(p), n / len(g)
    return 2 * pr * rc / (pr + rc)


def prf(pred: set, gold: set) -> tuple[float, float, float]:
    if not gold and not pred:
        return 1.0, 1.0, 1.0
    tp = len(pred & gold)
    p = tp / len(pred) if pred else 0.0
    r = tp / len(gold) if gold else 0.0
    return p, r, (2 * p * r / (p + r) if p + r else 0.0)


def lenient_match(pred: list[str], gold: list[str]) -> tuple[float, float, float]:
    def key(c):
        m = re.match(r"\[(\w+): ([^\]#]+?)(?:#[^\]]*)?\]", c)
        if not m:
            return (c, None)
        kind, ref = m.group(1), m.group(2)
        if kind == "LOG":
            f, _, ln = ref.rpartition(":")
            return ("LOG", f, int(ln.split("-")[0]) if ln.split("-")[0].isdigit() else ln)
        return (kind, ref)

    def same(a, b):
        if a[0] == "LOG" and b[0] == "LOG" and len(a) == 3 and len(b) == 3:
            return a[1] == b[1] and isinstance(a[2], int) and isinstance(b[2], int) and abs(a[2] - b[2]) <= 2
        return a == b

    P, G = [key(c) for c in set(pred)], [key(c) for c in set(gold)]
    tp_p = sum(1 for a in P if any(same(a, b) for b in G))
    tp_g = sum(1 for b in G if any(same(a, b) for a in P))
    p = tp_p / len(P) if P else (1.0 if not G else 0.0)
    r = tp_g / len(G) if G else 1.0
    return p, r, (2 * p * r / (p + r) if p + r else 0.0)


def normalize_cites(cites, store) -> list[str]:
    from rag.citations import extract_citations

    out = []
    text = " ".join(cites) if isinstance(cites, list) else str(cites or "")
    for _raw, kind, ref in extract_citations(text):
        r = store.resolve(kind, ref)
        out.append(r["normalized"])
    return list(dict.fromkeys(out))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("gold")
    ap.add_argument("--pred", help="answers.json from answer_batch.py (otherwise run live)")
    ap.add_argument("--judge", action="store_true", help="also use the configured LLM as a judge")
    ap.add_argument("--no-agent", action="store_true")
    ap.add_argument("--report", default="eval_report.json")
    args = ap.parse_args()

    s = get_settings()
    from rag.agent import RAGSystem

    rag = RAGSystem(s)
    gold = json.loads(Path(args.gold).read_text(encoding="utf-8"))
    for i, g in enumerate(gold):
        g.setdefault("id", f"Q{i + 1}")
    preds = {}
    if args.pred:
        preds = {str(p["id"]): p for p in json.loads(Path(args.pred).read_text(encoding="utf-8"))}

    rows = []
    for g in gold:
        gid = str(g["id"])
        if gid in preds:
            p = preds[gid]
        else:
            print(f"running {gid} …", flush=True)
            r = rag.answer(g["question"], agent_mode=not args.no_agent)
            p = {"answer": r["answer"], "citations": r["citations"]}
        ga = g.get("expected_answer") or g.get("answer") or ""
        gc = normalize_cites(g.get("expected_citations") or g.get("citations") or [], rag.store)
        pc = normalize_cites(p.get("citations") or [], rag.store)
        sp, sr, sf = prf(set(pc), set(gc))
        lp, lr, lf = lenient_match(pc, gc)
        row = {"id": gid, "fact_recall": fact_recall(ga, p["answer"]), "token_f1": round(token_f1(ga, p["answer"]), 3),
               "contains": bool(ga) and _norm_text(ga) in _norm_text(p["answer"]),
               "cite_precision": round(sp, 3), "cite_recall": round(sr, 3), "cite_f1": round(sf, 3),
               "cite_precision_lenient": round(lp, 3), "cite_recall_lenient": round(lr, 3), "cite_f1_lenient": round(lf, 3),
               "missing_citations": sorted(set(gc) - set(pc)), "extra_citations": sorted(set(pc) - set(gc))}
        if args.judge and ga:
            v = rag.llm.complete("You are a strict grader.", [{"role": "user", "content": JUDGE_PROMPT.format(q=g["question"], gold=ga, pred=p["answer"])}])
            word = (v["text"].strip().split() or ["INCORRECT"])[0].upper().strip(".")
            row["judge"] = {"CORRECT": 1.0, "PARTIAL": 0.5}.get(word, 0.0)
        rows.append(row)

    def avg(k):
        vals = [r[k] for r in rows if r.get(k) is not None]
        return round(sum(float(v) for v in vals) / len(vals), 3) if vals else None

    keys = ["fact_recall", "token_f1", "contains", "judge", "cite_precision", "cite_recall", "cite_f1",
            "cite_precision_lenient", "cite_recall_lenient", "cite_f1_lenient"]
    summary = {k: avg(k) for k in keys if any(k in r for r in rows)}
    print("\nid                 fact_rec  tokF1  citeP  citeR  citeF1  (lenient F1)" + ("  judge" if args.judge else ""))
    for r in rows:
        fr = "  -  " if r["fact_recall"] is None else f"{r['fact_recall']:.2f}"
        print(f"{r['id']:<18} {fr:>8}  {r['token_f1']:.2f}  {r['cite_precision']:.2f}   {r['cite_recall']:.2f}   {r['cite_f1']:.2f}    ({r['cite_f1_lenient']:.2f})"
              + (f"   {r['judge']}" if "judge" in r else ""))
    print("\nSUMMARY", json.dumps(summary, indent=1))
    Path(args.report).write_text(json.dumps({"summary": summary, "per_question": rows}, indent=2), encoding="utf-8")
    print(f"report -> {args.report}")


if __name__ == "__main__":
    main()
