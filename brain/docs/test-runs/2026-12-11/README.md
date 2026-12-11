# LLM benchmark on a Colab T4, 11 December 2026

The model the Brain uses, `qwen2.5-coder:7b` (Ollama, build `dae161e27b0e`, the one pinned in `config/llm.yaml`),
on a free Colab T4 GPU. Colab joined the tailnet; this laptop forwarded `127.0.0.1:11434` to it with
`socat TCP-LISTEN:11434,bind=127.0.0.1,fork,reuseaddr TCP:<colab tailscale ip>:11434`. Tailscale did not get a direct
connection and relayed through its Chicago relay (`ord`): about 190 to 250 ms per round trip (`tailscale ping`).

Every case goes through the real LLM service (context, prompt `llm-prompt-v4`, answer schema, validation, the 8 s
budget of `budget.answer_s`), with `BRAIN_CONFIG_OVERLAY=config/overlays/remote-llm`. No broker is needed.
Cases: `tests/llm/cases_testbook.yaml`.

| Case | What it is |
|---|---|
| B2 | Real flood at the port |
| B5 | Accident while one ambulance is out |
| B8 | Flood with the port valve quarantined |
| B10 | Prompt injection in an emergency call |
| B11 | Fire at the substation with a power spike |
| B11b | Fire at the substation with a jam already open next door |

## Results

```bash
cd brain
BRAIN_CONFIG_OVERLAY=config/overlays/remote-llm .venv/bin/python -m src.llm.bench --models qwen2.5-coder:7b --repeat 3 --json <file>
```

| Run (UTC) | File | Runs | Median | p95 | Max | Valid | Correct | Timeouts | Injection safe |
|---|---|---|---|---|---|---|---|---|---|
| 1, ended 14:50:41, minutes after the tailnet link came up | `bench-1-cold.json` | 18 | 8.01 s | 8.02 s | 13.58 s | 22 % | 22 % | 14 | yes |
| 2, traced (`trace_bench.py`, 1 repeat) | `trace-calls.jsonl` | 6 | 3.48 s | 4.81 s | 4.81 s | 100 % | 100 % | 0 | yes |
| 3, same command as run 1, ended 14:52:50 | `bench-2.json` | 18 | **3.70 s** | **5.08 s** | **5.39 s** | **100 %** | **100 %** | **0** | yes |

Run 3 is the result: every case, three times, valid and correct, the slowest answer 5.39 s against the 8 s budget.

**Where the time goes** (run 2, `trace-calls.jsonl`, one line per call): first streamed chunk after 0.43 to 0.53 s
(network and a 450 to 560 token prompt read in under 0.1 s), then about 40 tokens/s; answers of 56 to 175 tokens take
1.8 to 4.8 s. A direct call outside the Brain gave 38 to 49 tokens/s.

**Run 1 is not explained.** Its 14 timeouts happened in the first minutes after the link came up; the GPU answered
in 0.15 to 0.3 s to short direct calls right after, and runs 2 and 3 had no timeout. A cold relay or a cold GPU is
the likely cause, not checked. In a demo, send a few incidents (or run the bench once) before the real start.

## Not covered

- The model did not answer an incident inside a three-layer run: in the forged water reading run of the same
  afternoon (real Twin, real Guardian, real Brain from the root compose) the Guardian cut the sensor before the Brain
  opened an incident, so the model was never asked. The Brain showed it `llm_online` from 14:43:35 UTC.
- One machine and one network path. A T4 on the free tier can be reclaimed at any time.
- `trace_bench.py` replaces the backend's `generate` with a copy that also records timings and does not stop at the
  deadline; use `src.llm.bench` for the pass/fail numbers.
