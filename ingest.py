"""Build the search index.

    python ingest.py                              # uses DATA_DIR / INDEX_DIR from .env
    python ingest.py --data path/to/mwi_dataset-main
    python ingest.py --data path/to/mwi_dataset-main.zip   # a zip is extracted next to the index
    python ingest.py --embed-backend tfidf        # fully offline, no model download
"""
from __future__ import annotations

import argparse
import json
import logging
import zipfile
from pathlib import Path

from config import get_settings


def _resolve_data(path: str | None, index_dir: Path) -> Path | None:
    if not path:
        return None
    p = Path(path)
    if p.suffix.lower() == ".zip":
        target = index_dir.parent / "data"
        target.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(p) as z:
            for m in z.namelist():  # refuse path traversal
                if m.startswith("/") or ".." in Path(m).parts:
                    raise ValueError(f"unsafe path in zip: {m}")
            z.extractall(target)
        cands = [d for d in target.iterdir() if d.is_dir() and (d / "database").exists()]
        if not cands:
            raise FileNotFoundError("zip did not contain a dataset folder with database/")
        return cands[0]
    return p


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", help="dataset folder (or .zip)")
    ap.add_argument("--index", help="index output folder")
    ap.add_argument("--embed-backend", choices=["auto", "sentence-transformers", "fastembed", "tfidf"])
    ap.add_argument("--embed-model")
    args = ap.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    s = get_settings(index_dir=Path(args.index) if args.index else None,
                     embed_backend=args.embed_backend, embed_model=args.embed_model)
    d = _resolve_data(args.data, Path(s.index_dir))
    if d:
        s.data_dir = d

    from rag.index import build_index

    manifest = build_index(s)
    print("\n=== Index statistics ===")
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
