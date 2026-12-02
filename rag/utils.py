"""Shared helpers: tokenisation for BM25, entity extraction, time parsing."""
from __future__ import annotations

import re
from datetime import datetime, timezone

# --------------------------------------------------------------------------------------
# Entity patterns. Order matters a little: the more specific ones first.
# --------------------------------------------------------------------------------------
ENTITY_PATTERNS: dict[str, str] = {
    "incident": r"\bINC-\d{4}-\d{3}\b",
    "employee": r"\bEMP-\d{3}\b",
    "creator": r"\bCR-\d{3}\b",
    "viewer": r"\bVWR-\d{3,5}\b",
    "agency": r"\bAG-\d{2}\b",
    "payout": r"\bPAY-\d{3,5}\b",
    "transaction": r"\bTXN-\d{4,6}\b",
    "gateway_ref": r"\bPGW-\d{5,8}\b",
    "override": r"\bOVR-\d{3}\b",
    "project": r"\bPRJ-\d{2}\b",
    "strike": r"\bSTR-\d{3}\b",
    "permission": r"\bPERM-\d{4}\b",
    "email": r"\bEM-\d{4}\b",
    "thread": r"\bTHR-\d{4}\b",
    "slack": r"\bSL-\d{4}\b",
    "slack_user": r"\bU-\d{3}\b",
    "channel": r"\bCH-\d{2}\b",
    "stream_key": r"\bSK-\d{4}\b",
    "stream_channel": r"\bSTRM-\d{3,5}\b",
    "cidr": r"\b(?:\d{1,3}\.){3}\d{1,3}/\d{1,2}\b",
    "ip": r"\b(?:\d{1,3}\.){3}\d{1,3}\b",
    "bucket": r"\bmwi-[a-z0-9]+(?:-[a-z0-9]+){1,6}\b",
    "host": r"\b(?:ingest-bom|vpn-gw|ci-runner|staging-cli|edge-bom|rtc-edge)-\d{1,2}\b",
    "email_addr": r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b",
}
_ENTITY_RE = re.compile("|".join(f"(?P<{k}>{v})" for k, v in ENTITY_PATTERNS.items()), re.IGNORECASE)


def extract_entities(text: str) -> list[str]:
    """Return unique upper-cased IDs / IPs / email addresses found in text (order preserved)."""
    out: list[str] = []
    seen = set()
    for m in _ENTITY_RE.finditer(text or ""):
        kind = m.lastgroup
        val = m.group(0)
        val = val.lower() if kind in ("email_addr", "bucket", "host") else val.upper()
        if val not in seen:
            seen.add(val)
            out.append(val)
    return out


def entity_kind(entity: str) -> str | None:
    for k, v in ENTITY_PATTERNS.items():
        if re.fullmatch(v, entity, re.IGNORECASE):
            return k
    return None


# --------------------------------------------------------------------------------------
# Tokeniser: keeps IDs such as "emp-027", "inc-2026-019" and IPs intact as single tokens,
# and also emits their parts so "027" or "185.220.101" still match.
# --------------------------------------------------------------------------------------
_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[-_.:/@][a-z0-9]+)*")
STOPWORDS = set(
    """a an the and or of to in on for at by with from is are was were be been being this that these those it its
    as into than then there their they them he she his her we our you your i me my not no but if so do does did
    has have had will would can could should may might must shall about over under after before during which who
    whom what when where why how all any each both few more most other some such only own same too very s t just""".split()
)


def tokenize(text: str) -> list[str]:
    text = (text or "").lower()
    toks: list[str] = []
    for m in _TOKEN_RE.finditer(text):
        t = m.group(0)
        if t in STOPWORDS:
            continue
        toks.append(t)
        if re.search(r"[-_.:/@]", t):
            parts = [p for p in re.split(r"[-_.:/@]", t) if p and p not in STOPWORDS]
            toks.extend(parts)
            ipm = re.fullmatch(r"((?:\d{1,3}\.){3}\d{1,3})(?:/\d{1,2})?", t)
            if ipm:  # IP or CIDR -> also /24 and /16 prefixes
                o = ipm.group(1).split(".")
                toks.append(".".join(o[:3]))
                toks.append(".".join(o[:2]))
    return toks


# --------------------------------------------------------------------------------------
# Time helpers (all data is UTC)
# --------------------------------------------------------------------------------------
_TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


def find_timestamp(text: str) -> str | None:
    m = _TS_RE.search(text or "")
    return m.group(0) if m else None


def parse_ts(s: str) -> datetime:
    s = s.strip().replace(" ", "T")
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        s += "T00:00:00+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def truncate(text: str, n: int) -> str:
    text = text or ""
    return text if len(text) <= n else text[: n - 20] + f"... [truncated {len(text) - n + 20} chars]"


def cidr_prefix(cidr: str) -> str | None:
    """'185.220.101.0/24' -> '185.220.101.' (only /8, /16, /24 supported, which covers this dataset)."""
    m = re.fullmatch(r"((?:\d{1,3}\.){3}\d{1,3})/(\d{1,2})", cidr.strip())
    if not m:
        return None
    octets = {8: 1, 16: 2, 24: 3}.get(int(m.group(2)))
    if not octets:
        return None
    return ".".join(m.group(1).split(".")[:octets]) + "."
