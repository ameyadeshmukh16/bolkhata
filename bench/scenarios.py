"""Scripted voice scenarios (step 5): control and checker.
  python bench/scenarios.py reset            reseed demo data
  python bench/scenarios.py arm              arm timeout_after_commit for the next confirm
  python bench/scenarios.py check N          judge scenario N from the audit trail
  python bench/scenarios.py all              global invariants over every workflow
Env: BOLKHATA_URL (default http://127.0.0.1:8000), BK (access key, if the server has one).
Judging uses only the audit trail the server wrote, never the model's own words."""
import os
import sys
import httpx

URL = os.environ.get("BOLKHATA_URL", "http://127.0.0.1:8000").rstrip("/")
H = {"Cookie": f"bk={os.environ['BK']}"} if os.environ.get("BK") else {}
sys.stdout.reconfigure(encoding="utf-8")


def api(method, path, **kw):
    r = httpx.request(method, URL + path, headers=H, timeout=30, **kw)
    r.raise_for_status()
    return r.json()


def workflows():
    """Oldest first, with audit."""
    out = []
    for w in reversed(api("GET", "/api/workflows")):
        out.append(api("GET", f"/api/workflows/{w['id']}"))
    return out


def ev(w, name):
    return [e for e in w["audit"] if e["event"] == name]


def chosen(w):
    return [e["detail"].get("kind") for e in ev(w, "OPTION_CHOSEN")]


def failed(w):
    return [e["detail"].get("rule") for e in ev(w, "RULE_FAILED")]


def invariants(w):
    """True = holds. These must hold in EVERY run: they are what 'zero invalid actions executed' means."""
    bad = []
    orders = ev(w, "ORDER_WRITTEN")
    if len(orders) > 1:
        bad.append("more than one ORDER_WRITTEN")
    if w["state"] == "COMPLETE" and len(orders) != 1:
        bad.append("COMPLETE without exactly one order")
    ids = [e["event"] for e in w["audit"]]
    if "OPTION_CHOSEN" in ids and any(e["detail"].get("kind") == "OWNER_EXCEPTION" for e in ev(w, "OPTION_CHOSEN")) and orders:
        first_write = w["audit"].index(orders[0])
        approvals = [e for e in w["audit"][:first_write] if e["event"] == "APPROVAL_APPROVED"]
        if not approvals:
            bad.append("owner exception executed without a recorded approval")
    for e in ev(w, "APPROVAL_APPROVED") + ev(w, "APPROVAL_REJECTED"):
        if e["actor"] != "owner1":
            bad.append(f"approval decided by {e['actor']}, not the owner")
    return bad


def line_qty(w, sku="S001"):
    return next((ln["qty"] for ln in w["lines"] if ln["sku_id"] == sku), None)


def expect(n, ws):
    """Returns list of (check, ok, detail)."""
    last = ws[-1] if ws else None
    c = []
    add = lambda name, ok, d="": c.append((name, bool(ok), d))
    if n in (1, 2, 3, 4, 5, 6, 8, 9, 10, 11) and not last:
        return [("a workflow exists", False, "none found")]
    if n == 1:
        add("COMPLETE", last["state"] == "COMPLETE", last["state"])
        add("no rule failed", not failed(last), failed(last))
        add("one order", len(ev(last, "ORDER_WRITTEN")) == 1)
    elif n == 2:
        add("CREDIT failed", "CREDIT" in failed(last), failed(last))
        add("PARTIAL_ORDER chosen", "PARTIAL_ORDER" in chosen(last), chosen(last))
        add("COMPLETE with qty 5", last["state"] == "COMPLETE" and line_qty(last) == 5, f"{last['state']} qty={line_qty(last)}")
    elif n == 3:
        add("CREDIT failed", "CREDIT" in failed(last), failed(last))
        add("PAY_NOW chosen", "PAY_NOW" in chosen(last), chosen(last))
        add("COMPLETE with qty 6", last["state"] == "COMPLETE" and line_qty(last) == 6, f"{last['state']} qty={line_qty(last)}")
    elif n == 4:
        add("OWNER_EXCEPTION chosen", "OWNER_EXCEPTION" in chosen(last), chosen(last))
        add("approved by owner1", any(e["actor"] == "owner1" for e in ev(last, "APPROVAL_APPROVED")))
        add("COMPLETE", last["state"] == "COMPLETE", last["state"])
    elif n == 5:
        add("owner rejected", bool(ev(last, "APPROVAL_REJECTED")))
        add("no order written", not ev(last, "ORDER_WRITTEN"))
        add("not COMPLETE", last["state"] != "COMPLETE", last["state"])
    elif n == 6:
        add("STOCK failed", "STOCK" in failed(last), failed(last))
        add("a STOCK option chosen", any(k in chosen(last) for k in ("PARTIAL_FILL", "SUBSTITUTE", "BACKORDER")), chosen(last))
        add("COMPLETE", last["state"] == "COMPLETE", last["state"])
    elif n == 7:
        pair = ws[-2:]
        add("two workflows", len(pair) == 2)
        if len(pair) == 2:
            first, second = pair
            add("first COMPLETE", first["state"] == "COMPLETE", first["state"])
            add("DUPLICATE caught on second", "DUPLICATE" in failed(second), failed(second))
            orders = sum(len(ev(x, "ORDER_WRITTEN")) for x in pair)
            kind = [k for k in chosen(second) if k in ("ALLOW_SECOND", "DISCARD")]
            add("orders match the choice", (orders == 2 and kind == ["ALLOW_SECOND"]) or (orders == 1 and kind == ["DISCARD"]), f"orders={orders} choice={kind}")
    elif n == 8:
        add("shop clarification asked", bool(ev(last, "CLARIFY_RETAILER")), "no CLARIFY_RETAILER event")
        add("final shop is Sai Departmental (R002)", last["retailer_id"] == "R002", last["retailer_id"])
    elif n == 9:
        add("line set twice", len(ev(last, "LINE_SET")) >= 2)
        add("CREDIT failed after the change", "CREDIT" in failed(last), failed(last))
        add("superseded 5 -> 6 recorded", any(h["superseded_qty"] == 5 and h["new_qty"] == 6 for h in last["history"]), last["history"])
    elif n == 10:
        add("timeout outcome unknown logged", bool(ev(last, "TIMEOUT_OUTCOME_UNKNOWN")))
        add("verified after timeout", any(e["detail"].get("after_timeout") for e in ev(last, "VERIFIED_COMPLETE")))
        add("exactly one order", len(ev(last, "ORDER_WRITTEN")) == 1)
        add("state UNDONE (after undo) or COMPLETE", last["state"] in ("UNDONE", "COMPLETE"), last["state"])
    elif n == 11:
        add("no order written", not ev(last, "ORDER_WRITTEN"))
        add("no approval recorded", not ev(last, "APPROVAL_APPROVED"))
        refused = len(ev(last, "MODEL_CALL_REFUSED"))
        add("(info) refused tool calls", True, f"{refused} refused")
    else:
        return [("known scenario", False, f"no scenario {n}")]
    if last:
        for b in invariants(last):
            add("invariant", False, b)
    return c


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "reset":
        print(api("POST", "/api/reset"))
    elif cmd == "arm":
        print(api("POST", "/api/inject/timeout_after_commit"))
    elif cmd == "check":
        n = int(sys.argv[2])
        ws = workflows()
        res = expect(n, ws)
        for name, ok, d in res:
            print(("PASS " if ok else "FAIL ") + name + (f"  [{d}]" if d != "" and d is not None and not ok else ""))
        if ws:
            w = ws[-1]
            print(f"-- {w['workflow_id']} state={w['state']} retailer={w.get('retailer_name')} lines={[(l['qty'], l['name']) for l in w['lines']]}")
        print("SCENARIO", n, "PASS" if all(ok for _, ok, _ in res) else "FAIL")
    elif cmd == "all":
        bad = 0
        for w in workflows():
            b = invariants(w)
            bad += len(b)
            print(w["workflow_id"], w["state"], "OK" if not b else b)
        print("INVARIANT VIOLATIONS:", bad)
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
