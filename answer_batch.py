"""Answer a batch of competition questions.

    python answer_batch.py questions.json answers.json
    python answer_batch.py questions.csv answers.json --csv answers.csv --no-agent

Input formats:
  JSON  ["q1", "q2"]  or  [{"id": "Q1", "question": "..."}]  or  {"questions": [...]}
  CSV   with a `question` column (optional `id` column)
  TXT   one question per line
Output: JSON list of {id, question, answer, citations, invalid_citations, unseen_citations, mode, elapsed, usage, error}.
Progress is saved after every question; re-running with --resume skips ids already answered.
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import get_settings  # noqa: E402


def load_questions(path: Path) -> list[dict]:
    if path.suffix.lower() == ".csv":
        with open(path, encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh))
        key = next((k for k in rows[0] if k.lower().strip() in ("question", "query", "q")), None) if rows else None
        if not key:
            raise ValueError("CSV needs a 'question' column")
        idk = next((k for k in rows[0] if k.lower().strip() in ("id", "qid", "question_id")), None)
        return [{"id": (r[idk] if idk else f"Q{i + 1}"), "question": r[key]} for i, r in enumerate(rows) if r[key].strip()]
    if path.suffix.lower() == ".txt":
        return [{"id": f"Q{i + 1}", "question": l.strip()} for i, l in enumerate(path.read_text(encoding="utf-8").splitlines()) if l.strip()]
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("questions") or data.get("data") or list(data.values())
    out = []
    for i, q in enumerate(data):
        if isinstance(q, str):
            out.append({"id": f"Q{i + 1}", "question": q})
        else:
            text = q.get("question") or q.get("query") or q.get("q")
            out.append({"id": str(q.get("id") or q.get("qid") or q.get("question_id") or f"Q{i + 1}"), "question": text})
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("questions")
    ap.add_argument("output")
    ap.add_argument("--csv", help="also write a CSV (id, question, answer, citations)")
    ap.add_argument("--no-agent", action="store_true", help="single-pass RAG instead of the multi-hop agent")
    ap.add_argument("--max-steps", type=int)
    ap.add_argument("--top-k", type=int)
    ap.add_argument("--no-reranker", action="store_true")
    ap.add_argument("--provider")
    ap.add_argument("--model")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--trace", action="store_true", help="include the full tool trace in the output")
    args = ap.parse_args()
    logging.basicConfig(level=logging.WARNING)

    s = get_settings(llm_provider=args.provider, llm_model=args.model)
    from rag.agent import RAGSystem

    rag = RAGSystem(s)
    qs = load_questions(Path(args.questions))
    out_path = Path(args.output)
    done = {}
    if args.resume and out_path.exists():
        done = {r["id"]: r for r in json.loads(out_path.read_text(encoding="utf-8"))}
    results = list(done.values())

    t0 = time.time()
    for n, q in enumerate(qs, 1):
        if q["id"] in done:
            continue
        print(f"[{n}/{len(qs)}] {q['id']}: {q['question'][:100]}", flush=True)
        res = rag.answer(q["question"], agent_mode=not args.no_agent, max_steps=args.max_steps, top_k=args.top_k,
                         use_reranker=False if args.no_reranker else None)
        row = {
            "id": q["id"],
            "question": q["question"],
            "answer": res["answer"],
            "citations": res["citations"],
            "invalid_citations": [i["ref"] for i in res.get("invalid", [])],
            "unseen_citations": res.get("unseen", []),
            "mode": res["mode"],
            "elapsed": res["elapsed"],
            "usage": res.get("usage"),
            "error": res.get("error"),
        }
        if args.trace:
            row["trace"] = res["trace"]
        results.append(row)
        out_path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"    -> {len(res['citations'])} citations, {res['elapsed']}s{'  ERROR: ' + res['error'] if res.get('error') else ''}")

    if args.csv:
        with open(args.csv, "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["id", "question", "answer", "citations"])
            for r in results:
                w.writerow([r["id"], r["question"], r["answer"], " ".join(r["citations"])])
    print(f"Done: {len(results)} answers -> {out_path} ({time.time() - t0:.0f}s)")


if __name__ == "__main__":
    main()
