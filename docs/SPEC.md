# BolKhata SPEC (matches the code in src/bolkhata)

## 1. Roles
- salesman (`sm1`, `sm2`): speaks to the model; may start, edit, confirm, undo, cancel.
- owner (`owner1`): only role that can decide approvals, through `/approve` or `POST /api/approvals/{id}`.
- model: acts only through the tools in section 5.

## 2. State machine
States: CAPTURE, CLARIFY, VALIDATE, RESOLVE_EXCEPTION, AWAIT_APPROVAL, CONFIRM, EXECUTE, VERIFY, COMPLETE, REJECTED, EXPIRED, RETRY_SAFE, UNDONE, DISCARDED.
Allowed transitions are the `ALLOWED` table in `workflow.py`; anything else raises `PolicyError`.
Main path: CAPTURE, VALIDATE, (RESOLVE_EXCEPTION, AWAIT_APPROVAL)*, CONFIRM, EXECUTE, VERIFY, COMPLETE. Timeout path: EXECUTE, RETRY_SAFE, VERIFY, COMPLETE. Undo: COMPLETE to UNDONE.
Editing the draft or shop from CONFIRM or RESOLVE_EXCEPTION returns to CAPTURE and voids resolutions whose `draft_hash` no longer matches. Editing during AWAIT_APPROVAL is refused (cancel first).

## 3. Rules (decision tables, `rules.py`)
Evaluation order: DUPLICATE, STOCK, CREDIT. One failure is resolved at a time; resolving one re-validates.
| Rule | Fails when | Options (only these) | Approval |
|---|---|---|---|
| DUPLICATE | same retailer and identical lines placed within 30 min | ALLOW_SECOND, DISCARD | no |
| STOCK | qty > on_hand - reserved | PARTIAL_FILL (available qty), SUBSTITUTE (same family SKU with enough stock), BACKORDER (order what is available, record the rest) | no |
| CREDIT | outstanding + order total > limit | PARTIAL_ORDER (greedy fit inside headroom), PAY_NOW (collect the over-limit amount), OWNER_EXCEPTION (only if over <= 10% of limit and retailer not overdue) | OWNER_EXCEPTION only |
Policy constants: `rules.POLICY` (cap 10%, duplicate window 30 min, approval TTL 15 min).
Option ids are `RULE.KIND.<8-hex hash of params>`; the model repeats them verbatim; anything else is refused and logged as INVALID_ACTION.

## 4. Data model (`db.py`)
users, retailers (credit_limit, outstanding, overdue, pay_note), skus (price, substitute_of), stock (on_hand, reserved), workflows (state, draft, history, resolutions, version), orders (workflow_id UNIQUE), reservations, ledger (UNIQUE workflow_id+kind: ORDER, COLLECTION, REVERSAL), audit (every state change, tool action, rule failure, approval, invalid action).
`resolutions[]` holds the chosen option per rule, its `draft_hash`, and the approval record (status pending, approved, rejected, expired; decided_by; note; summary shown on the owner card). A rejected record stays as a blocklist for that draft.

## 5. Tool contract (what Gemini sees, `tools.py`)
start_order, set_retailer, add_or_update_line, remove_line, validate_order, choose_option, get_status, confirm_and_execute, undo_order, cancel_order.
Not exposed: decide_approval, pending_approvals. `ToolRunner` counts every refused call as an invalid action.
Confidence signals returned to the model: resolver `score`, `transcript_agrees` (final number in `heard_text` equals qty), `needs_readback`. The Live API gives no per-word confidence, so these are derived signals.

## 6. Execution guarantees
1. Explicit `salesman_confirmed: true` required.
2. Full revalidation right before the write (rules, approvals bound to draft hash, TTL).
3. One DB transaction writes order, reservations, ledger, outstanding; `orders.workflow_id` is UNIQUE.
4. Timeout after commit or before commit both end in RETRY_SAFE; the next call verifies by workflow id before any write. Result: exactly one order.
5. Undo is a compensating transaction (release reservation, reverse ledger, cancel order), idempotent.
Known gap: if stock changes between revalidation and write, the write is refused and the workflow sits in RETRY_SAFE with a WRITE_REFUSED audit row; a retry re-checks from VERIFY. Handle in UI by telling the salesman to re-validate.

## 7. Moving SQLite to Cloud SQL Postgres
- `INTEGER PRIMARY KEY AUTOINCREMENT` becomes `BIGSERIAL PRIMARY KEY`.
- `BEGIN IMMEDIATE` becomes `BEGIN` plus `SELECT ... FOR UPDATE` on the workflow row.
- `sqlite3.Row` access becomes a dict cursor (psycopg `dict_row`).
- `?` placeholders become `%s`.
- Store `draft`, `history`, `resolutions` as JSONB.
- Keep the same tests; run them against a Postgres container before deploying.
If time is short, ship the SQLite file on a Cloud Run volume and label it a prototype store.

## 8. Voice layer (to build)
Gateway holds one Live session per salesman connection, forwards function calls to `ToolRunner`, returns tool responses, forwards input transcripts to the page and to the audit log. Read the current `google-genai` Live API docs for exact session config (input transcription, language, voice activity detection, tool declarations); do not rely on remembered signatures.
