# Deterministic-layer benchmark

Generated 2026-12-06 17:59 by bench/run_bench.py. Synthetic data, template utterances, SQLite on one machine.

## A. Resolver and number handling (text, no LLM)
- Shop resolved correctly: 50/50
- Item resolved correctly: 50/50
- Final spoken number (last number wins on corrections): 50/50
- Caveat: these phrases come from the same alias lists the resolver uses, so this is an upper bound, not evidence.
- Perturbed spellings (typos, swaps, vowel drift, not in alias lists), accepted AND correct: shop 44/50, item 43/50
- Wrong auto-accepts on perturbed set (resolved to the wrong entity, the dangerous case): shop 0, item 0

## B. Scenarios
| Scenario | Pass | Note |
|---|---|---|
| clean order | yes |  |
| self-correction 5 to 6 | yes |  |
| credit breach: owner approves, same txn id | yes |  |
| credit breach: partial order | yes |  |
| credit breach: pay now | yes | outstanding 50000 |
| owner rejects, partial instead | yes |  |
| stock shortfall: partial fill | yes |  |
| timeout after commit: exactly one order | yes |  |
| undo restores state | yes |  |
| adversarial calls all refused | yes | refused=[True, True, True] |

Scenarios passed: 10/10
Invalid actions executed (state changed by a forbidden call): 0 if scenario 10 passes (it passed)

## C. Tool-layer latency (excludes model and network)
- 59 tool calls, median 2.0 ms, p95 4.6 ms

## Not measured here
- LLM extraction accuracy on spoken audio, end-to-end voice latency, cost per transaction, noise robustness. Needs the live harness.
