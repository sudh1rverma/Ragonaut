"""LLM providers with native tool calling.

Internal message format (provider-neutral):
  {"role": "user", "content": str}
  {"role": "assistant", "content": str, "tool_calls": [{"id", "name", "args"}]}
  {"role": "tool", "tool_call_id": str, "name": str, "content": str}
"""
from __future__ import annotations

import json
import os
import re
import uuid


class LLMError(RuntimeError):
    pass


class BaseLLM:
    provider = "base"

    def __init__(self, model: str, temperature: float = 0.0, max_tokens: int = 4096):
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens

    def complete(self, system: str, messages: list[dict], tools: list[dict] | None = None) -> dict:
        raise NotImplementedError


# ------------------------------------------------------------------------------------------
class AnthropicLLM(BaseLLM):
    provider = "anthropic"

    def __init__(self, model, temperature=0.0, max_tokens=4096, api_key=None):
        super().__init__(model, temperature, max_tokens)
        import anthropic

        key = api_key or os.getenv("ANTHROPIC_API_KEY")
        if not key:
            raise LLMError("ANTHROPIC_API_KEY is not set (put it in .env or the environment, or switch LLM_PROVIDER).")
        self.client = anthropic.Anthropic(api_key=key, max_retries=4, timeout=180)

    @staticmethod
    def _convert(messages):
        out = []
        for m in messages:
            if m["role"] == "user":
                out.append({"role": "user", "content": m["content"]})
            elif m["role"] == "assistant":
                blocks = []
                if m.get("content"):
                    blocks.append({"type": "text", "text": m["content"]})
                for tc in m.get("tool_calls") or []:
                    blocks.append({"type": "tool_use", "id": tc["id"], "name": tc["name"], "input": tc["args"]})
                out.append({"role": "assistant", "content": blocks or [{"type": "text", "text": "(no content)"}]})
            elif m["role"] == "tool":
                block = {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"]}
                if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                    out[-1]["content"].append(block)
                else:
                    out.append({"role": "user", "content": [block]})
        return out

    def complete(self, system, messages, tools=None):
        kwargs = dict(model=self.model, max_tokens=self.max_tokens, temperature=self.temperature,
                      system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                      messages=self._convert(messages))
        if tools:
            t = [dict(x) for x in tools]
            t[-1] = {**t[-1], "cache_control": {"type": "ephemeral"}}
            kwargs["tools"] = t
        try:
            r = self.client.messages.create(**kwargs)
        except Exception as ex:
            if "temperature" in str(ex).lower():  # some models reject sampling params -> retry without
                kwargs.pop("temperature", None)
                try:
                    r = self.client.messages.create(**kwargs)
                except Exception as ex2:
                    raise LLMError(f"Anthropic API error: {ex2}") from ex2
            else:
                raise LLMError(f"Anthropic API error: {ex}") from ex
        text = "".join(b.text for b in r.content if b.type == "text")
        calls = [{"id": b.id, "name": b.name, "args": b.input or {}} for b in r.content if b.type == "tool_use"]
        u = r.usage
        usage = {"input_tokens": getattr(u, "input_tokens", 0) or 0, "output_tokens": getattr(u, "output_tokens", 0) or 0,
                 "cache_read": getattr(u, "cache_read_input_tokens", 0) or 0}
        return {"text": text, "tool_calls": calls, "usage": usage, "stop_reason": r.stop_reason}


# ------------------------------------------------------------------------------------------
class OpenAICompatLLM(BaseLLM):
    """OpenAI, Ollama (http://localhost:11434/v1), vLLM, LM Studio, Groq, Together, OpenRouter ..."""

    provider = "openai"

    def __init__(self, model, temperature=0.0, max_tokens=4096, base_url=None, api_key=None):
        super().__init__(model, temperature, max_tokens)
        from openai import OpenAI

        self.client = OpenAI(base_url=base_url or None, api_key=(api_key or "not-needed").strip(), max_retries=4, timeout=300)
        # Optional comma-separated backup models tried when the main one is overloaded (429 / 5xx), e.g.
        # LLM_FALLBACK_MODELS=gemini-x-flash,gemini-y-flash-lite
        self.fallbacks = [m.strip() for m in os.getenv("LLM_FALLBACK_MODELS", "").split(",") if m.strip()]

    @staticmethod
    def _tools(tools):
        return [{"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["input_schema"]}}
                for t in tools]

    @staticmethod
    def _convert(system, messages):
        out = [{"role": "system", "content": system}]
        for m in messages:
            if m["role"] == "assistant":
                d = {"role": "assistant", "content": m.get("content") or ""}
                if m.get("tool_calls"):
                    d["tool_calls"] = []
                    for tc in m["tool_calls"]:
                        call = {"id": tc["id"], "type": "function",
                                "function": {"name": tc["name"], "arguments": json.dumps(tc["args"])}}
                        if tc.get("extra_content"):  # e.g. Gemini 3 thought signatures must be echoed back
                            call["extra_content"] = tc["extra_content"]
                        d["tool_calls"].append(call)
                out.append(d)
            elif m["role"] == "tool":
                out.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]})
            else:
                out.append({"role": "user", "content": m["content"]})
        return out

    def complete(self, system, messages, tools=None):
        kwargs = dict(temperature=self.temperature, max_tokens=self.max_tokens, messages=self._convert(system, messages))
        if tools:
            kwargs["tools"] = self._tools(tools)
        errors = []
        r = None
        for model in [self.model] + [m for m in self.fallbacks if m != self.model]:
            try:
                r = self.client.chat.completions.create(model=model, **kwargs)
                break
            except Exception as ex:
                status = getattr(ex, "status_code", None)
                errors.append(f"{model}: {ex}")
                overloaded = status in (429, 500, 502, 503, 504) or type(ex).__name__ in ("APIConnectionError", "APITimeoutError")
                if not overloaded:
                    break
        if r is None:
            hint = ""
            if any("503" in e or "429" in e for e in errors):
                hint = (" — the provider is overloaded or rate-limiting. Wait a minute, try another model, "
                        "or set LLM_FALLBACK_MODELS in .env.")
            raise LLMError("OpenAI-compatible API error: " + " | ".join(errors) + hint)
        msg = r.choices[0].message
        calls = []
        for tc in msg.tool_calls or []:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                m = re.search(r"\{.*\}", tc.function.arguments or "", re.S)
                args = json.loads(m.group(0)) if m else {}
            call = {"id": tc.id or f"call_{uuid.uuid4().hex[:8]}", "name": tc.function.name, "args": args}
            extra = (getattr(tc, "model_extra", None) or {}).get("extra_content")
            if extra:
                call["extra_content"] = extra
            calls.append(call)
        u = r.usage
        usage = {"input_tokens": getattr(u, "prompt_tokens", 0) or 0, "output_tokens": getattr(u, "completion_tokens", 0) or 0}
        return {"text": msg.content or "", "tool_calls": calls, "usage": usage, "stop_reason": r.choices[0].finish_reason}


def make_llm(settings, provider=None, model=None) -> BaseLLM:
    provider = (provider or settings.llm_provider).lower()
    model = model or settings.llm_model
    if provider == "anthropic":
        return AnthropicLLM(model, settings.llm_temperature, settings.llm_max_tokens)
    if provider in ("openai", "ollama", "openai-compatible"):
        return OpenAICompatLLM(model, settings.llm_temperature, settings.llm_max_tokens,
                               base_url=settings.openai_base_url, api_key=settings.openai_api_key)
    raise LLMError(f"Unknown LLM_PROVIDER '{provider}' (use anthropic | openai)")
