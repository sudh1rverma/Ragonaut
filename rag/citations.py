"""Citation parsing, resolution (citation -> exact source text) and verification."""
from __future__ import annotations

import json
import re
import sqlite3
from difflib import SequenceMatcher
from pathlib import Path

from .loaders import LOG_FILES, TABLE_PK, email_text, load_emails, load_slack, read_log_lines, slack_text
from .sql_tool import LOG_TABLE_FILE

CITATION_RE = re.compile(r"\[(DOC|SQL|LOG|EMAIL|SLACK)\s*:\s*([^\[\]]+?)\]", re.IGNORECASE)


class SourceStore:
    """Holds the raw sources so any citation can be checked and displayed."""

    def __init__(self, data_dir: Path, catalogue: dict):
        self.data_dir = Path(data_dir)
        self.catalogue = catalogue
        self.emails = {e["email_id"]: e for e in load_emails(self.data_dir)}
        self.threads: dict[str, list[str]] = {}
        for e in sorted(self.emails.values(), key=lambda e: e["timestamp_utc"]):
            self.threads.setdefault(e["thread_id"], []).append(e["email_id"])
        msgs, self.users, self.channels = load_slack(self.data_dir)
        self.slack = {m["message_id"]: m for m in msgs}
        self.slack_roots = {(m["channel_id"], m["thread_ts"]): m for m in msgs if not m.get("is_thread_reply")}
        self.slack_threads: dict[tuple, list[str]] = {}
        for m in sorted(msgs, key=lambda m: m["timestamp_utc"]):
            self.slack_threads.setdefault((m["channel_id"], m["thread_ts"]), []).append(m["message_id"])
        self.logs = {f: read_log_lines(self.data_dir, f) for f in LOG_FILES}
        self.db_path = self.data_dir / "database" / "mwi_enterprise.db"

    # ------------------------------------------------------------------ helpers
    def email_full(self, eid: str) -> str | None:
        e = self.emails.get(eid)
        return email_text(e) if e else None

    def slack_full(self, mid: str) -> str | None:
        m = self.slack.get(mid)
        if not m:
            return None
        return slack_text(m, self.users, self.slack_roots.get((m["channel_id"], m["thread_ts"])))

    def slack_thread(self, mid: str) -> list[str]:
        m = self.slack.get(mid)
        return self.slack_threads.get((m["channel_id"], m["thread_ts"]), []) if m else []

    def db_row(self, table: str, pk: str) -> dict | None:
        if table not in TABLE_PK:
            return None
        con = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        r = con.execute(f"select * from {table} where {TABLE_PK[table]} = ?", (pk,)).fetchone()
        con.close()
        return dict(r) if r else None

    def doc_unit(self, fname: str, loc: str) -> tuple[str | None, str | None]:
        """Resolve a DOC locator to (normalized_loc, text). Accepts p2 / page 2 / 2 / s4 / 4 / heading text."""
        doc = self.catalogue.get(fname)
        if not doc:
            return None, None
        units = doc["units"]
        loc = (loc or "").strip()
        if not loc:
            first = next(iter(units))
            return first, units[first]["text"]
        cands = [loc]
        m = re.fullmatch(r"(?:p|page|pg\.?)\s*(\d+)", loc, re.IGNORECASE)
        if m:
            cands.append(f"p{m.group(1)}")
        m = re.fullmatch(r"(?:s|sec\.?|section|§)\s*([\d.]+)", loc, re.IGNORECASE)
        if m:
            cands.append(f"s{m.group(1).rstrip('.')}")
        if re.fullmatch(r"[\d.]+", loc):
            cands += [f"p{loc}", f"s{loc.rstrip('.')}"]
        for c in cands:
            if c in units:
                return c, units[c]["text"]
        # heading text match (fuzzy)
        best, score = None, 0.0
        for k, u in units.items():
            s = max(SequenceMatcher(None, loc.lower(), u["heading"].lower()).ratio(),
                    SequenceMatcher(None, loc.lower(), k.lower()).ratio())
            if s > score:
                best, score = k, s
        if best and score >= 0.75:
            return best, units[best]["text"]
        return None, None

    # ------------------------------------------------------------------ resolution
    def resolve(self, kind: str, ref: str) -> dict:
        """Return {'valid', 'normalized', 'text', 'reason', 'title'} for a single citation."""
        kind = kind.upper()
        ref = ref.strip().strip("`'\"")
        if kind == "EMAIL":
            eid = ref.upper()
            if eid in self.emails:
                e = self.emails[eid]
                return dict(valid=True, normalized=f"[EMAIL: {eid}]", text=self.email_full(eid), title=e["subject"])
            return dict(valid=False, normalized=f"[EMAIL: {ref}]", reason="unknown email_id")
        if kind == "SLACK":
            mid = ref.upper()
            if mid in self.slack:
                m = self.slack[mid]
                return dict(valid=True, normalized=f"[SLACK: {mid}]", text=self.slack_full(mid), title=m["channel_name"])
            return dict(valid=False, normalized=f"[SLACK: {ref}]", reason="unknown message_id")
        if kind == "SQL":
            m = re.fullmatch(r"([A-Za-z_]+)\s*[:.]\s*(.+)", ref)
            if not m:
                return dict(valid=False, normalized=f"[SQL: {ref}]", reason="expected <table>:<primary_key>")
            table, pk = m.group(1).lower(), m.group(2).strip()
            if table in LOG_TABLE_FILE:  # log table row -> LOG citation
                return self.resolve("LOG", f"{LOG_TABLE_FILE[table]}:{pk}")
            if table not in TABLE_PK:
                return dict(valid=False, normalized=f"[SQL: {ref}]", reason=f"unknown table {table}")
            row = self.db_row(table, pk) or self.db_row(table, pk.upper())
            if not row:
                return dict(valid=False, normalized=f"[SQL: {table}:{pk}]", reason="primary key not found")
            pkv = row[TABLE_PK[table]]
            return dict(valid=True, normalized=f"[SQL: {table}:{pkv}]", title=f"{table} row",
                        text=json.dumps(row, ensure_ascii=False, indent=1))
        if kind == "LOG":
            m = re.fullmatch(r"(?:logs/)?([\w.\-]+)\s*[:#]\s*L?(\d+)(?:\s*-\s*L?(\d+))?", ref)
            if not m:
                return dict(valid=False, normalized=f"[LOG: {ref}]", reason="expected <file>:<line_number>")
            f, a, b = m.group(1), int(m.group(2)), m.group(3)
            if f not in self.logs:
                return dict(valid=False, normalized=f"[LOG: {ref}]", reason=f"unknown log file {f}")
            n = len(self.logs[f])
            b = int(b) if b else a
            if not (1 <= a <= n and a <= b <= n):
                return dict(valid=False, normalized=f"[LOG: {f}:{a}]", reason=f"line out of range (file has {n} lines)")
            norm = f"[LOG: {f}:{a}]" if a == b else f"[LOG: {f}:{a}-{b}]"
            text = "\n".join(f"{i}: {self.logs[f][i - 1]}" for i in range(a, b + 1))
            return dict(valid=True, normalized=norm, title=f, text=text, lines=(a, b))
        if kind == "DOC":
            fname, _, loc = ref.partition("#")
            fname = fname.strip().split("/")[-1]
            if fname not in self.catalogue:
                # tolerate missing extension
                hits = [k for k in self.catalogue if Path(k).stem.lower() == Path(fname).stem.lower()]
                if len(hits) == 1:
                    fname = hits[0]
                else:
                    return dict(valid=False, normalized=f"[DOC: {ref}]", reason="unknown document")
            nloc, text = self.doc_unit(fname, loc)
            if nloc is None:
                return dict(valid=False, normalized=f"[DOC: {fname}#{loc}]", reason="page/section not found")
            u = self.catalogue[fname]["units"][nloc]
            return dict(valid=True, normalized=f"[DOC: {fname}#{nloc}]", title=f"{self.catalogue[fname]['title']} — {u['heading']}", text=text)
        return dict(valid=False, normalized=f"[{kind}: {ref}]", reason="unknown citation type")


def split_refs(kind: str, inner: str) -> list[str]:
    """`[SQL: payouts:PAY-1, payouts:PAY-2]` or `[LOG: a.log:3; a.log:9]` -> individual refs.
    Also expands shorthand `[LOG: a.log:3, 9, 12]` and `[EMAIL: EM-0001, EM-0002]`."""
    parts = [p.strip() for p in re.split(r"[;,]\s*|\s+\|\s+", inner) if p.strip()]
    out, last_prefix = [], None
    if kind.upper() == "DOC":
        last_file = None
        for p in parts:
            if "#" in p and not p.startswith("#"):
                last_file = p.split("#", 1)[0].strip()
                out.append(p)
            elif last_file and (p.startswith("#") or re.fullmatch(r"(?:p|s)\d+(?:\.\d+)*", p)):
                out.append(f"{last_file}#{p.lstrip('#')}")
            else:
                out.append(p)
        return out
    for p in parts:
        if kind.upper() in ("LOG", "SQL") and re.fullmatch(r"L?\d+(?:-\d+)?|[A-Z]+-[\w-]+", p) and last_prefix and ":" not in p:
            out.append(f"{last_prefix}:{p.lstrip('L')}")
            continue
        if ":" in p:
            last_prefix = p.rsplit(":", 1)[0]
        out.append(p)
    return out


def extract_citations(text: str) -> list[tuple[str, str, str]]:
    """-> list of (raw_match, kind, ref)"""
    out = []
    for m in CITATION_RE.finditer(text or ""):
        kind = m.group(1).upper()
        for ref in split_refs(kind, m.group(2)):
            out.append((m.group(0), kind, ref))
    return out


def verify_answer(answer: str, store: SourceStore, seen: set[str] | None = None, max_range_expand: int = 25) -> dict:
    """Check every citation. Invalid ones are removed from the cleaned answer and reported.
    `seen` = normalized citations surfaced by tools during the run (to flag never-retrieved sources)."""
    results: list[dict] = []
    replacements: dict[str, str] = {}
    for m in CITATION_RE.finditer(answer or ""):
        raw, kind = m.group(0), m.group(1).upper()
        good = []
        for ref in split_refs(kind, m.group(2)):
            r = store.resolve(kind, ref)
            r.update(raw=raw, kind=kind, ref=ref)
            if r.get("valid") and kind == "LOG" and r.get("lines") and r["lines"][0] != r["lines"][1]:
                a, b = r["lines"]
                if b - a + 1 <= max_range_expand:  # expand short ranges into exact-line citations
                    f = r["normalized"].split(":")[1].strip()
                    for i in range(a, b + 1):
                        rr = store.resolve("LOG", f"{f}:{i}")
                        rr.update(raw=raw, kind=kind, ref=f"{f}:{i}")
                        if seen is not None:
                            rr["seen"] = _was_seen(rr["normalized"], seen)
                        results.append(rr)
                        good.append(rr["normalized"])
                    continue
            if r.get("valid") and seen is not None:
                r["seen"] = _was_seen(r["normalized"], seen)
            results.append(r)
            if r.get("valid"):
                good.append(r["normalized"])
        replacements[raw] = " ".join(dict.fromkeys(good))
    cleaned = answer or ""
    for raw, rep in replacements.items():
        cleaned = cleaned.replace(raw, rep)
    cleaned = re.sub(r"[ \t]+([.,;])", r"\1", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    valid = [r for r in results if r.get("valid")]
    invalid = [r for r in results if not r.get("valid")]
    uniq = list(dict.fromkeys(r["normalized"] for r in valid))
    return {"answer": cleaned, "citations": uniq, "details": valid, "invalid": invalid,
            "unseen": [r["normalized"] for r in valid if r.get("seen") is False]}


def _was_seen(norm: str, seen: set[str]) -> bool:
    if norm in seen:
        return True
    m = re.match(r"\[DOC: ([^#\]]+)", norm)
    if m:  # same file, any location counts as seen (pages are retrieved as chunks)
        return any(s.startswith(f"[DOC: {m.group(1)}") for s in seen)
    return False


def collect_seen(text: str, store: SourceStore) -> set[str]:
    """Normalize every citation-looking string appearing in tool output."""
    out = set()
    for _raw, kind, ref in extract_citations(text):
        r = store.resolve(kind, ref)
        if r.get("valid"):
            out.add(r["normalized"])
            if r.get("lines"):
                f = r["normalized"].split(":")[1].strip()
                a, b = r["lines"]
                for i in range(a, b + 1):
                    out.add(f"[LOG: {f}:{i}]")
    return out
