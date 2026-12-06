# BolKhata

Voice-driven transaction co-pilot for FMCG distributors (Build with Google Gemini, Theme 2: voice-driven agentic workflow automation). Built solo in a 6-hour window by team "Agent Solo".

A field salesman speaks an order in Marathi, Hindi or English. Gemini Live handles the conversation. A deterministic rules engine decides credit, stock and duplicates. When a rule fails, the salesman picks from the options the rules allow, the owner approves on a second phone, and the same transaction resumes and completes exactly once.

**The model handles the conversation. The rules control the business decision. The authorised person controls the exception.**

## What runs
- `/salesman`: phone page. Mic in, voice out, live transcript, draft lines with a "5 changed to 6" marker, state badge, rule card.
- `/approve`: owner card (second device). Approve or Reject. The model has no tool for this.
- `/console`: workflow console with state, rule facts, options and the full audit trail.
- Voice gateway (`src/bolkhata/live_gateway.py`): WebSocket to Gemini Live on Vertex AI, tool calls routed through the same `ToolRunner` the tests use.

## How the guardrails are enforced (in code, with tests)
- The model can only call tools in `tools.TOOLS`. There is no approval tool. Unknown or forbidden tools are refused and logged.
- `salesman_id` and `workflow_id` are injected server side. Any value the model supplies is dropped.
- Options come from `rules.py` with ids; `choose_option` rejects any id the rules did not issue. The model cannot invent a discount or a credit term.
- Every execution revalidates. Approval is bound to the draft hash. A confirm before approval does not execute.
- Writes are idempotent per workflow. After a timeout the retry verifies and finds the order instead of writing again. Undo is a compensating transaction.
- Tool-call and session budgets, a concurrent session cap, a shared access key on the deployed service. No raw audio is stored; transcripts go to the audit trail.

## What was measured (see `bench/RESULTS.md`, `bench/RESULTS_LIVE.md`)
- 44 automated tests pass.
- Tool-level run of the 11 scenarios against the deployed service (`bench/tool_scenarios.py`): 11/11 pass, 0 invariant violations. This plays the model's part with fixed scripts, so it does not test Gemini behaviour.
- Hero flow by voice on a phone (Marathi): credit breach, owner exception, owner approval from a second device, same transaction id resumed, one order written. Verified from the audit trail (TXN-7BEDC7D8).
- Live benchmark, 10 synthetic Marathi utterances: 7/10 captured correctly, 0 wrong values captured, 3 safe stops, 2 invalid calls refused by the server and none executed, median first audio 1.2 s (p95 1.6 s) after end of speech.

## Honest limits
- The live benchmark is small (n=10), uses synthetic Gemini TTS speech in Devanagari (easier than real code-mixed counter speech), and does not confirm orders. Romanised text through TTS was unintelligible, so it was not used.
- The 11 voice scenarios (`docs/SCENARIOS.md`) were not all run by voice. Reliability of the model across many runs is not established. Earlier we saw two intermittent sessions where the model stopped after `start_order`; the cause is unknown.
- The Live input transcript is noisy (mixed scripts, fragments) even when the model understands the audio. We rely on the model's tool arguments and the server resolver, not on the transcript text.
- The model sometimes names a product that is not in the catalogue. The resolver rejects it and nothing is written.
- Storage on the deployed service is ephemeral SQLite in `/tmp` (lost at restart or scale to zero; `/api/reset` reseeds). The schema is kept Postgres-compatible, but Cloud SQL is not set up.
- Built on Gemini Live API on Vertex AI with function calling. The ADK is installed but not used in the gateway. There is no Gemini Enterprise owner agent. Proactive Audio visit mode was not built.
- Auth is a shared access key plus two seeded roles, not user accounts. All data is synthetic (fictional brands and retailers).
- The Live model `gemini-live-2.5-flash-native-audio` retires on 13 December 2026, so the model id is the `LIVE_MODEL` environment variable.
- Cost per transaction is not measured precisely: usage reports about 900 tokens per short session, with audio tokens not itemised.

## Run locally
```
pip install -e ".[dev,live]"
python -m pytest -q
cp .env.example .env   # set GOOGLE_CLOUD_PROJECT; run gcloud auth application-default login
BOLKHATA_DB=bolkhata.db uvicorn bolkhata.api:app --reload   # /salesman /console /approve
python bench/make_utterances.py && python bench/run_bench.py   # deterministic layer
python bench/tool_scenarios.py                                 # 11 scenarios, tool level
```
Voice needs HTTPS for the phone mic, so use the Cloud Run URL or a tunnel.

## Deploy
Cloud Run source deploy with the `Dockerfile`. Environment: `GOOGLE_GENAI_USE_VERTEXAI=true`, `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION=us-central1`, `LIVE_MODEL`, `BOLKHATA_ACCESS_KEY`. The service account needs `roles/aiplatform.user`.

## Layout
`src/bolkhata`: resolver, rules, workflow, tools, api, live_gateway, salesman_page, access. `tests`: unit, HTTP, gateway and access tests. `bench`: utterances, deterministic runner, scenarios, tool-level scenarios, live benchmark. `docs`: SPEC, SYSTEM_PROMPT, SCENARIOS. `spikes`: Live API spike and clients.
