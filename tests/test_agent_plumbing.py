"""Offline test of the agent loop + citation verification with a scripted (fake) LLM. No API key needed.
Run:  python tests/test_agent_plumbing.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import get_settings  # noqa: E402
from rag.agent import RAGSystem  # noqa: E402
from rag.llm import BaseLLM  # noqa: E402


class ScriptedLLM(BaseLLM):
    provider = "scripted"

    def __init__(self, script):
        super().__init__("scripted")
        self.script = list(script)
        self.calls = []

    def complete(self, system, messages, tools=None):
        self.calls.append({"system_len": len(system), "n_messages": len(messages), "tools": bool(tools)})
        step = self.script.pop(0)
        if isinstance(step, str):
            return {"text": step, "tool_calls": [], "usage": {"input_tokens": 0, "output_tokens": 0}}
        return {"text": "", "tool_calls": [{"id": f"c{i}", "name": n, "args": a} for i, (n, a) in enumerate(step)],
                "usage": {"input_tokens": 0, "output_tokens": 0}}


def main():
    s = get_settings()
    rag = RAGSystem(s)
    final_bad = ("**Answer:** PAY-8801 paid CR-208 while KYC was PENDING [SQL: payouts:PAY-8801] [SQL: creators:CR-208].\n\n"
                 "**Evidence:**\n- KYC must be VERIFIED [DOC: MWI_Creator_Monetization_Policy_v4.pdf#p9]\n- fake [EMAIL: EM-9999]")
    final_good = ("**Answer:** PAY-8801 (net INR 4,20,000) was paid to CR-208 (AetherStream) on 2026-10-05 while KYC was PENDING, "
                  "approved by EMP-040 [SQL: payouts:PAY-8801] [SQL: creators:CR-208].\n\n**Evidence:**\n"
                  "- Policy requires VERIFIED KYC before disbursement [DOC: MWI_Creator_Monetization_Policy_v4.pdf#p2]\n"
                  "- Priya Sharma confirmed the exception release [EMAIL: EM-0014]\n- Slack flagged it [SLACK: SL-0197]")
    script = [
        [("lookup_entity", {"entity": "CR-208", "max_log_lines": 3}),
         ("run_sql", {"query": "select payout_id, creator_id, status, approved_by from payouts where creator_id='CR-208'"})],
        [("search_documents", {"query": "KYC VERIFIED required before payout disbursement", "k": 3})],
        final_bad,  # -> triggers repair round
        [("read_source", {"refs": ["MWI_Creator_Monetization_Policy_v4.pdf#p2"]})],
        final_good,
    ]
    llm = ScriptedLLM(script)
    rag.set_llm(llm)
    events = []
    res = rag.answer("Was the CR-208 payout compliant with KYC policy?", on_event=events.append)
    print("mode:", res["mode"], "| elapsed:", res["elapsed"], "s | LLM calls:", len(llm.calls))
    print("system prompt chars:", llm.calls[0]["system_len"])
    print("trace:", [(e["type"], e.get("name") or e.get("step")) for e in events])
    print("ANSWER:\n" + res["answer"])
    print("citations:", res["citations"])
    print("invalid:", [i["ref"] for i in res["invalid"]], "unseen:", res["unseen"])
    assert not res["invalid"] and not res["unseen"], "repair round should have fixed citations"
    assert any(e["type"] == "repair" for e in events)

    # single-pass mode
    rag.set_llm(ScriptedLLM([final_good]))
    res2 = rag.answer("Was the CR-208 payout compliant with KYC policy?", agent_mode=False)
    print("single-pass citations:", res2["citations"], "unseen:", res2["unseen"])
    print("OK")


if __name__ == "__main__":
    main()
