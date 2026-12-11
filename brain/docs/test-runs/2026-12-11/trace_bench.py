# Run once on 11 Dec 2026 from brain/, with Ollama reachable on 127.0.0.1:11434:
#   BRAIN_CONFIG_OVERLAY=config/overlays/remote-llm PYTHONPATH=$PWD .venv/bin/python docs/test-runs/2026-12-11/trace_bench.py
# Output: the bench table, then one line per call (trace-calls.jsonl).
"""Run src.llm.bench once, timing each Ollama call: time to the first streamed chunk, chunks, total, budget given."""
import json, sys, time
from src.llm import backends
orig_open = backends.OllamaBackend._open
calls = []
def gen(self, prompt, timeout_s):
    t0 = time.monotonic(); first = None; n = 0; parts = []
    body = {"model": self.model, "messages": [{"role": "system", "content": prompt.system},
            {"role": "user", "content": prompt.user}], "format": prompt.schema, "stream": True,
            "options": self.options, "keep_alive": self.keep_alive}
    with orig_open(self, "/api/chat", body, 60) as r:
        for line in r:
            if not line.strip(): continue
            c = json.loads(line); n += 1
            if first is None: first = time.monotonic() - t0
            parts.append((c.get("message") or {}).get("content") or "")
            if c.get("done"):
                calls.append({"budget_s": round(timeout_s, 2), "first_chunk_s": round(first, 2), "chunks": n,
                              "total_s": round(time.monotonic() - t0, 2), "prompt_tok": c.get("prompt_eval_count"),
                              "prompt_eval_s": round(c.get("prompt_eval_duration", 0) / 1e9, 2),
                              "gen_tok": c.get("eval_count"), "gen_s": round(c.get("eval_duration", 0) / 1e9, 2),
                              "load_s": round(c.get("load_duration", 0) / 1e9, 2)})
                return "".join(parts)
backends.OllamaBackend.generate = gen
from src.llm import bench
sys.argv = ["bench", "--models", "qwen2.5-coder:7b", "--repeat", "1"]
try: bench.main()
finally:
    for c in calls: print(c)
