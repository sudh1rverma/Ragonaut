"""Streamlit UI. Run with `streamlit run app.py`."""
from __future__ import annotations

import json
import re
from pathlib import Path
from threading import Lock
from uuid import uuid4

import streamlit as st

from config import get_settings

TITLE = "RAGnaut Assistant"
CITE_RE = re.compile(r"\[(?:DOC|SQL|LOG|EMAIL|SLACK)\s*:[^\[\]]+\]")

st.set_page_config(page_title=TITLE, page_icon="🔎", layout="wide")
st.markdown(
    """
<style>
[data-testid="stToolbar"], [data-testid="stAppDeployButton"], #MainMenu {
    display: none;
}
.block-container {padding-top: 1.6rem; max-width: 1200px;}
.cite-chip {
    display: inline-block;
    font: 0.78rem ui-monospace, Menlo, monospace;
    padding: 1px 7px;
    margin: 1px 2px;
    border: 1px solid rgba(49, 130, 206, 0.35);
    border-radius: 6px;
    background: rgba(49, 130, 206, 0.12);
}
.small-muted {color: #718096; font-size: 0.82rem;}
</style>
""",
    unsafe_allow_html=True,
)


@st.cache_resource(show_spinner="Loading index …")
def load_system(index_stamp: str):
    from rag.agent import RAGSystem

    # The cached agent mutates its tool state during each answer.
    return RAGSystem(get_settings()), Lock()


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


def render_result(rag, res: dict):
    st.markdown(chipify(res["answer"]), unsafe_allow_html=True)

    if res.get("invalid"):
        refs = ", ".join(item["ref"] for item in res["invalid"])
        st.caption(f"Removed invalid citations: {refs}")
    if res.get("unseen"):
        st.caption("Citations outside the retrieved evidence: " + ", ".join(res["unseen"]))

    details = {}
    for d in res.get("details", []):
        details.setdefault(d["normalized"], d)
    if details:
        with st.expander(f"Sources ({len(details)})"):
            tabs_by_kind: dict[str, list] = {}
            for d in details.values():
                tabs_by_kind.setdefault(d["kind"], []).append(d)
            tabs = st.tabs([f"{kind} ({len(items)})" for kind, items in tabs_by_kind.items()])
            for tab, items in zip(tabs, tabs_by_kind.values()):
                with tab:
                    for d in items:
                        st.markdown(f"**{d['normalized']}**")
                        source_view(rag, d)


def new_chat():
    state = st.session_state
    if not state.chats.get(state.active_chat):
        state.chats.pop(state.active_chat, None)
    state.active_chat = uuid4().hex
    state.chats[state.active_chat] = []


def clear_chat():
    st.session_state.chats[st.session_state.active_chat].clear()


def open_chat(chat_id: str):
    state = st.session_state
    if not state.chats[state.active_chat]:
        state.chats.pop(state.active_chat)
    state.active_chat = chat_id


state = st.session_state
if "chats" not in state:
    state.active_chat = uuid4().hex
    state.chats = {state.active_chat: state.pop("chat", [])}

chat = state.chats[state.active_chat]
with st.sidebar:
    st.title(TITLE)
    st.button("New chat", on_click=new_chat, use_container_width=True)
    st.button("Clear chat", on_click=clear_chat, disabled=not chat, use_container_width=True)
    st.subheader("Chat history")
    for chat_id, messages in reversed(list(state.chats.items())):
        if messages:
            title = " ".join(messages[0]["content"].split())
            label = title if len(title) <= 50 else title[:49] + "…"
            st.button(
                label,
                key=f"chat-{chat_id}",
                on_click=open_chat,
                args=(chat_id,),
                disabled=chat_id == state.active_chat,
                help=title,
                use_container_width=True,
            )

st.title(TITLE)

manifest = get_settings().index_dir / "manifest.json"
if not manifest.exists():
    st.warning("The search index is missing. Run `python3 ingest.py` in the project folder.")
    st.stop()

try:
    stamp = json.loads(manifest.read_text())["built_at"]
    rag, answer_lock = load_system(stamp)
except Exception as ex:
    st.error(f"Could not load the index: {ex}")
    st.stop()

for message in chat:
    with st.chat_message(message["role"]):
        if message["role"] == "user":
            st.markdown(message["content"])
        else:
            render_result(rag, message["result"])

question = st.chat_input("Ask anything")
if question and question.strip():
    question = question.strip()
    history = [{"role": message["role"], "content": message["content"]} for message in chat]
    with st.chat_message("user"):
        st.markdown(question)
    with st.chat_message("assistant"):
        with st.spinner("Investigating…"):
            try:
                with answer_lock:
                    result = rag.answer(question, history=history)
            except Exception as ex:
                st.error(f"Could not answer: {ex}")
                st.stop()
    chat.extend([
        {"role": "user", "content": question},
        {"role": "assistant", "content": result["answer"], "result": result},
    ])
    st.rerun()
