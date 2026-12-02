"""Source loaders. Each loader turns raw dataset files into `Chunk`s that carry an exact,
competition-format citation, plus the raw material the citation verifier / UI needs."""
from __future__ import annotations

import csv
import json
import re
import sqlite3
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .utils import extract_entities, find_timestamp

LOG_FILES = [
    "auth_access.log",
    "rtmp_ingest.log",
    "moderation_audit.log",
    "cloud_acl_audit.json",
    "payment_gateway.csv",
    "gifting_events.csv",
]

# primary keys of every SQLite table (all are single-column TEXT PKs)
TABLE_PK = {
    "employees": "emp_id",
    "role_permissions": "perm_id",
    "agencies": "agency_id",
    "creators": "creator_id",
    "channel_status": "creator_id",
    "dmca_strikes": "strike_id",
    "projects": "project_id",
    "transactions": "txn_id",
    "payouts": "payout_id",
    "fraud_overrides": "override_id",
    "incidents": "incident_id",
}


@dataclass
class Chunk:
    id: str
    source_type: str  # doc | email | slack | log | db
    citation: str  # e.g. "[DOC: x.pdf#p2]"  /  "[LOG: auth_access.log:120-125]" for windows
    title: str
    text: str  # what gets indexed / shown to the LLM
    file: str = ""
    locator: str = ""  # page / section / id / line range
    ts: str | None = None
    entities: list[str] = field(default_factory=list)
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


# =====================================================================================
# Documents
# =====================================================================================
_HEADING_NUM = re.compile(r"^\s*(\d+(?:\.\d+)*)\.?\s+(\S.*)$")


def _section_id(heading: str, fallback_idx: int) -> str:
    m = _HEADING_NUM.match(heading.lstrip("#").strip().strip("*`"))
    if m:
        return "s" + m.group(1)
    slug = re.sub(r"[^A-Za-z0-9.]+", "-", heading.lstrip("#").strip()).strip("-")
    return slug[:60] or f"s{fallback_idx}"


def _split_long(text: str, max_chars: int = 1600, overlap: int = 200) -> list[str]:
    """Split on paragraph/line boundaries into pieces of ~max_chars with a little overlap."""
    if len(text) <= max_chars:
        return [text]
    lines = text.split("\n")
    pieces, cur = [], ""
    for ln in lines:
        if len(cur) + len(ln) + 1 > max_chars and cur:
            pieces.append(cur)
            cur = cur[-overlap:] + "\n" + ln
        else:
            cur = (cur + "\n" + ln) if cur else ln
    if cur.strip():
        pieces.append(cur)
    return pieces


def load_pdf(path: Path) -> list[dict]:
    """Return [{'page': n, 'text': ...}] (1-based pages)."""
    import pdfplumber

    pages = []
    with pdfplumber.open(str(path)) as pdf:
        for i, pg in enumerate(pdf.pages, start=1):
            pages.append({"page": i, "text": (pg.extract_text() or "").strip()})
    return pages


def load_docx_sections(path: Path) -> list[dict]:
    """Walk the DOCX body in order (paragraphs AND tables) and cut it into numbered sections."""
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    d = docx.Document(str(path))
    body = d.element.body
    sections: list[dict] = [{"section": "s0", "heading": "Document header", "lines": []}]
    for child in body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            p = Paragraph(child, d)
            txt = p.text.strip()
            if not txt:
                continue
            runs = [r for r in p.runs if r.text.strip()]
            is_bold = bool(runs) and all(r.bold for r in runs)
            if _HEADING_NUM.match(txt) and len(txt) < 120 and (is_bold or p.style.name.lower().startswith("heading")):
                sections.append({"section": _section_id(txt, len(sections)), "heading": txt, "lines": []})
            else:
                prefix = "- " if "List" in p.style.name else ""
                sections[-1]["lines"].append(prefix + txt)
        elif tag == "tbl":
            t = Table(child, d)
            for row in t.rows:
                cells = []
                for c in row.cells:
                    ct = c.text.strip().replace("\n", " ")
                    if not cells or cells[-1] != ct:  # merged cells repeat
                        cells.append(ct)
                sections[-1]["lines"].append(" | ".join(cells))
    out = []
    for s in sections:
        text = "\n".join(s["lines"]).strip()
        if text or s["section"] != "s0":
            full = text if s["section"] == "s0" else (s["heading"] + "\n" + text)
            out.append({"section": s["section"], "heading": s["heading"], "text": full.strip()})
    return out


def load_markdown_sections(path: Path) -> list[dict]:
    sections = [{"section": "s0", "heading": "Document header", "lines": []}]
    in_code = False
    for ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if ln.strip().startswith("```"):
            in_code = not in_code
        if not in_code and re.match(r"^#{1,4}\s+", ln):
            h = ln.lstrip("#").strip()
            if ln.startswith("# ") and len(sections) == 1 and not sections[0]["lines"]:
                sections[0]["heading"] = h  # document title stays in the header section
                sections[0]["lines"].append(h)
                continue
            sections.append({"section": _section_id(h, len(sections)), "heading": h, "lines": [h]})
        else:
            sections[-1]["lines"].append(ln)
    return [
        {"section": s["section"], "heading": s["heading"], "text": "\n".join(s["lines"]).strip()}
        for s in sections
        if "\n".join(s["lines"]).strip()
    ]


_TXT_HEADING = re.compile(r"^(?:\d+(?:\.\d+)*\.?\s+[A-Z].{2,}|RELEASE\s+v\S+.*|[A-Z][A-Z0-9 &/(),.'—-]{10,})$")


def load_text_sections(path: Path) -> list[dict]:
    sections = [{"section": "s0", "heading": "Document header", "lines": []}]
    for ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
        s = ln.strip()
        if s and not set(s) <= set("=-+| ") and _TXT_HEADING.match(s) and len(s) < 110:
            # Only numbered headings at column 0 or RELEASE headings start a section;
            # all-caps lines at top become part of the header.
            if ln[:1].isdigit() or s.startswith("RELEASE") or (len(sections) > 1 and s.isupper() and ln == s):
                sections.append({"section": _section_id(s, len(sections)), "heading": s, "lines": [s]})
                continue
        sections[-1]["lines"].append(ln.rstrip())
    out = []
    for s in sections:
        text = "\n".join(s["lines"]).strip()
        if text:
            out.append({"section": s["section"], "heading": s["heading"], "text": text})
    # de-duplicate section ids inside a file
    seen: dict[str, int] = {}
    for s in out:
        if s["section"] in seen:
            seen[s["section"]] += 1
            s["section"] = f"{s['section']}-{seen[s['section']]}"
        else:
            seen[s["section"]] = 1
    return out


def load_document(path: Path) -> list[dict]:
    """Uniform interface: list of units with 'loc' (p<N> or section id), 'heading', 'text'."""
    ext = path.suffix.lower()
    if ext == ".pdf":
        return [{"loc": f"p{p['page']}", "heading": f"Page {p['page']}", "text": p["text"]} for p in load_pdf(path)]
    if ext == ".docx":
        units = load_docx_sections(path)
    elif ext == ".md":
        units = load_markdown_sections(path)
    else:
        units = load_text_sections(path)
    # make section ids unique
    seen: dict[str, int] = {}
    for u in units:
        sid = u["section"]
        if sid in seen:
            seen[sid] += 1
            u["section"] = f"{sid}-{seen[sid]}"
        else:
            seen[sid] = 1
    return [{"loc": u["section"], "heading": u["heading"], "text": u["text"]} for u in units]


def document_title(units: list[dict], fallback: str) -> str:
    lines = [ln.strip(" #*`") for u in units[:2] for ln in u["text"].splitlines()]
    lines = [ln for ln in lines if len(ln) > 8 and re.search(r"[A-Za-z]{3}", ln) and ln != "Document header"
             and not re.match(r"^(MWI Pvt\. Ltd\. \||Media Wave Interactive Pvt\. Ltd\. \(MWI\) •|MEDIA WAVE INTERACTIVE)", ln)]
    for ln in lines[:4]:  # prefer a mixed-case title line that is not a "Key : value" field
        if re.search(r"[a-z]", ln) and not re.match(r"^[\w ]{2,20}\s*:", ln):
            return ln[:140]
    return lines[0][:140] if lines else fallback


def doc_chunks(data_dir: Path) -> tuple[list[Chunk], dict]:
    """Chunks for documents/ and emails/attachments/. Also returns a catalogue {file: {title, units}}."""
    chunks: list[Chunk] = []
    catalogue: dict[str, dict] = {}
    files = sorted((data_dir / "documents").glob("*")) + sorted((data_dir / "emails" / "attachments").glob("*"))
    email_parent = _attachment_parents(data_dir)
    for f in files:
        if f.suffix.lower() not in {".pdf", ".docx", ".md", ".txt"}:
            continue
        units = load_document(f)
        title = document_title(units, f.stem)
        is_att = f.parent.name == "attachments"
        catalogue[f.name] = {
            "title": title,
            "path": str(f.relative_to(data_dir)),
            "kind": f.suffix.lower().lstrip("."),
            "attachment_of": email_parent.get(f.name),
            "units": {u["loc"]: {"heading": u["heading"], "text": u["text"]} for u in units},
        }
        for u in units:
            if not u["text"].strip():
                continue
            pieces = _split_long(u["text"])
            for j, piece in enumerate(pieces):
                cit = f"[DOC: {f.name}#{u['loc']}]"
                head = f"Document: {f.name} — {title}\nLocation: {u['loc']} ({u['heading']})"
                if is_att and email_parent.get(f.name):
                    head += f"\nAttachment of email {email_parent[f.name]}"
                text = head + "\n\n" + piece
                chunks.append(
                    Chunk(
                        id=f"doc::{f.name}::{u['loc']}::{j}",
                        source_type="doc",
                        citation=cit,
                        title=f"{f.name} {u['loc']}",
                        text=text,
                        file=f.name,
                        locator=u["loc"],
                        ts=find_timestamp(piece),
                        entities=extract_entities(piece),
                        meta={"heading": u["heading"], "doc_title": title, "attachment": is_att},
                    )
                )
    return chunks, catalogue


def _attachment_parents(data_dir: Path) -> dict[str, str]:
    out = {}
    p = data_dir / "emails" / "emails.json"
    if p.exists():
        for e in json.loads(p.read_text(encoding="utf-8")):
            for a in e.get("attachments") or []:
                out.setdefault(a, e["email_id"])
    return out


# =====================================================================================
# Emails & Slack
# =====================================================================================
def load_emails(data_dir: Path) -> list[dict]:
    return json.loads((data_dir / "emails" / "emails.json").read_text(encoding="utf-8"))


def load_slack(data_dir: Path) -> tuple[list[dict], dict, dict]:
    d = data_dir / "slack"
    msgs = json.loads((d / "messages.json").read_text(encoding="utf-8"))
    users = {u["user_id"]: u for u in json.loads((d / "users.json").read_text(encoding="utf-8"))}
    chans = {c["channel_id"]: c for c in json.loads((d / "channels.json").read_text(encoding="utf-8"))}
    return msgs, users, chans


def email_text(e: dict) -> str:
    att = ", ".join(e.get("attachments") or []) or "none"
    return (
        f"Email {e['email_id']} (thread {e['thread_id']})\n"
        f"Date (UTC): {e['timestamp_utc']}\nFrom: {e['sender']}\nTo: {', '.join(e.get('recipients') or [])}\n"
        f"Cc: {', '.join(e.get('cc') or []) or '-'}\nSubject: {e['subject']}\nAttachments: {att}\n\n{e['body']}"
    )


def email_chunks(data_dir: Path) -> list[Chunk]:
    out = []
    for e in load_emails(data_dir):
        txt = email_text(e)
        out.append(
            Chunk(
                id=f"email::{e['email_id']}",
                source_type="email",
                citation=f"[EMAIL: {e['email_id']}]",
                title=e["subject"],
                text=txt,
                locator=e["email_id"],
                ts=e["timestamp_utc"],
                entities=extract_entities(txt),
                meta={"thread_id": e["thread_id"], "sender": e["sender"]},
            )
        )
    return out


def slack_text(m: dict, users: dict, parent: dict | None) -> str:
    u = users.get(m.get("user_id"), {})
    who = f"{u.get('name', m.get('user_id'))} ({m.get('emp_id')}, {u.get('role', '?')})"
    ctx = ""
    if m.get("is_thread_reply") and parent and parent["message_id"] != m["message_id"]:
        ctx = f"\n[In reply to {parent['message_id']}: {parent['text'][:200]}]"
    return f"Slack {m['message_id']} in {m['channel_name']} at {m['timestamp_utc']} by {who}:{ctx}\n{m['text']}"


def slack_chunks(data_dir: Path) -> list[Chunk]:
    msgs, users, _ = load_slack(data_dir)
    roots = {(m["channel_id"], m["thread_ts"]): m for m in msgs if not m.get("is_thread_reply")}
    out = []
    for m in msgs:
        parent = roots.get((m["channel_id"], m["thread_ts"]))
        txt = slack_text(m, users, parent)
        out.append(
            Chunk(
                id=f"slack::{m['message_id']}",
                source_type="slack",
                citation=f"[SLACK: {m['message_id']}]",
                title=f"{m['channel_name']} {m['message_id']}",
                text=txt,
                locator=m["message_id"],
                ts=m["timestamp_utc"],
                entities=extract_entities(txt),
                meta={
                    "channel": m["channel_name"],
                    "thread_root": parent["message_id"] if parent else m["message_id"],
                    "emp_id": m.get("emp_id"),
                },
            )
        )
    return out


# =====================================================================================
# Logs
# =====================================================================================
def read_log_lines(data_dir: Path, fname: str) -> list[str]:
    """Physical file lines, index 0 == line 1."""
    return (data_dir / "logs" / fname).read_text(encoding="utf-8", errors="replace").splitlines()


def log_chunks(data_dir: Path, window: int = 6) -> list[Chunk]:
    out = []
    for fname in LOG_FILES:
        lines = read_log_lines(data_dir, fname)
        header = ""
        start_idx = 0
        if fname.endswith(".csv"):
            header = lines[0]
            start_idx = 1
        for s in range(start_idx, len(lines), window):
            block = lines[s : s + window]
            first, last = s + 1, s + len(block)
            numbered = "\n".join(f"[LOG: {fname}:{first + i}] {ln}" for i, ln in enumerate(block))
            hdr = f"Log file {fname} lines {first}-{last}" + (f" (CSV columns: {header})" if header else "")
            text = hdr + "\n" + numbered
            out.append(
                Chunk(
                    id=f"log::{fname}::{first}",
                    source_type="log",
                    citation=f"[LOG: {fname}:{first}-{last}]",
                    title=f"{fname}:{first}-{last}",
                    text=text,
                    file=fname,
                    locator=f"{first}-{last}",
                    ts=find_timestamp(block[0]) if block else None,
                    entities=extract_entities("\n".join(block)),
                    meta={"first": first, "last": last},
                )
            )
    return out


_KV_RE = re.compile(r"(\w+)=([^\s]+)")


def parse_log_line(fname: str, line: str) -> dict:
    """Best-effort structured fields for the log_lines SQL table."""
    ts = find_timestamp(line)
    rec = {"ts": ts, "level": None, "emp_id": None, "creator_id": None, "ip": None, "event": None, "status": None, "node": None}
    if fname.endswith(".json"):
        try:
            j = json.loads(line)
            rec.update(ts=j.get("timestamp_utc"), ip=j.get("actor_ip"), event=j.get("action"), status=j.get("status"))
        except Exception:
            pass
    elif fname.endswith(".csv"):
        pass
    else:
        m = re.search(r"\[(INFO|WARN|WARNING|ERROR|CRIT|CRITICAL|AUDIT|AUTH|DEBUG|ALERT|FATAL)\]", line)
        if m:
            rec["level"] = m.group(1)
        kv = dict(_KV_RE.findall(line))
        rec["event"] = kv.get("event") or kv.get("action") or kv.get("method")
        rec["status"] = kv.get("status") or kv.get("decision")
        rec["node"] = kv.get("node")
        if not rec["node"]:
            nm = re.match(r"\S+\s+(ingest-[\w-]+|vpn-gw-\d+|[\w-]+-\d+)\s", line)
            rec["node"] = nm.group(1) if nm else None
    ents = extract_entities(line)
    rec["emp_id"] = next((e for e in ents if e.startswith("EMP-")), None)
    rec["creator_id"] = next((e for e in ents if e.startswith("CR-")), None)
    if not rec["ip"]:
        rec["ip"] = next((e for e in ents if re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}", e)), None)
    return rec


def build_query_db(data_dir: Path, out_path: Path) -> dict:
    """Create a SQLite file with every original table + log tables (with physical line numbers)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        out_path.unlink()
    src = sqlite3.connect(f"file:{data_dir / 'database' / 'mwi_enterprise.db'}?mode=ro", uri=True)
    dst = sqlite3.connect(str(out_path))
    src.backup(dst)
    src.close()
    stats = {}
    cur = dst.cursor()

    # generic table of every log line
    cur.execute(
        """CREATE TABLE log_lines (file TEXT, line_no INTEGER, ts TEXT, level TEXT, node TEXT, emp_id TEXT,
           creator_id TEXT, ip TEXT, event TEXT, status TEXT, text TEXT, PRIMARY KEY(file, line_no))"""
    )
    for fname in LOG_FILES:
        lines = read_log_lines(data_dir, fname)
        rows = []
        for i, ln in enumerate(lines, start=1):
            if fname.endswith(".csv") and i == 1:
                continue
            r = parse_log_line(fname, ln)
            rows.append((fname, i, r["ts"], r["level"], r["node"], r["emp_id"], r["creator_id"], r["ip"], r["event"], r["status"], ln))
        cur.executemany("INSERT INTO log_lines VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
        stats[fname] = len(rows)

    # typed CSV tables
    for fname, table in [("gifting_events.csv", "log_gifting_events"), ("payment_gateway.csv", "log_payment_gateway")]:
        with open(data_dir / "logs" / fname, encoding="utf-8", newline="") as fh:
            rdr = csv.reader(fh)
            header = next(rdr)
            cols = ["line_no"] + header
            types = {c: ("REAL" if c.startswith("amount") else "TEXT") for c in header}
            cur.execute(f"CREATE TABLE {table} (line_no INTEGER PRIMARY KEY, " + ", ".join(f"{c} {types[c]}" for c in header) + ")")
            rows = []
            for i, rec in enumerate(rdr, start=2):
                vals = [float(v) if types[c] == "REAL" and v != "" else (v if v != "" else None) for c, v in zip(header, rec)]
                rows.append([i] + vals)
            cur.executemany(f"INSERT INTO {table} VALUES ({','.join('?' * len(cols))})", rows)

    # typed cloud ACL table
    cur.execute(
        """CREATE TABLE log_cloud_acl (line_no INTEGER PRIMARY KEY, timestamp_utc TEXT, actor_ip TEXT, actor TEXT,
           resource TEXT, bucket TEXT, action TEXT, status TEXT, details TEXT)"""
    )
    rows = []
    for i, ln in enumerate(read_log_lines(data_dir, "cloud_acl_audit.json"), start=1):
        try:
            j = json.loads(ln)
        except Exception:
            continue
        det = j.get("details", "")
        am = re.search(r"(?:by|for)\s+([\w.-]+)", det)
        bm = re.match(r"s3://([^/]+)", j.get("resource", ""))
        rows.append((i, j.get("timestamp_utc"), j.get("actor_ip"), am.group(1) if am else None, j.get("resource"),
                     bm.group(1) if bm else None, j.get("action"), j.get("status"), det))
    cur.executemany("INSERT INTO log_cloud_acl VALUES (?,?,?,?,?,?,?,?,?)", rows)

    for idx in ["CREATE INDEX ix_ll_emp ON log_lines(emp_id)", "CREATE INDEX ix_ll_cr ON log_lines(creator_id)",
                "CREATE INDEX ix_ll_ip ON log_lines(ip)", "CREATE INDEX ix_ll_ts ON log_lines(ts)",
                "CREATE INDEX ix_ge_cr ON log_gifting_events(creator_id)", "CREATE INDEX ix_pg_tx ON log_payment_gateway(txn_id)"]:
        cur.execute(idx)
    dst.commit()
    dst.close()
    return stats


# =====================================================================================
# Database rows (as text chunks for semantic search)
# =====================================================================================
def db_chunks(data_dir: Path) -> list[Chunk]:
    con = sqlite3.connect(f"file:{data_dir / 'database' / 'mwi_enterprise.db'}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    names = {r["emp_id"]: r["name"] for r in con.execute("select emp_id, name from employees")}
    handles = {r["creator_id"]: r["handle"] for r in con.execute("select creator_id, handle from creators")}
    agencies = {r["agency_id"]: r["name"] for r in con.execute("select agency_id, name from agencies")}

    def label(col: str, val):
        if val is None:
            return "NULL"
        s = str(val)
        for lookup in (names, handles, agencies):
            if s in lookup and lookup[s] != s:
                return f"{s} ({lookup[s]})"
        return s

    out = []
    for table, pk in TABLE_PK.items():
        for r in con.execute(f"select * from {table}"):
            d = dict(r)
            body = "; ".join(f"{k}={label(k, v)}" for k, v in d.items())
            text = f"Database table {table}, row {d[pk]}: {body}"
            ts = next((v for v in d.values() if isinstance(v, str) and find_timestamp(v)), None)
            out.append(
                Chunk(
                    id=f"db::{table}::{d[pk]}",
                    source_type="db",
                    citation=f"[SQL: {table}:{d[pk]}]",
                    title=f"{table}:{d[pk]}",
                    text=text,
                    file=table,
                    locator=str(d[pk]),
                    ts=ts,
                    entities=extract_entities(" ".join(str(v) for v in d.values() if v is not None)),
                    meta={"row": d},
                )
            )
    con.close()
    return out
