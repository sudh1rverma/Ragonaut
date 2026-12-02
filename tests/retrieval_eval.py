"""Offline retrieval check (no LLM needed): for each gold question, how many of the gold citations
are surfaced by (a) one hybrid search_all call, and (b) the first agent-style step
(search_all + search_documents + lookup_entity on the IDs/names in the question).

    python tests/retrieval_eval.py [tests/gold_questions.json]
"""
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
logging.disable(logging.WARNING)
from config import get_settings  # noqa: E402
from rag.citations import SourceStore, collect_seen, extract_citations  # noqa: E402
from rag.index import Index  # noqa: E402
from rag.tools import Toolbox  # noqa: E402


def norm(store, cites):
    out = []
    for c in cites:
        for _r, k, ref in extract_citations(c):
            r = store.resolve(k, ref)
            assert r.get("valid"), f"gold citation invalid: {c} -> {r.get('reason')}"
            out.append(r["normalized"])
    return out


def hit(c, seen):
    if c in seen:
        return True
    if c.startswith("[DOC:"):  # same file+locator family (sub-chunks)
        return any(s.split("#")[0] == c.split("#")[0] and s.split("#")[1] == c.split("#")[1] for s in seen if "#" in s)
    return False


def main():
    gold_path = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent / "gold_questions.json")
    gold = json.loads(gold_path.read_text())
    s = get_settings()
    ix = Index(s)
    st = SourceStore(s.data_dir, ix.catalogue)
    tb = Toolbox(ix, st, s)
    print(f"embeddings: {ix.manifest['embed_backend']}:{ix.manifest['embed_model']} | reranker: {s.use_reranker}")
    tot_a = tot_b = n = 0
    for g in gold:
        gc = norm(st, g["expected_citations"])
        tb.reset()
        out_a = tb.execute("search_all", {"query": g["question"], "k": 10})
        seen_a = collect_seen(out_a, st)
        tb.execute("search_documents", {"query": g["question"], "k": 5})
        for e in ix.query_entities(g["question"])[:3]:
            tb.execute("lookup_entity", {"entity": e, "max_log_lines": 15})
        seen_b = tb.seen | seen_a
        ra = sum(hit(c, seen_a) for c in gc) / len(gc)
        rb = sum(hit(c, seen_b) for c in gc) / len(gc)
        tot_a += ra
        tot_b += rb
        n += 1
        miss = [c for c in gc if not hit(c, seen_b)]
        print(f"{g['id']:<18} search_all@10 recall={ra:.2f}   first-step recall={rb:.2f}   missing after step1: {miss}")
    print(f"\nMEAN  search_all@10 recall={tot_a / n:.2f}   first-step recall={tot_b / n:.2f}   (agent then continues with SQL/grep/read_source)")


if __name__ == "__main__":
    main()
