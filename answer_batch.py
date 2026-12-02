"""Answer a batch of competition questions.

    python answer_batch.py questions.json answers.json
    python answer_batch.py questions.csv answers.json --csv answers.csv --no-agent

Input formats:
  JSON  ["q1", "q2"]  or  [{"id": "Q1", "question": "..."}]  or  {"questions": [...]}
  CSV   with a `question` column (optional `id` column)
  TXT   one question per line
Output: JSON list of {id, question, answer, citations, invalid_citations, unseen_citations, mode, elapsed, usage, error}.
Progress is saved after every question. With --resume, successful answers are reused
when both the question ID and text match. Failed or edited questions run again.
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import sys
import time
from pathlib import Path
from tempfile import NamedTemporaryFile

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


def save_checkpoint(path: Path, rows: list[dict]) -> None:
    """Replace the checkpoint once the new JSON has been fully written."""
    fh = NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    temp_path = Path(fh.name)
    try:
        with fh:
            json.dump(rows, fh, indent=2, ensure_ascii=False)
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)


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
    ap.add_argument("--resume", action="store_true", help="reuse successful answers with matching IDs and question text")
    ap.add_argument("--trace", action="store_true", help="include the full tool trace in the output")
    args = ap.parse_args()
    logging.basicConfig(level=logging.WARNING)

    qs = load_questions(Path(args.questions))
    out_path = Path(args.output)
    saved = {}
    if args.resume and out_path.exists():
        saved = {
            (row["id"], row["question"]): row
            for row in json.loads(out_path.read_text(encoding="utf-8"))
            if not row.get("error")
        }

    results = {}
    pending = []
    for n, q in enumerate(qs, 1):
        row = saved.get((q["id"], q["question"]))
        if row is None:
            pending.append((n, q))
        else:
            results[n] = row

    if pending:
        from rag.agent import RAGSystem

        rag = RAGSystem(get_settings(llm_provider=args.provider, llm_model=args.model))

    t0 = time.time()
    for n, q in pending:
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
        results[n] = row
        save_checkpoint(out_path, [results[i] for i in sorted(results)])
        print(f"    -> {len(res['citations'])} citations, {res['elapsed']}s{'  ERROR: ' + res['error'] if res.get('error') else ''}")

    ordered = [results[i] for i in sorted(results)]
    if not pending:
        save_checkpoint(out_path, ordered)

    if args.csv:
        with open(args.csv, "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["id", "question", "answer", "citations"])
            for r in ordered:
                w.writerow([r["id"], r["question"], r["answer"], " ".join(r["citations"])])
    print(f"Done: {len(results)} answers -> {out_path} ({time.time() - t0:.0f}s)")


if __name__ == "__main__":
    main()
