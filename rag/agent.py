"""The investigation agent: multi-hop tool loop (or single-pass RAG), then citation verification."""
from __future__ import annotations

import time
from typing import Callable

from .citations import SourceStore, verify_answer
from .index import Index
from .llm import BaseLLM, LLMError, make_llm
from .prompts import FINALIZE_PROMPT, REPAIR_PROMPT, agent_system_prompt, single_pass_system_prompt
from .tools import TOOL_SCHEMAS, Toolbox
from .utils import truncate

Event = Callable[[dict], None]


class RAGSystem:
    """Loads the index once; answer() can then be called many times (UI, batch, eval)."""

    def __init__(self, settings, llm: BaseLLM | None = None):
        self.settings = settings
        self.index = Index(settings)
        self.store = SourceStore(settings.data_dir, self.index.catalogue)
        self.tools = Toolbox(self.index, self.store, settings)
        self._llm = llm

    @property
    def llm(self) -> BaseLLM:
        if self._llm is None:
            self._llm = make_llm(self.settings)
        return self._llm

    def set_llm(self, llm: BaseLLM | None):
        self._llm = llm

    # ------------------------------------------------------------------------------
    def answer(self, question: str, history: list[dict] | None = None, agent_mode: bool | None = None,
               on_event: Event | None = None, top_k: int | None = None, use_reranker: bool | None = None,
               max_steps: int | None = None) -> dict:
        s = self.settings
        agent_mode = s.agent_mode if agent_mode is None else agent_mode
        self.tools.top_k = top_k or s.top_k
        self.tools.use_reranker = s.use_reranker if use_reranker is None else use_reranker
        max_steps = max_steps or s.max_agent_steps
        emit = on_event or (lambda e: None)
        self.tools.reset()
        t0 = time.time()
        trace: list[dict] = []
        usage = {"input_tokens": 0, "output_tokens": 0}

        def log_event(e: dict):
            trace.append(e)
            emit(e)

        def call_llm(system, messages, tools=None):
            r = self.llm.complete(system, messages, tools)
            for k in usage:
                usage[k] += r["usage"].get(k, 0)
            return r

        def run_tool(name, args, call_id=None):
            log_event({"type": "tool_call", "name": name, "args": args, "id": call_id})
            t1 = time.time()
            out = self.tools.execute(name, args)
            log_event({"type": "tool_result", "name": name, "output": out, "seconds": round(time.time() - t1, 2), "id": call_id})
            return out

        try:
            if agent_mode:
                raw = self._agent_loop(question, history, max_steps, call_llm, run_tool, log_event)
            else:
                raw = self._single_pass(question, history, call_llm, run_tool, log_event)
        except LLMError as ex:
            return {"question": question, "answer": f"⚠️ LLM error: {ex}", "raw_answer": "", "citations": [], "invalid": [],
                    "unseen": [], "details": [], "trace": trace, "elapsed": round(time.time() - t0, 1), "usage": usage,
                    "mode": "agent" if agent_mode else "single-pass", "error": str(ex)}

        ver = verify_answer(raw, self.store, self.tools.seen)
        log_event({"type": "verify", "valid": len(ver["citations"]), "invalid": [i["ref"] for i in ver["invalid"]],
                   "unseen": ver["unseen"]})
        return {"question": question, "answer": ver["answer"], "raw_answer": raw, "citations": ver["citations"],
                "invalid": ver["invalid"], "unseen": ver["unseen"], "details": ver["details"], "trace": trace,
                "elapsed": round(time.time() - t0, 1), "usage": usage, "mode": "agent" if agent_mode else "single-pass"}

    # ------------------------------------------------------------------------------
    @staticmethod
    def _history_msgs(history):
        msgs = []
        for h in (history or [])[-6:]:
            if h.get("role") in ("user", "assistant") and h.get("content"):
                msgs.append({"role": h["role"], "content": truncate(h["content"], 3000)})
        return msgs

    def _agent_loop(self, question, history, max_steps, call_llm, run_tool, log_event) -> str:
        system = agent_system_prompt(self.index, self.store, max_steps)
        # Seed with one deterministic hybrid retrieval so even weak models start from evidence.
        seed = run_tool("search_all", {"query": question, "k": self.tools.top_k}, "seed")
        user = (f"QUESTION: {question}\n\nInitial hybrid-retrieval results for orientation (incomplete — investigate further with tools):\n{seed}")
        messages = self._history_msgs(history) + [{"role": "user", "content": user}]

        final = ""
        for step in range(1, max_steps + 1):
            r = call_llm(system, messages, TOOL_SCHEMAS)
            if r["text"]:
                log_event({"type": "llm", "step": step, "text": r["text"], "final": not r["tool_calls"]})
            if not r["tool_calls"]:
                final = r["text"]
                break
            messages.append({"role": "assistant", "content": r["text"], "tool_calls": r["tool_calls"]})
            for tc in r["tool_calls"]:
                out = run_tool(tc["name"], tc["args"], tc["id"])
                messages.append({"role": "tool", "tool_call_id": tc["id"], "name": tc["name"], "content": out})
        else:
            messages.append({"role": "user", "content": FINALIZE_PROMPT})
            r = call_llm(system, messages, None)
            final = r["text"]
            log_event({"type": "llm", "step": max_steps + 1, "text": final, "final": True})

        # One repair round if the answer cites things that do not exist / were never retrieved.
        ver = verify_answer(final, self.store, self.tools.seen)
        problems = [f"- {i['ref']} ({i.get('reason')})" for i in ver["invalid"]] + [f"- {u} (never retrieved)" for u in ver["unseen"]]
        if problems:
            log_event({"type": "repair", "problems": problems})
            messages.append({"role": "assistant", "content": final})
            messages.append({"role": "user", "content": REPAIR_PROMPT.format(problems="\n".join(problems[:30]))})
            for _ in range(3):
                r = call_llm(system, messages, TOOL_SCHEMAS)
                if not r["tool_calls"]:
                    if r["text"].strip():
                        final = r["text"]
                        log_event({"type": "llm", "step": "repair", "text": final, "final": True})
                    break
                messages.append({"role": "assistant", "content": r["text"], "tool_calls": r["tool_calls"]})
                for tc in r["tool_calls"]:
                    out = run_tool(tc["name"], tc["args"], tc["id"])
                    messages.append({"role": "tool", "tool_call_id": tc["id"], "name": tc["name"], "content": out})
        return final

    def _single_pass(self, question, history, call_llm, run_tool, log_event) -> str:
        ctx = [run_tool("search_all", {"query": question, "k": max(self.tools.top_k, 10)}, "ctx-search")]
        for e in self.index.query_entities(question)[:3]:
            ctx.append(run_tool("lookup_entity", {"entity": e, "max_log_lines": 8}, f"ctx-{e}"))
        context = truncate("\n\n=====\n\n".join(ctx), 30000)
        messages = self._history_msgs(history) + [
            {"role": "user", "content": f"RETRIEVED CONTEXT:\n{context}\n\nQUESTION: {question}"}]
        r = call_llm(single_pass_system_prompt(self.index, self.store), messages, None)
        log_event({"type": "llm", "step": 1, "text": r["text"], "final": True})
        return r["text"]
