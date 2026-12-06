# CLAUDE.md: BolKhata

Voice-driven transaction co-pilot for FMCG distributors (Build with Google Gemini, Theme 2). Solo build, tight window.

## Commands
- Tests: `python -m pytest -q` (must stay green; run before and after every change)
- Benchmark (deterministic layer): `python bench/make_utterances.py && python bench/run_bench.py`
- API: `BOLKHATA_DB=bolkhata.db uvicorn bolkhata.api:app --reload` then `/console`, `/approve`
- Install: `pip install -e ".[dev]"` (add `".[live]"` for google-genai and ADK)

## Architecture rules (do not break)
1. The model handles conversation. Rules decide business outcomes. The owner decides exceptions.
2. Only `src/bolkhata/rules.py` decides credit, stock, duplicate. No business thresholds in prompts or in the gateway.
3. The model may only call tools listed in `tools.TOOLS`. Never add an approval tool there.
4. Option ids come from the rules engine. The model repeats them verbatim.
5. The gateway injects `salesman_id` server-side. Never trust the model for identity.
6. Every write is revalidated immediately before execution and is idempotent per workflow id.
7. State lives in the database, never in process memory (resume after restart must keep working).

## Conventions
- Python 3.11+, type-light, small functions, SQL in plain strings. Keep the schema Postgres-compatible (see docs/SPEC.md section 7).
- Add a test for every bug you fix. Add an adversarial test for every new tool.
- Money is integer rupees. Quantity is an integer number of selling units.
- No em dashes in docs or comments. Plain direct language.
- Do not edit `seed.py` data in ways that make demo numbers change (Sai Kirana limit 50,000, outstanding 41,000, biscuit 1,800) without updating the demo script.

## Honest reporting
Say what was run and what was not. Never claim a Gemini behaviour you did not observe. Log model ID, region, SDK version in BUILD_LESSONS.md.
