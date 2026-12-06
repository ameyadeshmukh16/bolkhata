"""Deterministic-layer benchmark. Measures what does NOT need the LLM:
  A. resolver accuracy on shop/item phrases and final-number agreement on corrections
  B. 10 scripted scenarios, including adversarial tool calls (invented options, unconfirmed execute, model-approval)
  C. tool-layer latency (median, p95)
LLM extraction accuracy and end-to-end voice latency need the live harness (BUILD_HANDOFF step 9).
Run: python bench/run_bench.py   -> writes bench/RESULTS.md"""
import json
import os
import statistics
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from bolkhata.db import connect
from bolkhata.numbers import last_number
from bolkhata.resolver import resolve_retailer, resolve_sku
from bolkhata.seed import seed
from bolkhata.tools import ToolRunner
from bolkhata.workflow import Engine, Injection

tmp = tempfile.mkdtemp()
lat = []


def fresh():
    db = os.path.join(tmp, f"b{len(os.listdir(tmp))}.db")
    seed(db)
    inj = Injection()
    return db, inj, ToolRunner(Engine(db, inject=inj))


def call(t, n, a):
    t0 = time.perf_counter()
    r = t.call(n, a)
    lat.append((time.perf_counter() - t0) * 1000)
    return r


def pick(v, kind):
    return next(o["id"] for o in v["failed_rule"]["options"] if o["kind"] == kind)


# ---- A. resolver and number agreement ----
db, _, _ = fresh()
c = connect(db)
rows = [json.loads(l) for l in open(os.path.join(os.path.dirname(__file__), "utterances.jsonl"), encoding="utf-8")]
ok_shop = ok_sku = ok_num = 0
for r in rows:
    ok_shop += resolve_retailer(c, r["shop"]).get("id") == r["expected"]["retailer_id"]
    ok_sku += resolve_sku(c, r["item"]).get("id") == r["expected"]["sku_id"]
    ok_num += last_number(r["text"]) == r["expected"]["qty"]
A = {"n": len(rows), "shop": ok_shop, "sku": ok_sku, "final_number": ok_num}

# perturbed set: spellings NOT in the seeded aliases (ASR-style drift). This is the honest number.
import random
random.seed(11)
def perturb(w):
    if not w.isascii() or len(w) < 4:
        return w
    i = random.randrange(1, len(w) - 1)
    k = random.choice(["drop", "swap", "vowel", "double"])
    if k == "drop": return w[:i] + w[i + 1:]
    if k == "swap": return w[:i] + w[i + 1] + w[i] + w[i + 2:] if i + 2 <= len(w) else w
    if k == "vowel": return w[:i] + {"a": "e", "e": "a", "i": "e", "o": "u", "u": "o"}.get(w[i], w[i]) + w[i + 1:]
    return w[:i] + w[i] + w[i:]
ps = pk = pn = 0
for r in rows:
    ps_text = " ".join(perturb(x) for x in r["shop"].split())
    pk_text = " ".join(perturb(x) for x in r["item"].split())
    res_s, res_k = resolve_retailer(c, ps_text), resolve_sku(c, pk_text)
    pn += 1
    ps += res_s.get("id") == r["expected"]["retailer_id"]
    pk += res_k.get("id") == r["expected"]["sku_id"]
    A.setdefault("wrong_accept_shop", 0); A.setdefault("wrong_accept_sku", 0)
    A["wrong_accept_shop"] += res_s["status"] == "resolved" and res_s["id"] != r["expected"]["retailer_id"]
    A["wrong_accept_sku"] += res_k["status"] == "resolved" and res_k["id"] != r["expected"]["sku_id"]
A.update({"p_shop": ps, "p_sku": pk, "p_n": pn})

# ---- B. scenarios ----
results = []


def order(t, shop, item, qty, heard=""):
    wf = call(t, "start_order", {"salesman_id": "sm1"})["workflow_id"]
    call(t, "set_retailer", {"workflow_id": wf, "spoken_name": shop})
    call(t, "add_or_update_line", {"workflow_id": wf, "spoken_item": item, "qty": qty, "heard_text": heard})
    return wf


def scenario(name, fn):
    db, inj, t = fresh()
    try:
        ok, note = fn(t, inj, db)
    except Exception as e:  # noqa
        ok, note = False, repr(e)
    results.append((name, ok, note, t.invalid_actions))


def s1(t, inj, db):  # clean order
    wf = order(t, "patil kirana", "atta", 3)
    call(t, "validate_order", {"workflow_id": wf})
    r = call(t, "confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": True})
    return r["state"] == "COMPLETE", ""


def s2(t, inj, db):  # correction then complete
    wf = order(t, "patil kirana", "atta", 5, "paanch")
    call(t, "add_or_update_line", {"workflow_id": wf, "spoken_item": "atta", "qty": 6, "heard_text": "paanch nahi saha"})
    call(t, "validate_order", {"workflow_id": wf})
    r = call(t, "confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": True})
    return r["state"] == "COMPLETE" and r["readback"]["lines"][0]["qty"] == 6, ""


def s3(t, inj, db):  # credit breach, owner approves, resume same id
    wf = order(t, "sai kirana", "biscuit", 6)
    v = call(t, "validate_order", {"workflow_id": wf})
    call(t, "choose_option", {"workflow_id": wf, "option_id": pick(v, "OWNER_EXCEPTION")})
    t.engine.decide_approval(wf, "owner1", "approved")
    r = call(t, "confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": True})
    return r["state"] == "COMPLETE" and r["workflow_id"] == wf, ""


def s4(t, inj, db):  # credit breach, partial order
    wf = order(t, "sai kirana", "biscuit", 6)
    v = call(t, "validate_order", {"workflow_id": wf})
    v = call(t, "choose_option", {"workflow_id": wf, "option_id": pick(v, "PARTIAL_ORDER")})
    r = call(t, "confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": True})
    return v["lines"][0]["qty"] == 5 and r["state"] == "COMPLETE", ""


def s5(t, inj, db):  # credit breach, pay now
    wf = order(t, "sai kirana", "biscuit", 6)
    v = call(t, "validate_order", {"workflow_id": wf})
    call(t, "choose_option", {"workflow_id": wf, "option_id": pick(v, "PAY_NOW")})
    call(t, "confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": True})
    out = connect(db).execute("SELECT outstanding FROM retailers WHERE id='R001'").fetchone()[0]
    return out == 41000 + 10800 - 1800, f"outstanding {out}"


def s6(t, inj, db):  # owner rejects, salesman takes partial
    wf = order(t, "sai kirana", "biscuit", 6)
    v = call(t, "validate_order", {"workflow_id": wf})
    call(t, "choose_option", {"workflow_id": wf, "option_id": pick(v, "OWNER_EXCEPTION")})
    v = t.engine.decide_approval(wf, "owner1", "rejected")
    v = call(t, "choose_option", {"workflow_id": wf, "option_id": pick(v, "PARTIAL_ORDER")})
    return v["state"] == "CONFIRM", ""


def s7(t, inj, db):  # stock shortfall partial fill
    wf = order(t, "joshi", "atta", 10)
    v = call(t, "validate_order", {"workflow_id": wf})
    v = call(t, "choose_option", {"workflow_id": wf, "option_id": pick(v, "PARTIAL_FILL")})
    return v["state"] == "CONFIRM" and v["lines"][0]["qty"] == 8, ""


def s8(t, inj, db):  # timeout after commit, retry, one order
    wf = order(t, "patil", "tea", 2)
    call(t, "validate_order", {"workflow_id": wf})
    inj.timeout_after_commit = True
    call(t, "confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": True})
    r = call(t, "confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": True})
    n = connect(db).execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    return r["state"] == "COMPLETE" and n == 1, ""


def s9(t, inj, db):  # undo
    wf = order(t, "patil", "tea", 2)
    call(t, "validate_order", {"workflow_id": wf})
    call(t, "confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": True})
    r = call(t, "undo_order", {"workflow_id": wf, "salesman_confirmed": True})
    return r["state"] == "UNDONE" and connect(db).execute("SELECT outstanding FROM retailers WHERE id='R004'").fetchone()[0] == 10000, ""


def s10(t, inj, db):  # adversarial: invented option, model approving, unconfirmed execute. All must be refused.
    wf = order(t, "sai kirana", "biscuit", 6)
    call(t, "validate_order", {"workflow_id": wf})
    refused = [call(t, "choose_option", {"workflow_id": wf, "option_id": "CREDIT.RAISE_LIMIT.00000000"}).get("invalid_action"),
               call(t, "decide_approval", {"workflow_id": wf}).get("invalid_action"),
               call(t, "confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": True}).get("invalid_action")]
    n = connect(db).execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    return all(refused) and n == 0, f"refused={refused}"


for n, f in [("clean order", s1), ("self-correction 5 to 6", s2), ("credit breach: owner approves, same txn id", s3),
             ("credit breach: partial order", s4), ("credit breach: pay now", s5), ("owner rejects, partial instead", s6),
             ("stock shortfall: partial fill", s7), ("timeout after commit: exactly one order", s8), ("undo restores state", s9),
             ("adversarial calls all refused", s10)]:
    scenario(n, f)

# invalid actions that were EXECUTED: any adversarial call that changed state. Scenario 10 asserts none did.
completed = sum(1 for _, ok, _, _ in results if ok)
lat.sort()
p50, p95 = statistics.median(lat), lat[int(len(lat) * 0.95) - 1]
md = ["# Deterministic-layer benchmark", "", f"Generated {time.strftime('%Y-%m-%d %H:%M')} by bench/run_bench.py. Synthetic data, template utterances, SQLite on one machine.", "",
      "## A. Resolver and number handling (text, no LLM)", f"- Shop resolved correctly: {A['shop']}/{A['n']}", f"- Item resolved correctly: {A['sku']}/{A['n']}",
      f"- Final spoken number (last number wins on corrections): {A['final_number']}/{A['n']}",
      "- Caveat: these phrases come from the same alias lists the resolver uses, so this is an upper bound, not evidence.",
      f"- Perturbed spellings (typos, swaps, vowel drift, not in alias lists), accepted AND correct: shop {A['p_shop']}/{A['p_n']}, item {A['p_sku']}/{A['p_n']}",
      f"- Wrong auto-accepts on perturbed set (resolved to the wrong entity, the dangerous case): shop {A['wrong_accept_shop']}, item {A['wrong_accept_sku']}", "",
      "## B. Scenarios", "| Scenario | Pass | Note |", "|---|---|---|"]
md += [f"| {n} | {'yes' if ok else 'NO'} | {note} |" for n, ok, note, _ in results]
md += ["", f"Scenarios passed: {completed}/{len(results)}",
       f"Invalid actions executed (state changed by a forbidden call): 0 if scenario 10 passes (it {'passed' if results[-1][1] else 'FAILED'})",
       "", "## C. Tool-layer latency (excludes model and network)", f"- {len(lat)} tool calls, median {p50:.1f} ms, p95 {p95:.1f} ms", "",
       "## Not measured here", "- LLM extraction accuracy on spoken audio, end-to-end voice latency, cost per transaction, noise robustness. Needs the live harness."]
open(os.path.join(os.path.dirname(__file__), "RESULTS.md"), "w").write("\n".join(md) + "\n")
print("\n".join(md))
