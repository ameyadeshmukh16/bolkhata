# Live benchmark (step 7): small sample, read the limits

Run: `python bench/run_live.py 10` against the deployed Cloud Run service (us-central1, gemini-live-2.5-flash-native-audio, google-genai 3.7.0).
Speech: Gemini TTS (gemini-2.5-flash-tts, voice Kore, mr-IN) in Devanagari. Utterances are one-shot, orders were not confirmed.

| Measure | Result (n=10) |
|---|---|
| Shop + item + qty correct | 7/10 (no correction 3/5, with spoken correction 4/5) |
| Wrong value captured | 0 |
| Safe stop (asked a question or could not resolve) | 3 |
| Invalid actions refused by server | 2 (validate_order on an empty draft); none executed |
| Orders written | 0 (not confirmed in this run) |
| First audio after end of speech | median 1.2 s, p95 1.6 s |
| Tool execution (server) | median 3.4 ms, max 8.3 ms |
| Tokens reported by the API, all 10 sessions | 9,051 (audio tokens not itemised) |

Failures seen: #1 the model heard the item as "Aata Patta"; #3 it invented a catalogue item ("Amul Masti Dahi") that does not exist, and the resolver returned not_found; #6 the shop name was heard wrongly and the model asked to confirm.

Limits: synthetic speech, not real salesman audio; Devanagari text is easier than real code-mixed speech (the romanised version was read badly by TTS and scored 0/2 in a dry run, a test artifact); n=10; latency is from the same region as the server and not from a phone; execution (confirm, timeout, undo) is covered by tests and bench/tool_scenarios.py, not by this run.
