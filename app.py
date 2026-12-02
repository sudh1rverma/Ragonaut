"""Streamlit UI for the MWI RAG investigator.

    streamlit run app.py
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from config import get_settings  # noqa: E402

st.set_page_config(page_title="MWI Investigator · RAG-Quest 2026", page_icon="🔎", layout="wide")

st.markdown(
    """
<style>
.block-container {padding-top: 1.6rem; max-width: 1200px;}
.cite-chip {display:inline-block; font-family: ui-monospace, Menlo, monospace; font-size: 0.78rem; padding: 1px 7px;
            margin: 1px 2px; border-radius: 6px; background: rgba(49,130,206,0.12); color: #2b6cb0; border: 1px solid rgba(49,130,206,0.35);}
.cite-bad {background: rgba(229,62,62,0.10); color:#c53030; border-color: rgba(229,62,62,0.35);}
.small-muted {color: #718096; font-size: 0.82rem;}
.src-title {font-weight: 600;}
</style>
""",
    unsafe_allow_html=True,
)

EXAMPLES = [
    "Which payout was released to a creator whose KYC was not VERIFIED, who approved it, and does that violate the monetization policy?",
    "How many gifting events came from the 185.220.101.0/24 IP block, to which creators, and what total INR value?",
    "Was the user notification for INC-2026-019 sent within the required window? Compute the delay.",
    "Who cleared the payout hold via fraud override OVR-104, and what did Slack and email say about it afterwards?",
    "Which employees had the prod-sec-admin permission and when was it revoked?",
]

CITE_RE = re.compile(r"\[(?:DOC|SQL|LOG|EMAIL|SLACK)\s*:[^\[\]]+\]")


# ------------------------------------------------------------------------------------------------
@st.cache_resource(show_spinner="Loading index …")
def load_system(index_stamp: str):
    from rag.agent import RAGSystem

    return RAGSystem(get_settings())


def index_stamp() -> str:
    m = Path(get_settings().index_dir) / "manifest.json"
    return json.loads(m.read_text())["built_at"] if m.exists() else ""


@st.cache_resource(show_spinner=False)
def get_llm(provider: str, model: str, base_url: str, api_key: str, temperature: float, max_tokens: int):
    from rag.llm import AnthropicLLM, OpenAICompatLLM

    if provider == "anthropic":
        return AnthropicLLM(model, temperature, max_tokens, api_key=api_key or None)
    return OpenAICompatLLM(model, temperature, max_tokens, base_url=base_url, api_key=api_key or os.getenv("OPENAI_API_KEY") or "ollama")


def chipify(md: str) -> str:
    return CITE_RE.sub(lambda m: f"<span class='cite-chip'>{m.group(0)[1:-1]}</span>", md)


def source_view(rag, d: dict):
    """Render the exact underlying source text for one verified citation."""
    norm = d["normalized"]
    if d["kind"] == "LOG" and d.get("lines"):
        f = norm[6:].split(":")[0].strip()
        a, b = d["lines"]
        lines = rag.store.logs[f]
        lo, hi = max(1, a - 2), min(len(lines), b + 2)
        block = "\n".join(("▶ " if a <= i <= b else "  ") + f"{i:>5}: {lines[i - 1]}" for i in range(lo, hi + 1))
        st.code(block, language="text")
    elif d["kind"] == "SQL":
        st.code(d.get("text", ""), language="json")
    else:
        st.markdown(f"<div class='small-muted'>{d.get('title', '')}</div>", unsafe_allow_html=True)
        st.text(d.get("text", "")[:6000])


def render_result(rag, res: dict, key: str):
    st.markdown(chipify(res["answer"]), unsafe_allow_html=True)
    meta = f"{res['mode']} · {res['elapsed']}s · {len(res['citations'])} verified citations"
    u = res.get("usage") or {}
    if u.get("input_tokens"):
        meta += f" · tokens in/out {u['input_tokens']:,}/{u['output_tokens']:,}"
    st.markdown(f"<div class='small-muted'>{meta}</div>", unsafe_allow_html=True)

    if res.get("invalid"):
        bad = " ".join(f"<span class='cite-chip cite-bad'>{i['ref']} — {i.get('reason')}</span>" for i in res["invalid"])
        st.markdown(f"⚠️ Removed invalid citations: {bad}", unsafe_allow_html=True)
    if res.get("unseen"):
        st.caption("ℹ️ Valid but never retrieved by a tool during this run (double-check): " + ", ".join(res["unseen"]))

    details = {}
    for d in res.get("details", []):
        details.setdefault(d["normalized"], d)
    if details:
        with st.expander(f"📎 Sources ({len(details)}) — click to see the exact text", expanded=False):
            tabs_by_kind: dict[str, list] = {}
            for d in details.values():
                tabs_by_kind.setdefault(d["kind"], []).append(d)
            tabs = st.tabs([f"{k} ({len(v)})" for k, v in tabs_by_kind.items()])
            for tab, (kind, items) in zip(tabs, tabs_by_kind.items()):
                with tab:
                    for d in items:
                        with st.expander(d["normalized"], expanded=len(details) <= 3):
                            source_view(rag, d)

    trace = res.get("trace") or []
    if trace:
        with st.expander(f"🔎 Reasoning / retrieval trace ({sum(1 for t in trace if t['type'] == 'tool_call')} tool calls)"):
            for i, t in enumerate(trace):
                if t["type"] == "tool_call":
                    st.markdown(f"**🛠 {t['name']}**")
                    st.code(json.dumps(t["args"], ensure_ascii=False, indent=1), language="json")
                elif t["type"] == "tool_result":
                    st.caption(f"↳ result of {t['name']} ({t['seconds']}s)")
                    st.code(t["output"][:4000] + ("\n…" if len(t["output"]) > 4000 else ""), language="text")
                elif t["type"] == "llm" and not t.get("final"):
                    st.markdown(f"💭 *{t['text'][:1500]}*")
                elif t["type"] == "repair":
                    st.warning("Citation repair round:\n" + "\n".join(t["problems"]))
                elif t["type"] == "verify":
                    st.info(f"Verifier: {t['valid']} valid · invalid {t['invalid'] or 'none'} · unseen {t['unseen'] or 'none'}")
        st.download_button("⬇️ Download result JSON", json.dumps({k: v for k, v in res.items() if k != "details"}, indent=2, ensure_ascii=False),
                           file_name="answer.json", mime="application/json", key=f"dl-{key}")


# ------------------------------------------------------------------------------------------------
settings = get_settings()

with st.sidebar:
    st.title("🔎 MWI Investigator")
    st.caption("RAG-Quest 2026 · hybrid retrieval + SQL + multi-hop agent")

    st.subheader("LLM")
    provider = st.selectbox("Provider", ["anthropic", "openai"], index=0 if settings.llm_provider == "anthropic" else 1,
                            help="'openai' = any OpenAI-compatible endpoint (OpenAI, Ollama, vLLM, LM Studio, Groq…)")
    default_model = settings.llm_model if provider == settings.llm_provider else ("claude-sonnet-5-5" if provider == "anthropic" else "qwen2.5:14b")
    model = st.text_input("Model", default_model)
    base_url = settings.openai_base_url
    if provider == "openai":
        base_url = st.text_input("Base URL", settings.openai_base_url)
    api_key = st.text_input("API key (optional, overrides .env)", type="password", value="")

    st.subheader("Retrieval")
    agent_mode = st.toggle("Agent mode (multi-hop tools)", value=settings.agent_mode,
                           help="Off = single-pass RAG (one retrieval + one LLM call). Use off for local models without tool calling.")
    max_steps = st.slider("Max agent steps", 2, 15, settings.max_agent_steps, disabled=not agent_mode)
    top_k = st.slider("Top-k per search", 3, 20, settings.top_k)
    use_reranker = st.toggle("Cross-encoder reranker", value=settings.use_reranker)

    st.subheader("Index")
    stamp = index_stamp()
    if stamp:
        man = json.loads((Path(settings.index_dir) / "manifest.json").read_text())
        st.caption(f"Built {man['built_at']} · {man['n_chunks']:,} chunks · embeddings: `{man['embed_backend']}:{man['embed_model']}`")
        st.caption(" · ".join(f"{k} {v:,}" for k, v in man["chunks_by_source"].items()))
    else:
        st.warning("No index yet — click **Re-run ingestion**.")
    if st.button("🔄 Re-run ingestion", use_container_width=True):
        with st.spinner("Building index (documents, logs, emails, Slack, DB, embeddings)…"):
            p = subprocess.run([sys.executable, str(ROOT / "ingest.py")], cwd=ROOT, capture_output=True, text=True)
        if p.returncode == 0:
            st.success("Index rebuilt.")
            load_system.clear()
            time.sleep(0.5)
            st.rerun()
        else:
            st.error("Ingestion failed")
            st.code((p.stdout + "\n" + p.stderr)[-4000:])

    if st.button("🧹 Clear conversation", use_container_width=True):
        st.session_state.pop("chat", None)
        st.rerun()

# ------------------------------------------------------------------------------------------------
st.markdown("## Media Wave Interactive — Investigation Assistant")
st.markdown("<div class='small-muted'>Every claim is cited as [DOC] · [SQL] · [LOG] · [EMAIL] · [SLACK] and verified against the raw data.</div>",
            unsafe_allow_html=True)

if not stamp:
    st.stop()

try:
    rag = load_system(stamp)
except Exception as ex:
    st.error(f"Could not load the index: {ex}")
    st.stop()

if "chat" not in st.session_state:
    st.session_state.chat = []

if not st.session_state.chat:
    st.markdown("**Try an example:**")
    cols = st.columns(len(EXAMPLES))
    for c, q in zip(cols, EXAMPLES):
        if c.button(q[:70] + "…", key=f"ex-{hash(q)}", help=q, use_container_width=True):
            st.session_state.pending = q
            st.rerun()

for i, msg in enumerate(st.session_state.chat):
    with st.chat_message(msg["role"], avatar="🧑‍💼" if msg["role"] == "user" else "🔎"):
        if msg["role"] == "user":
            st.markdown(msg["content"])
        else:
            render_result(rag, msg["result"], key=str(i))

question = st.chat_input("Ask an investigation question (IDs like CR-208, PAY-8801, INC-2026-019 help)…")
if not question and st.session_state.get("pending"):
    question = st.session_state.pop("pending")

if question:
    st.session_state.chat.append({"role": "user", "content": question})
    with st.chat_message("user", avatar="🧑‍💼"):
        st.markdown(question)
    with st.chat_message("assistant", avatar="🔎"):
        try:
            llm = get_llm(provider, model, base_url, api_key, settings.llm_temperature, settings.llm_max_tokens)
            rag.set_llm(llm)
        except Exception as ex:
            st.error(f"LLM not configured: {ex}")
            st.session_state.chat.pop()
            st.stop()

        history = []
        for m in st.session_state.chat[:-1]:
            history.append({"role": m["role"], "content": m["content"] if m["role"] == "user" else m["result"]["answer"]})

        status = st.status("Investigating…", expanded=True)

        def on_event(e):
            if e["type"] == "tool_call":
                arg = json.dumps(e["args"], ensure_ascii=False)
                status.write(f"🛠 `{e['name']}` {arg[:160]}")
            elif e["type"] == "llm" and not e.get("final") and e.get("text"):
                status.write(f"💭 {e['text'][:220]}")
            elif e["type"] == "repair":
                status.write("🧾 Repairing citations…")
            elif e["type"] == "verify":
                status.write(f"✅ Verified {e['valid']} citations")

        try:
            res = rag.answer(question, history=history, agent_mode=agent_mode, on_event=on_event, top_k=top_k,
                             use_reranker=use_reranker, max_steps=max_steps)
        except Exception as ex:  # keep the UI alive
            status.update(label="Failed", state="error")
            st.error(f"{type(ex).__name__}: {ex}")
            st.session_state.chat.pop()
            st.stop()
        status.update(label=f"Done in {res['elapsed']}s", state="error" if res.get("error") else "complete", expanded=False)
        render_result(rag, res, key=str(len(st.session_state.chat)))
        st.session_state.chat.append({"role": "assistant", "content": res["answer"], "result": res})
