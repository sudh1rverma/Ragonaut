"""Read-only SQL access to the original tables + parsed log tables."""
from __future__ import annotations

import re
import sqlite3
import time
from functools import lru_cache
from pathlib import Path

from .loaders import TABLE_PK

LOG_TABLE_FILE = {"log_gifting_events": "gifting_events.csv", "log_payment_gateway": "payment_gateway.csv",
                  "log_cloud_acl": "cloud_acl_audit.json"}

_ALLOWED_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}
_RECURSIVE = getattr(sqlite3, "SQLITE_RECURSIVE", None)
if _RECURSIVE is not None:
    _ALLOWED_ACTIONS.add(_RECURSIVE)


def _authorizer(action, arg1, arg2, dbname, source):
    return sqlite3.SQLITE_OK if action in _ALLOWED_ACTIONS else sqlite3.SQLITE_DENY


def _regexp(pattern, value):
    if value is None:
        return 0
    try:
        return 1 if re.search(pattern, str(value)) else 0
    except re.error:
        return 0


class SQLTool:
    def __init__(self, db_path: Path, row_limit: int = 200, timeout_s: float = 10.0):
        self.db_path = Path(db_path)
        self.row_limit = row_limit
        self.timeout_s = timeout_s

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, check_same_thread=False)
        con.execute("PRAGMA query_only = ON")
        con.create_function("REGEXP", 2, _regexp, deterministic=True)
        con.set_authorizer(_authorizer)
        return con

    def run(self, query: str) -> dict:
        q = (query or "").strip().rstrip(";").strip()
        if not q:
            return {"error": "empty query"}
        if not re.match(r"^(select|with)\b", q, re.IGNORECASE):
            return {"error": "Only read-only SELECT / WITH queries are allowed."}
        if ";" in re.sub(r"'[^']*'", "", q):
            return {"error": "Only a single statement is allowed."}
        con = self._connect()
        deadline = time.time() + self.timeout_s
        con.set_progress_handler(lambda: 1 if time.time() > deadline else 0, 10_000)
        try:
            cur = con.execute(q)
            cols = [d[0] for d in cur.description] if cur.description else []
            rows = cur.fetchmany(self.row_limit + 1)
        except sqlite3.Error as ex:
            return {"error": f"{type(ex).__name__}: {ex}"}
        finally:
            con.close()
        truncated = len(rows) > self.row_limit
        rows = rows[: self.row_limit]
        cites = self._row_citations(q, cols, rows)
        return {"columns": cols, "rows": [list(r) for r in rows], "row_count": len(rows), "truncated": truncated,
                "citations": cites}

    # ------------------------------------------------------------------
    @staticmethod
    def _tables_in(q: str) -> list[str]:
        names = re.findall(r"\b(?:from|join)\s+([A-Za-z_][\w]*)", q, re.IGNORECASE)
        return [n for n in names if n in TABLE_PK or n in LOG_TABLE_FILE or n == "log_lines"]

    def _row_citations(self, q: str, cols: list[str], rows) -> list[list[str]]:
        tables = self._tables_in(q)
        lc = [c.lower() for c in cols]
        out = []
        for r in rows:
            cs = []
            vals = dict(zip(lc, r))
            if "file" in vals and "line_no" in vals and vals["file"] and vals["line_no"]:
                cs.append(f"[LOG: {vals['file']}:{vals['line_no']}]")
            elif "line_no" in vals and vals["line_no"] is not None:
                logt = [t for t in tables if t in LOG_TABLE_FILE]
                if len(set(logt)) == 1:
                    cs.append(f"[LOG: {LOG_TABLE_FILE[logt[0]]}:{vals['line_no']}]")
            for t in dict.fromkeys(tables):
                pk = TABLE_PK.get(t)
                if pk and pk in vals and vals[pk] is not None:
                    # ambiguous when two referenced tables share the pk name (creators/channel_status)
                    owners = [x for x in dict.fromkeys(tables) if TABLE_PK.get(x) == pk]
                    if len(owners) == 1 or t == owners[0]:
                        cs.append(f"[SQL: {t}:{vals[pk]}]")
            out.append(cs)
        return out

    @staticmethod
    def format(result: dict, max_chars: int = 9000) -> str:
        if "error" in result:
            return f"SQL ERROR: {result['error']}"
        cols = result["columns"]
        lines = [" | ".join(cols + (["cite"] if any(result["citations"]) else []))]
        for r, c in zip(result["rows"], result["citations"]):
            cells = ["NULL" if v is None else str(v) for v in r]
            if any(result["citations"]):
                cells.append(" ".join(c))
            lines.append(" | ".join(cells))
        txt = "\n".join(lines)
        if len(txt) > max_chars:
            txt = txt[:max_chars] + "\n... [output truncated; add filters / LIMIT / aggregation]"
        meta = f"rows={result['row_count']}{' (TRUNCATED at row limit)' if result['truncated'] else ''}"
        return f"{meta}\n{txt}"


@lru_cache(maxsize=4)
def schema_description(db_path: str) -> str:
    """Compact schema with row counts and example values, for the system prompt."""
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    out = []
    tables = [r[0] for r in con.execute("select name from sqlite_master where type='table' order by name")]
    for t in tables:
        n = con.execute(f"select count(*) from {t}").fetchone()[0]
        cols = con.execute(f"pragma table_info({t})").fetchall()
        parts = []
        for c in cols:
            name, ctype = c[1], c[2]
            desc = f"{name} {ctype}"
            if t != "log_lines" or name in ("file", "level", "event", "status"):
                try:
                    distinct = con.execute(f"select count(distinct {name}) from {t}").fetchone()[0]
                    if 0 < distinct <= 12 and ctype.upper() == "TEXT":
                        vals = [str(v[0]) for v in con.execute(f"select distinct {name} from {t} where {name} is not null limit 12")]
                        desc += " {" + ", ".join(vals) + "}"
                except sqlite3.Error:
                    pass
            parts.append(desc)
        pk = TABLE_PK.get(t)
        note = ""
        if pk:
            note = f"  -- cite as [SQL: {t}:<{pk}>]"
        elif t in LOG_TABLE_FILE:
            note = f"  -- rows are lines of logs/{LOG_TABLE_FILE[t]}; cite as [LOG: {LOG_TABLE_FILE[t]}:<line_no>]"
        elif t == "log_lines":
            note = "  -- every line of every log file (best-effort parsed fields); cite as [LOG: <file>:<line_no>]"
        out.append(f"- {t} ({n} rows): " + ", ".join(parts) + note)
    con.close()
    return "\n".join(out)
