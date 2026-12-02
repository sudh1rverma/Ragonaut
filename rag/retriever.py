"""Hybrid retrieval: BM25 + dense + exact-entity path, fused with Reciprocal Rank Fusion,
optionally re-scored by a cross-encoder."""
from __future__ import annotations

import math
from functools import lru_cache

import numpy as np

from .embeddings import Reranker
from .index import Index, index_text
from .utils import cidr_prefix, parse_ts

ALL_SOURCES = ("doc", "email", "slack", "log", "db")


@lru_cache(maxsize=2)
def get_reranker(model_name: str) -> Reranker:
    return Reranker(model_name)


class HybridRetriever:
    def __init__(self, index: Index):
        self.ix = index
        self.s = index.settings

    # ------------------------------------------------------------------
    def _mask(self, sources, start=None, end=None, files=None) -> np.ndarray:
        n = len(self.ix.chunks)
        if not sources:
            m = np.ones(n, dtype=bool)
        else:
            m = np.zeros(n, dtype=bool)
            for s in sources:
                if s in self.ix.source_mask:
                    m |= self.ix.source_mask[s]
        if files:
            fs = {f.split("/")[-1] for f in files}
            m &= np.array([c.get("file") in fs for c in self.ix.chunks])
        if start or end:
            lo = parse_ts(start) if start else None
            hi = parse_ts(end) if end else None
            for i in np.nonzero(m)[0]:
                ts = self.ix.chunks[i].get("ts")
                if not ts:
                    m[i] = False
                    continue
                try:
                    t = parse_ts(ts)
                except Exception:
                    m[i] = False
                    continue
                if (lo and t < lo) or (hi and t > hi):
                    m[i] = False
        return m

    def _ranked(self, scores: np.ndarray, mask: np.ndarray, n: int) -> list[int]:
        s = np.where(mask, scores, -np.inf)
        n = min(n, int(mask.sum()))
        if n <= 0:
            return []
        idx = np.argpartition(-s, n - 1)[:n]
        idx = idx[np.argsort(-s[idx])]
        return [int(i) for i in idx if np.isfinite(s[i]) and s[i] > -np.inf]

    def _expand(self, e: str) -> list[str]:
        pre = cidr_prefix(e) if "/" in e else None
        if pre:
            return [k for k in self.ix.entities if k.startswith(pre)]
        return [e]

    def entity_hits(self, entities: list[str], mask: np.ndarray, bm25_scores: np.ndarray, n: int = 60) -> list[int]:
        counts: dict[int, int] = {}
        for e in entities:
            idxs = sorted({i for k in self._expand(e) for i in self.ix.entities.get(k, [])})
            for i in idxs:
                if mask[i]:
                    counts[i] = counts.get(i, 0) + 1
        return sorted(counts, key=lambda i: (-counts[i], -bm25_scores[i]))[:n]

    # ------------------------------------------------------------------
    def search(self, query: str, sources=None, k: int | None = None, use_reranker: bool | None = None,
               start: str | None = None, end: str | None = None, n_candidates: int = 60,
               files: list[str] | None = None) -> list[dict]:
        k = k or self.s.top_k
        use_reranker = self.s.use_reranker if use_reranker is None else use_reranker
        mask = self._mask(sources, start, end, files)
        if not mask.any():
            return []

        bm = self.ix.bm25.scores(query)
        use_lines = not sources or "log" in sources
        # For logs, window-level BM25 dilutes needle lines -> logs get their lexical signal from line-level BM25.
        bm_mask = mask & ~self.ix.source_mask.get("log", np.zeros_like(mask)) if use_lines else mask
        bm_rank = [i for i in self._ranked(bm, bm_mask, n_candidates) if bm[i] > 0]

        qv = self.ix.embedder.encode_query(query)
        dn = self.ix.dense @ qv
        dn_rank = self._ranked(dn, mask, n_candidates)

        ents = self.ix.query_entities(query)
        id_rank = self.entity_hits(ents, mask, bm) if ents else []
        line_rank = self.log_line_windows(query, mask, n_candidates) if use_lines else []

        fused: dict[int, float] = {}
        why: dict[int, dict] = {}
        for name, ranking, weight in (("bm25", bm_rank, 1.0), ("dense", dn_rank, 1.0), ("id", id_rank, 1.2),
                                      ("logline", line_rank, 1.0)):
            for r, i in enumerate(ranking):
                fused[i] = fused.get(i, 0.0) + weight / (self.s.rrf_k + r + 1)
                why.setdefault(i, {})[name] = r + 1
        by_fused = sorted(fused, key=lambda i: -fused[i])
        cand = by_fused[: max(self.s.rerank_candidates, k)]
        multi = not sources or len(sources) > 1
        if multi:  # make sure every source type gets a chance (top-3 of each) before reranking / diversification
            for st in ALL_SOURCES:
                cand += [i for i in by_fused if self.ix.chunks[i]["source_type"] == st][:3]
            cand = list(dict.fromkeys(cand))

        rerank_used = False
        final_scores = {i: fused[i] for i in cand}
        if use_reranker and cand:
            rr = get_reranker(self.s.reranker_model)
            if rr.available:
                rs = rr.score(query, [index_text(self.ix.chunks[i])[:1500] for i in cand])
                mx = max(fused[i] for i in cand)
                for i, r in zip(cand, rs):
                    final_scores[i] = 0.7 * (1 / (1 + math.exp(-r))) + 0.3 * (fused[i] / mx)
                    why[i]["rerank"] = round(float(r), 3)
                rerank_used = True

        ranked = sorted(cand, key=lambda i: -final_scores[i])
        # at most 2 chunks from the same document file, so one long document cannot crowd out the rest
        per_file: dict[str, int] = {}
        capped = []
        for i in ranked:
            c = self.ix.chunks[i]
            if c["source_type"] == "doc":
                per_file[c["file"]] = per_file.get(c["file"], 0) + 1
                if per_file[c["file"]] > 2:
                    continue
            capped.append(i)
        ranked = capped
        if multi and k >= 5:  # diversified: guarantee a slot for the best hit of each source type
            quota = 2 if k >= 15 else 1
            picks = []
            for st in ALL_SOURCES:
                picks += [i for i in ranked if self.ix.chunks[i]["source_type"] == st][:quota]
            # keep strongly-ranked items first; per-source picks only fill remaining slots
            head = [i for i in ranked if i not in picks][: max(0, k - len(picks))]
            order = sorted(set(head) | set(picks[: k]), key=lambda i: -final_scores[i])[:k]
        else:
            order = ranked[:k]
        out = []
        for rank, i in enumerate(order, start=1):
            c = self.ix.chunks[i]
            out.append({
                "rank": rank,
                "score": round(float(final_scores[i]), 4),
                "chunk_id": c["id"],
                "citation": c["citation"],
                "source_type": c["source_type"],
                "title": c["title"],
                "ts": c.get("ts"),
                "text": c["text"],
                "signals": why.get(i, {}),
                "reranked": rerank_used,
            })
        return out

    # ------------------------------------------------------------------
    def log_line_scores(self, query: str, n: int = 200, files: list[str] | None = None) -> list[tuple[str, int, float]]:
        sc = self.ix.line_bm25.scores(query)
        # exact entity presence boost (IDs / IPs / CIDR prefixes) on single lines
        if n <= 0 or not sc.any():
            return []
        idx = np.argpartition(-sc, min(n, len(sc) - 1))[: n * 3]
        idx = idx[np.argsort(-sc[idx])]
        out = []
        for i in idx:
            if sc[i] <= 0:
                break
            f, ln = self.ix.line_meta[i]
            if files and f not in files:
                continue
            out.append((f, ln, float(sc[i])))
            if len(out) >= n:
                break
        return out

    def log_line_windows(self, query: str, mask: np.ndarray, n: int, min_top: float = 8.0, rel: float = 0.5) -> list[int]:
        """Windows containing the best individual log lines. Only used when the query has a strong
        line-level match (rare tokens like IDs, error codes, bucket names), otherwise it adds noise."""
        scored = self.log_line_scores(query, n * 3)
        if not scored or scored[0][2] < min_top:
            return []
        cut = scored[0][2] * rel
        out, seen = [], set()
        for f, ln, sc in scored:
            if sc < cut:
                break
            ci = self.ix.by_id.get(self.ix.window_id(f, ln))
            if ci is None or not mask[ci] or ci in seen:
                continue
            seen.add(ci)
            out.append(ci)
            if len(out) >= n:
                break
        return out
