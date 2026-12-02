"""Tools exposed to the agent. Each returns a plain-text observation that already carries
exact, copy-pasteable citations."""
from __future__ import annotations

import ast
import json
import math
import operator
import re
import sqlite3
import time
from datetime import timedelta

from .citations import SourceStore, collect_seen
from .index import Index
from .loaders import LOG_FILES, TABLE_PK
from .retriever import HybridRetriever
from .sql_tool import SQLTool
from .utils import cidr_prefix, entity_kind, extract_entities, parse_ts, truncate

# ======================================================================================
# Tool schemas (Anthropic format; converted for OpenAI-compatible providers in llm.py)
# ======================================================================================
_TIME_PROPS = {
    "start_time": {"type": "string", "description": "Optional inclusive UTC lower bound, e.g. 2026-11-15T00:00:00Z"},
    "end_time": {"type": "string", "description": "Optional inclusive UTC upper bound"},
}
_K = {"k": {"type": "integer", "description": "Number of results (default 8, max 25)"}}


def _search_schema(name, desc, extra=None):
    props = {"query": {"type": "string", "description": "Natural-language or keyword query. Include exact IDs if known."}}
    props.update(_K)
    props.update(extra or {})
    return {"name": name, "description": desc, "input_schema": {"type": "object", "properties": props, "required": ["query"]}}


TOOL_SCHEMAS = [
    _search_schema("search_all", "Hybrid (BM25 + semantic + exact-ID) search over ALL sources: documents, emails, Slack, logs and DB rows. Good first step.", _TIME_PROPS),
    _search_schema("search_documents", "Search company documents (policies, SOPs, runbooks, postmortems, town halls, contracts, specs, email attachments). Returns page/section citations."),
    _search_schema("search_emails", "Search corporate emails (subject, sender, recipients, body).", _TIME_PROPS),
    _search_schema("search_slack", "Search Slack messages (channel, author, text; replies include their thread parent).", _TIME_PROPS),
    _search_schema("search_logs", "Semantic/keyword search over log windows. For exact strings, counts or filters prefer grep_logs or run_sql on log tables.",
                   {**_TIME_PROPS, "files": {"type": "array", "items": {"type": "string", "enum": LOG_FILES}, "description": "Optional subset of log files"}}),
    _search_schema("search_database", "Semantic/keyword search over individual database rows (rendered as text). For exact filters / aggregations use run_sql."),
    {
        "name": "lookup_entity",
        "description": "Everything about one entity: exact DB rows (any table/column), plus every email, Slack message, document section and log line that mentions it. "
                       "Accepts IDs (EMP-027, CR-208, AG-09, PAY-8801, TXN-00250, INC-2026-019, OVR-104, PRJ-05, STR-001, VWR-9035, IPs, emails) or a creator handle / employee name / agency name.",
        "input_schema": {"type": "object", "properties": {
            "entity": {"type": "string"},
            "max_log_lines": {"type": "integer", "description": "Max log lines to list per file (default 15)"}},
            "required": ["entity"]},
    },
    {
        "name": "run_sql",
        "description": "Run ONE read-only SQLite SELECT over the enterprise tables AND the parsed log tables (log_lines, log_gifting_events, log_payment_gateway, log_cloud_acl). "
                       "Use for joins, filters, counts, sums, time windows (timestamps are ISO-8601 UTC strings; compare as strings or with julianday()). "
                       "Always select primary keys / line_no so rows can be cited. REGEXP(pattern, col) is available.",
        "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
    },
    {
        "name": "grep_logs",
        "description": "Exact substring (or regex) scan over raw log files with optional UTC time window. Returns total match counts per file and matching lines with [LOG: file:line] citations.",
        "input_schema": {"type": "object", "properties": {
            "pattern": {"type": "string"},
            "regex": {"type": "boolean", "description": "Treat pattern as a Python regex (default false)"},
            "files": {"type": "array", "items": {"type": "string", "enum": LOG_FILES}},
            "start_time": _TIME_PROPS["start_time"], "end_time": _TIME_PROPS["end_time"],
            "case_sensitive": {"type": "boolean"},
            "max_results": {"type": "integer", "description": "Lines to return (default 40, max 200)"},
            "count_only": {"type": "boolean"}},
            "required": ["pattern"]},
    },
    {
        "name": "read_source",
        "description": "Read the full text behind citations or IDs: '[DOC: file.pdf#p2]', 'file.pdf' (all pages), 'EM-0013', 'THR-0013' (whole email thread), "
                       "'SL-0283' (message + its thread), 'rtmp_ingest.log:7510-7530' (max 80 lines), 'payouts:PAY-8801'. Pass several at once.",
        "input_schema": {"type": "object", "properties": {"refs": {"type": "array", "items": {"type": "string"}}}, "required": ["refs"]},
    },
    {
        "name": "list_documents",
        "description": "List all documents with titles and their page/section locators.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "calculate",
        "description": "Exact arithmetic / date math. Supports + - * / ** % ( ), round, abs, min, max, sum, len, and "
                       "minutes_between(t1,t2), hours_between(t1,t2), days_between(t1,t2), add_minutes(t,m) with ISO UTC strings. "
                       "Example: hours_between('2026-11-12T14:10:00Z','2026-11-12T19:45:00Z')",
        "input_schema": {"type": "object", "properties": {"expression": {"type": "string"}}, "required": ["expression"]},
    },
]

SOURCE_OF_TOOL = {"search_all": None, "search_documents": ["doc"], "search_emails": ["email"], "search_slack": ["slack"],
                  "search_logs": ["log"], "search_database": ["db"]}


# ======================================================================================
# Safe calculator
# ======================================================================================
def _minutes_between(a, b):
    return (parse_ts(b) - parse_ts(a)).total_seconds() / 60


_FUNCS = {
    "round": round, "abs": abs, "min": min, "max": max, "sum": sum, "len": len, "sqrt": math.sqrt,
    "minutes_between": _minutes_between,
    "hours_between": lambda a, b: _minutes_between(a, b) / 60,
    "days_between": lambda a, b: _minutes_between(a, b) / 1440,
    "add_minutes": lambda t, m: (parse_ts(t) + timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ"),
}
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Pow: operator.pow, ast.Mod: operator.mod, ast.FloorDiv: operator.floordiv, ast.USub: operator.neg, ast.UAdd: operator.pos}


def safe_eval(expr: str):
    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float, str)):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            r = _OPS[type(n.op)](ev(n.left), ev(n.right))
            if isinstance(r, (int, float)) and abs(r) > 1e18:
                raise ValueError("number too large")
            return r
        if isinstance(n, ast.UnaryOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.operand))
        if isinstance(n, (ast.List, ast.Tuple)):
            return [ev(e) for e in n.elts]
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FUNCS and not n.keywords:
            return _FUNCS[n.func.id](*[ev(a) for a in n.args])
        raise ValueError(f"unsupported expression element: {type(n).__name__}")

    expr = expr.replace("₹", "").replace(",", "") if not re.search(r"\w\(", expr) else expr.replace("₹", "")
    return ev(ast.parse(expr, mode="eval"))


# ======================================================================================
class Toolbox:
    def __init__(self, index: Index, store: SourceStore, settings):
        self.ix = index
        self.store = store
        self.s = settings
        self.retriever = HybridRetriever(index)
        self.sql = SQLTool(settings.query_db_path, settings.sql_row_limit)
        self.seen: set[str] = set()
        self.use_reranker = settings.use_reranker
        self.top_k = settings.top_k

    def reset(self):
        self.seen = set()

    # --------------------------------------------------------------------------------
    def execute(self, name: str, args: dict) -> str:
        t0 = time.time()
        try:
            fn = getattr(self, f"t_{name}", None)
            if fn is None:
                return f"ERROR: unknown tool {name}"
            out = fn(**(args or {}))
        except TypeError as ex:
            out = f"ERROR: bad arguments for {name}: {ex}"
        except Exception as ex:  # never crash the agent loop
            out = f"ERROR: {type(ex).__name__}: {ex}"
        out = truncate(out, self.s.tool_result_chars)
        try:
            self.seen |= collect_seen(out, self.store)
        except Exception:
            pass
        return out + f"\n(tool time {time.time() - t0:.2f}s)"

    # ---------------------------------------------------------------- search tools
    def _fmt_hits(self, hits: list[dict], per_hit: int = 1400) -> str:
        if not hits:
            return "No results."
        parts = []
        for h in hits:
            head = f"#{h['rank']} {h['citation']} ({h['source_type']}{', ' + h['ts'] if h.get('ts') else ''})"
            parts.append(head + "\n" + truncate(h["text"], per_hit))
        return "\n\n".join(parts)

    def _search(self, tool, query, k=None, start_time=None, end_time=None, files=None):
        k = max(1, min(int(k or self.top_k), 25))
        hits = self.retriever.search(query, sources=SOURCE_OF_TOOL[tool], k=k, use_reranker=self.use_reranker,
                                     start=start_time, end=end_time, files=files)
        self.last_hits = hits
        return self._fmt_hits(hits)

    def t_search_all(self, query, k=None, start_time=None, end_time=None):
        return self._search("search_all", query, k, start_time, end_time)

    def t_search_documents(self, query, k=None):
        return self._search("search_documents", query, k)

    def t_search_emails(self, query, k=None, start_time=None, end_time=None):
        return self._search("search_emails", query, k, start_time, end_time)

    def t_search_slack(self, query, k=None, start_time=None, end_time=None):
        return self._search("search_slack", query, k, start_time, end_time)

    def t_search_logs(self, query, k=None, start_time=None, end_time=None, files=None):
        windows = self._search("search_logs", query, k, start_time, end_time, files)
        fl = [f.split("/")[-1] for f in files] if files else None
        lo = parse_ts(start_time) if start_time else None
        hi = parse_ts(end_time) if end_time else None
        lines = []
        for f, ln, sc in self.retriever.log_line_scores(query, 60, fl):
            text = self.store.logs[f][ln - 1]
            if lo or hi:
                m = re.search(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", text)
                if not m or (lo and parse_ts(m.group(0)) < lo) or (hi and parse_ts(m.group(0)) > hi):
                    continue
            lines.append(f"[LOG: {f}:{ln}] {text}")
            if len(lines) >= 12:
                break
        top = "TOP MATCHING INDIVIDUAL LINES (line-level BM25):\n" + ("\n".join(lines) or "(none)")
        return top + "\n\nMATCHING LOG WINDOWS:\n" + windows

    def t_search_database(self, query, k=None):
        return self._search("search_database", query, k)

    # ---------------------------------------------------------------- SQL
    def t_run_sql(self, query):
        return SQLTool.format(self.sql.run(query), self.s.tool_result_chars - 500)

    # ---------------------------------------------------------------- grep
    def t_grep_logs(self, pattern, regex=False, files=None, start_time=None, end_time=None, case_sensitive=False,
                    max_results=40, count_only=False):
        flags = 0 if case_sensitive else re.IGNORECASE
        rx = re.compile(pattern if regex else re.escape(pattern), flags)
        lo = parse_ts(start_time) if start_time else None
        hi = parse_ts(end_time) if end_time else None
        max_results = max(1, min(int(max_results or 40), 200))
        files = [f.split("/")[-1] for f in (files or LOG_FILES)]
        counts, shown = {}, []
        for f in files:
            lines = self.store.logs.get(f)
            if lines is None:
                continue
            c = 0
            for i, ln in enumerate(lines, start=1):
                if f.endswith(".csv") and i == 1:
                    continue
                if not rx.search(ln):
                    continue
                if lo or hi:
                    m = re.search(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", ln)
                    if not m:
                        continue
                    t = parse_ts(m.group(0))
                    if (lo and t < lo) or (hi and t > hi):
                        continue
                c += 1
                if not count_only and len(shown) < max_results:
                    shown.append(f"[LOG: {f}:{i}] {ln}")
            counts[f] = c
        total = sum(counts.values())
        head = f"Total matches: {total} | per file: " + ", ".join(f"{f}={n}" for f, n in counts.items() if n) if total else "Total matches: 0"
        if count_only or not shown:
            return head
        more = f"\n... {total - len(shown)} more matches not shown (narrow the pattern/time window or use run_sql)" if total > len(shown) else ""
        hdr = ""
        csvs = {f for f in counts if f.endswith(".csv") and counts[f]}
        if csvs:
            hdr = "\nCSV headers: " + " ; ".join(f"{f}: {self.store.logs[f][0]}" for f in sorted(csvs))
        return head + hdr + "\n" + "\n".join(shown) + more

    # ---------------------------------------------------------------- entity lookup
    def _resolve_name(self, name: str) -> list[str]:
        con = sqlite3.connect(f"file:{self.s.query_db_path}?mode=ro", uri=True)
        ids = []
        q = name.strip()
        for sql in ["select creator_id from creators where lower(handle)=lower(?)",
                    "select emp_id from employees where lower(name)=lower(?) or lower(email)=lower(?)",
                    "select agency_id from agencies where lower(name)=lower(?) or lower(contact_email)=lower(?)",
                    "select project_id from projects where lower(name)=lower(?)"]:
            n = sql.count("?")
            ids += [r[0] for r in con.execute(sql, (q,) * n)]
        if not ids:  # partial match
            like = f"%{q.lower()}%"
            for sql in ["select creator_id from creators where lower(handle) like ?",
                        "select emp_id from employees where lower(name) like ?",
                        "select agency_id from agencies where lower(name) like ?"]:
                ids += [r[0] for r in con.execute(sql, (like,))]
        con.close()
        return list(dict.fromkeys(ids))[:5]

    def t_lookup_entity(self, entity, max_log_lines=15):
        ent = entity.strip()
        ents = extract_entities(ent)
        if not ents or len(ents[0]) < len(ent) - 2:
            ids = self._resolve_name(ent)
            if not ids and not ents:
                return f"No entity named '{ent}' found in creators/employees/agencies/projects. Try search_all."
            if ids:
                return "\n\n".join(self.t_lookup_entity(i, max_log_lines) for i in ids[:3])
        e = ents[0]
        kind = entity_kind(e)
        if kind == "cidr":
            return self._lookup_cidr(e, max_log_lines)
        out = [f"=== Entity {e} ({kind}) ==="]

        # 1) exact DB rows, any table / column
        con = sqlite3.connect(f"file:{self.s.query_db_path}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        db_lines = []
        for t, pk in TABLE_PK.items():
            cols = [r[1] for r in con.execute(f"pragma table_info({t})")]
            where = " or ".join(f"{c} = ?" for c in cols)
            rows = con.execute(f"select * from {t} where {where} limit 60", (e,) * len(cols)).fetchall()
            for r in rows:
                d = dict(r)
                db_lines.append(f"[SQL: {t}:{d[pk]}] " + json.dumps(d, ensure_ascii=False))
        con.close()
        out.append(f"-- Database rows ({len(db_lines)}):")
        out += db_lines[:80] if db_lines else ["(none)"]

        # 2) mentions in emails / slack / docs (via entity index)
        idxs = self.ix.entities.get(e, [])
        groups = {"email": [], "slack": [], "doc": []}
        for i in idxs:
            c = self.ix.chunks[i]
            if c["source_type"] in groups:
                groups[c["source_type"]].append(c)
        for st, label in (("email", "Emails"), ("slack", "Slack messages"), ("doc", "Document sections")):
            items = sorted(groups[st], key=lambda c: c.get("ts") or "")
            out.append(f"-- {label} mentioning {e} ({len(items)}):")
            for c in items[:40]:
                snippet = _snippet(c["text"], e, 220)
                extra = f" {c['title'][:90]}" if st == "email" else ""
                out.append(f"{c['citation']} {c.get('ts') or ''}{extra} :: {snippet}")
            if not items:
                out.append("(none)")

        # 3) log lines (word-boundary match)
        rx = re.compile(rf"(?<![\w-]){re.escape(e)}(?![\w-]|\.\d)", re.IGNORECASE)
        out.append(f"-- Log lines mentioning {e}:")
        any_log = False
        for f in LOG_FILES:
            lines = self.store.logs[f]
            hits = [(i, ln) for i, ln in enumerate(lines, start=1) if rx.search(ln)]
            if not hits:
                continue
            any_log = True
            out.append(f"{f}: {len(hits)} lines" + (f" (showing first {max_log_lines}; use grep_logs/run_sql for more)" if len(hits) > max_log_lines else ""))
            out += [f"[LOG: {f}:{i}] {ln}" for i, ln in hits[:max_log_lines]]
        if not any_log:
            out.append("(none)")
        return "\n".join(out)

    def _lookup_cidr(self, cidr: str, max_log_lines: int) -> str:
        pre = cidr_prefix(cidr)
        if not pre:
            return f"Unsupported CIDR {cidr} (use /8, /16 or /24) — try grep_logs with a regex."
        out = [f"=== IP block {cidr} (prefix {pre}*) ==="]
        con = sqlite3.connect(f"file:{self.s.query_db_path}?mode=ro", uri=True)
        emp = con.execute("select emp_id, name, workstation_ip from employees where workstation_ip like ?", (pre + "%",)).fetchall()
        con.close()
        out.append(f"-- Employees with workstation in block ({len(emp)}):")
        out += [f"[SQL: employees:{r[0]}] {r[1]} {r[2]}" for r in emp[:40]] or ["(none)"]
        keys = [k for k in self.ix.entities if k.startswith(pre)]
        for st, label in (("email", "Emails"), ("slack", "Slack messages"), ("doc", "Document sections")):
            items = sorted({self.ix.chunks[i]["citation"] for k in keys for i in self.ix.entities[k] if self.ix.chunks[i]["source_type"] == st})
            out.append(f"-- {label} mentioning the block ({len(items)}): " + (" ".join(items[:30]) or "(none)"))
        rx = re.compile(r"(?<![\d.])" + re.escape(pre) + r"\d{1,3}(?![\d])")
        out.append("-- Log lines from this block:")
        for f in LOG_FILES:
            hits = [(i, ln) for i, ln in enumerate(self.store.logs[f], start=1) if rx.search(ln)]
            if hits:
                out.append(f"{f}: {len(hits)} lines (first {min(len(hits), max_log_lines)} shown; aggregate with run_sql)")
                out += [f"[LOG: {f}:{i}] {ln}" for i, ln in hits[:max_log_lines]]
        return "\n".join(out)

    # ---------------------------------------------------------------- read source
    def t_read_source(self, refs):
        if isinstance(refs, str):
            refs = [refs]
        parts = []
        for ref in refs[:8]:
            parts.append(self._read_one(ref.strip()))
        return "\n\n".join(parts)

    def _read_one(self, ref: str) -> str:
        m = re.fullmatch(r"\[(DOC|SQL|LOG|EMAIL|SLACK)\s*:\s*(.+)\]", ref, re.IGNORECASE)
        if m:
            kind, inner = m.group(1).upper(), m.group(2).strip()
            if kind == "LOG":
                return self._read_one(inner)
            if kind == "SLACK":
                return self._read_one(inner)
            r = self.store.resolve(kind, inner)
            return f"{r['normalized']}\n{r['text']}" if r.get("valid") else f"{ref}: NOT FOUND ({r.get('reason')})"
        u = ref.upper()
        if re.fullmatch(r"THR-\d{4}", u):
            ids = self.store.threads.get(u, [])
            return "\n\n----\n\n".join(f"[EMAIL: {i}]\n{self.store.email_full(i)}" for i in ids) or f"{ref}: thread not found"
        if re.fullmatch(r"EM-\d{4}", u):
            t = self.store.email_full(u)
            return f"[EMAIL: {u}]\n{t}" if t else f"{ref}: not found"
        if re.fullmatch(r"SL-\d{4}", u):
            if u not in self.store.slack:
                return f"{ref}: not found"
            ids = self.store.slack_thread(u)
            body = "\n".join(f"[SLACK: {i}] {self.store.slack_full(i)}" for i in ids)
            return f"Thread containing [SLACK: {u}] ({len(ids)} messages):\n{body}"
        m = re.fullmatch(r"(?:logs/)?([\w.\-]+\.(?:log|csv|json))\s*:\s*(\d+)(?:\s*-\s*(\d+))?", ref)
        if m:
            f, a = m.group(1), int(m.group(2))
            b = int(m.group(3) or a)
            if f not in self.store.logs:
                return f"{ref}: unknown log file"
            a, b = max(1, a), min(len(self.store.logs[f]), b, a + 79)
            hdr = f"(CSV header: {self.store.logs[f][0]})\n" if f.endswith(".csv") else ""
            return hdr + "\n".join(f"[LOG: {f}:{i}] {self.store.logs[f][i - 1]}" for i in range(a, b + 1))
        m = re.fullmatch(r"([a-z_]+)\s*:\s*(\S+)", ref)
        if m and m.group(1) in TABLE_PK:
            r = self.store.resolve("SQL", ref)
            return f"{r['normalized']}\n{r['text']}" if r.get("valid") else f"{ref}: NOT FOUND"
        # document (whole file or file#loc)
        fname, _, loc = ref.partition("#")
        fname = fname.strip().split("/")[-1]
        if fname in self.store.catalogue:
            doc = self.store.catalogue[fname]
            if loc:
                r = self.store.resolve("DOC", ref)
                return f"{r['normalized']}\n{r['text']}" if r.get("valid") else f"{ref}: NOT FOUND ({r.get('reason')})"
            return f"Document {fname} — {doc['title']}\n\n" + "\n\n".join(
                f"[DOC: {fname}#{k}] ({u['heading']})\n{u['text']}" for k, u in doc["units"].items())
        return f"{ref}: could not interpret reference"

    # ---------------------------------------------------------------- misc
    def t_list_documents(self):
        lines = []
        for f, d in self.store.catalogue.items():
            locs = ", ".join(f"{k} ({u['heading'][:40]})" if not k.startswith("p") else k for k, u in d["units"].items())
            att = f" [attachment of {d['attachment_of']}]" if d.get("attachment_of") else ""
            lines.append(f"- {f}{att}: {d['title']}\n    locators: {locs}")
        return "\n".join(lines)

    def t_calculate(self, expression):
        try:
            return f"{expression} = {safe_eval(expression)}"
        except Exception as ex:
            return f"ERROR evaluating {expression!r}: {ex}"


def _snippet(text: str, needle: str, width: int) -> str:
    t = re.sub(r"\s+", " ", text)
    i = t.upper().find(needle.upper())
    if i < 0:
        return t[:width]
    a = max(0, i - width // 2)
    return ("..." if a else "") + t[a: a + width] + ("..." if a + width < len(t) else "")
