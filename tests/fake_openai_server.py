"""A tiny OpenAI-compatible chat server that scripts tool calls, used to test the OpenAI provider path,
the batch CLI and the UI end-to-end without a real model.

    python tests/fake_openai_server.py 8765
    LLM_PROVIDER=openai OPENAI_BASE_URL=http://127.0.0.1:8765/v1 LLM_MODEL=fake python answer_batch.py ...
"""
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

FINAL = ("**Answer:** PAY-8801 (net INR 4,20,000) was paid to CR-208 (AetherStream) on 2026-10-05T10:00:00Z while its KYC was "
         "PENDING, approved by EMP-040 (Priya Sharma) — a breach of the VERIFIED-KYC rule [SQL: payouts:PAY-8801] [SQL: creators:CR-208].\n\n"
         "**Evidence:**\n"
         "- PAY-8801 PAID, net 420000, approved_by EMP-040 [SQL: payouts:PAY-8801]\n"
         "- CR-208 kyc_status = PENDING [SQL: creators:CR-208]\n"
         "- Policy: every creator receiving funds must hold kyc_status = 'VERIFIED' [DOC: MWI_Creator_Monetization_Policy_v4.pdf#p2]\n"
         "- Partnerships requested the exception [EMAIL: EM-0013]; Finance confirmed release [EMAIL: EM-0014]\n"
         "- Slack noticed KYC still PENDING [SLACK: SL-0197]\n")


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        msgs = body["messages"]
        n_tool = sum(1 for m in msgs if m["role"] == "tool")
        for m in msgs:  # like Gemini 3: reject a returned tool call whose signature was dropped
            for tc in m.get("tool_calls") or []:
                if tc["id"] == "call_1" and (tc.get("extra_content") or {}).get("google", {}).get("thought_signature") != "SIG123":
                    self.send_response(400); self.end_headers(); self.wfile.write(b"missing thought_signature"); return
        if body.get("tools") and n_tool == 0:
            msg = {"role": "assistant", "content": "Checking the payout and the creator's KYC.", "tool_calls": [
                {"id": "call_1", "type": "function", "extra_content": {"google": {"thought_signature": "SIG123"}}, "function": {"name": "lookup_entity", "arguments": json.dumps({"entity": "CR-208", "max_log_lines": 3})}},
                {"id": "call_2", "type": "function", "function": {"name": "run_sql", "arguments": json.dumps(
                    {"query": "select p.payout_id, c.creator_id, c.kyc_status from payouts p join creators c using(creator_id) where c.kyc_status!='VERIFIED' and p.status='PAID'"})}}]}
        elif body.get("tools") and n_tool == 2:
            msg = {"role": "assistant", "content": "", "tool_calls": [
                {"id": "call_3", "type": "function", "function": {"name": "read_source", "arguments": json.dumps({"refs": ["MWI_Creator_Monetization_Policy_v4.pdf#p2"]})}}]}
        else:
            msg = {"role": "assistant", "content": FINAL}
        out = {"id": "x", "object": "chat.completion", "created": int(time.time()), "model": body.get("model"),
               "choices": [{"index": 0, "message": msg, "finish_reason": "tool_calls" if msg.get("tool_calls") else "stop"}],
               "usage": {"prompt_tokens": 1000, "completion_tokens": 100, "total_tokens": 1100}}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    HTTPServer(("127.0.0.1", int(sys.argv[1]) if len(sys.argv) > 1 else 8765), H).serve_forever()
