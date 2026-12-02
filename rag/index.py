"""Build / persist / load the hybrid index (BM25 sparse + dense vectors + entity map + SQL query DB)."""
from __future__ import annotations

import json
import logging
import pickle
import re
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
from scipy import sparse

from .embeddings import load_embedder, make_embedder
from .loaders import LOG_FILES, Chunk, build_query_db, db_chunks, doc_chunks, email_chunks, log_chunks, read_log_lines, slack_chunks
from .utils import tokenize

log = logging.getLogger(__name__)
_CIT_PREFIX = re.compile(r"\[LOG: [^\]]+\] ")


def index_text(c: dict | Chunk) -> str:
    t = c["text"] if isinstance(c, dict) else c.text
    return _CIT_PREFIX.sub("", t)


# --------------------------------------------------------------------------------------
# BM25 as a pre-weighted sparse matrix: score(q) = W[:, q_terms].sum(1)
# --------------------------------------------------------------------------------------
class BM25:
    def __init__(self, k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.vocab: dict[str, int] = {}
        self.W = None

    def fit(self, docs: list[list[str]]):
        rows, cols, vals = [], [], []
        df = defaultdict(int)
        lens = np.array([len(d) for d in docs], dtype=np.float32)
        avgdl = float(lens.mean()) if len(lens) else 1.0
        for i, toks in enumerate(docs):
            tf = defaultdict(int)
            for t in toks:
                tf[t] += 1
            for t, f in tf.items():
                j = self.vocab.setdefault(t, len(self.vocab))
                df[j] += 1
                rows.append(i)
                cols.append(j)
                vals.append(f)
        N = len(docs)
        idf = np.zeros(len(self.vocab), dtype=np.float32)
        for j, n in df.items():
            idf[j] = np.log(1 + (N - n + 0.5) / (n + 0.5))
        rows = np.array(rows)
        cols = np.array(cols)
        tf = np.array(vals, dtype=np.float32)
        denom = tf + self.k1 * (1 - self.b + self.b * lens[rows] / avgdl)
        w = idf[cols] * tf * (self.k1 + 1) / denom
        self.W = sparse.csc_matrix((w, (rows, cols)), shape=(N, len(self.vocab)), dtype=np.float32)
        return self

    def scores(self, query: str) -> np.ndarray:
        ids = [self.vocab[t] for t in tokenize(query) if t in self.vocab]
        if not ids:
            return np.zeros(self.W.shape[0], dtype=np.float32)
        return np.asarray(self.W[:, ids].sum(axis=1)).ravel()


# --------------------------------------------------------------------------------------
def build_index(settings, progress=print) -> dict:
    t0 = time.time()
    data_dir, index_dir = Path(settings.data_dir), Path(settings.index_dir)
    if not (data_dir / "README.md").exists() and not (data_dir / "database").exists():
        raise FileNotFoundError(f"Dataset not found at {data_dir}. Set DATA_DIR or pass --data.")
    index_dir.mkdir(parents=True, exist_ok=True)

    progress("Loading documents ...")
    docs, catalogue = doc_chunks(data_dir)
    progress(f"  {len(docs)} document chunks from {len(catalogue)} files")
    progress("Loading emails & slack ...")
    emails = email_chunks(data_dir)
    slack = slack_chunks(data_dir)
    progress("Loading logs ...")
    logs = log_chunks(data_dir, settings.log_window)
    progress("Loading database rows ...")
    rows = db_chunks(data_dir)
    chunks: list[Chunk] = docs + emails + slack + logs + rows
    progress(f"Total chunks: {len(chunks)}")

    progress("Building SQL query DB (tables + parsed logs) ...")
    log_stats = build_query_db(data_dir, settings.query_db_path)

    progress("Building BM25 ...")
    bm25 = BM25().fit([tokenize(index_text(c)) for c in chunks])
    with open(index_dir / "bm25.pkl", "wb") as fh:
        pickle.dump(bm25, fh)

    progress("Building line-level BM25 over every log line ...")
    line_meta, line_docs = [], []
    for fname in LOG_FILES:
        for i, ln in enumerate(read_log_lines(data_dir, fname), start=1):
            if fname.endswith(".csv") and i == 1:
                continue
            line_meta.append((fname, i))
            line_docs.append(tokenize(ln))
    line_bm25 = BM25(k1=1.2, b=0.5).fit(line_docs)
    with open(index_dir / "bm25_lines.pkl", "wb") as fh:
        pickle.dump({"bm25": line_bm25, "meta": line_meta}, fh)

    progress(f"Embedding with backend={settings.embed_backend} model={settings.embed_model} ...")
    emb = make_embedder(settings.embed_backend, settings.embed_model, settings.embed_batch_size)
    texts = [index_text(c)[:2000] for c in chunks]
    vecs = emb.encode_docs(texts).astype(np.float32)
    np.save(index_dir / "dense.npy", vecs)
    emb.save(index_dir)
    progress(f"  dense matrix {vecs.shape} via {emb.backend}:{emb.model_name}")

    ent = defaultdict(list)
    for i, c in enumerate(chunks):
        for e in c.entities:
            ent[e].append(i)

    with open(index_dir / "chunks.jsonl", "w", encoding="utf-8") as fh:
        for c in chunks:
            fh.write(json.dumps(c.to_dict(), ensure_ascii=False) + "\n")
    (index_dir / "entities.json").write_text(json.dumps(ent), encoding="utf-8")
    (index_dir / "catalogue.json").write_text(json.dumps(catalogue, ensure_ascii=False), encoding="utf-8")

    counts = defaultdict(int)
    for c in chunks:
        counts[c.source_type] += 1
    manifest = {
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "data_dir": str(data_dir),
        "embed_backend": emb.backend,
        "embed_model": emb.model_name,
        "dims": int(vecs.shape[1]),
        "n_chunks": len(chunks),
        "chunks_by_source": dict(counts),
        "log_lines_in_sql": log_stats,
        "n_entities": len(ent),
        "log_window": settings.log_window,
        "seconds": round(time.time() - t0, 1),
    }
    (index_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    progress(f"Done in {manifest['seconds']}s")
    return manifest


class Index:
    """Loaded, query-ready index."""

    def __init__(self, settings):
        self.settings = settings
        d = Path(settings.index_dir)
        if not (d / "manifest.json").exists():
            raise FileNotFoundError(f"No index at {d}. Run `python ingest.py` first.")
        self.manifest = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
        self.chunks: list[dict] = [json.loads(l) for l in (d / "chunks.jsonl").read_text(encoding="utf-8").splitlines()]
        with open(d / "bm25.pkl", "rb") as fh:
            self.bm25: BM25 = pickle.load(fh)
        self.dense = np.load(d / "dense.npy")
        self.entities: dict[str, list[int]] = json.loads((d / "entities.json").read_text(encoding="utf-8"))
        self.catalogue: dict = json.loads((d / "catalogue.json").read_text(encoding="utf-8"))
        self.embedder = load_embedder(self.manifest, d, settings.embed_batch_size)
        with open(d / "bm25_lines.pkl", "rb") as fh:
            lb = pickle.load(fh)
        self.line_bm25: BM25 = lb["bm25"]
        self.line_meta: list[tuple[str, int]] = [tuple(x) for x in lb["meta"]]
        self.aliases = self._load_aliases()
        self.by_id = {c["id"]: i for i, c in enumerate(self.chunks)}
        self.source_mask = {}
        st = np.array([c["source_type"] for c in self.chunks])
        for s in set(st):
            self.source_mask[s] = st == s

    # ------------------------------------------------------------------
    def _load_aliases(self) -> list[tuple[re.Pattern, str]]:
        """Creator handles, employee names, agency & project names -> IDs, so 'PixelQueen' or
        'Priya Sharma' in a question triggers the exact-ID retrieval path."""
        import sqlite3

        out = []
        con = sqlite3.connect(f"file:{self.settings.query_db_path}?mode=ro", uri=True)
        for sql in ("select handle, creator_id from creators", "select name, emp_id from employees",
                    "select name, agency_id from agencies", "select name, project_id from projects"):
            for name, eid in con.execute(sql):
                if name and len(name) >= 4:
                    out.append((re.compile(r"(?<![\w-])" + re.escape(name.lower()) + r"(?![\w-])"), eid))
        con.close()
        return out

    def window_id(self, fname: str, line_no: int) -> str:
        w = self.manifest.get("log_window", 6)
        start = 2 if fname.endswith(".csv") else 1
        first = ((line_no - start) // w) * w + start
        return f"log::{fname}::{first}"

    def query_entities(self, query: str) -> list[str]:
        from .utils import extract_entities

        ents = extract_entities(query)
        q = query.lower()
        for rx, eid in self.aliases:
            if rx.search(q) and eid not in ents:
                ents.append(eid)
        return ents
