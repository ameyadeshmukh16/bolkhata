"""Deterministic business rules as decision tables. The model never decides these.
evaluate() returns the failed rules and the ONLY options that policy allows for each."""
import hashlib
import json

POLICY = {
    "credit_exception_cap_pct": 10,     # owner may approve up to 10% over limit
    "duplicate_window_min": 30,
    "approval_ttl_min": 15,
}


def option_id(rule, kind, params):
    h = hashlib.sha256(json.dumps([rule, kind, params], sort_keys=True).encode()).hexdigest()[:8]
    return f"{rule}.{kind}.{h}"


def mk(rule, kind, params, approval=False, modifies_draft=False, effect=None):
    return {"id": option_id(rule, kind, params), "rule": rule, "kind": kind, "params": params,
            "requires_approval": approval, "modifies_draft": modifies_draft, "effect": effect or {}}


def order_total(conn, lines):
    tot = 0
    for ln in lines:
        price = conn.execute("SELECT price FROM skus WHERE id=?", (ln["sku_id"],)).fetchone()["price"]
        tot += price * ln["qty"]
    return tot


def draft_hash(retailer_id, lines):
    canon = sorted((ln["sku_id"], ln["qty"]) for ln in lines)
    return hashlib.sha256(json.dumps([retailer_id, canon]).encode()).hexdigest()[:16]


def check_duplicate(conn, wf_id, retailer_id, lines, now):
    key = sorted((ln["sku_id"], ln["qty"]) for ln in lines)
    window = POLICY["duplicate_window_min"] * 60
    rows = conn.execute(
        "SELECT o.workflow_id, o.lines, o.created_at FROM orders o WHERE o.retailer_id=? AND o.status='PLACED' "
        "AND o.workflow_id<>? AND ?-o.created_at<?", (retailer_id, wf_id, now, window)).fetchall()
    for r in rows:
        other = sorted((ln["sku_id"], ln["qty"]) for ln in json.loads(r["lines"]))
        if other == key:
            return {"rule": "DUPLICATE", "facts": {"matching_workflow": r["workflow_id"],
                                                    "minutes_ago": int((now - r["created_at"]) // 60)},
                    "options": [mk("DUPLICATE", "ALLOW_SECOND", {"of": r["workflow_id"]}),
                                mk("DUPLICATE", "DISCARD", {"of": r["workflow_id"]}, modifies_draft=True,
                                   effect={"discard": True})]}
    return None


def check_stock(conn, lines):
    short = []
    for ln in lines:
        s = conn.execute("SELECT on_hand, reserved FROM stock WHERE sku_id=?", (ln["sku_id"],)).fetchone()
        avail = s["on_hand"] - s["reserved"]
        if ln["qty"] > avail:
            short.append({"sku_id": ln["sku_id"], "requested": ln["qty"], "available": max(avail, 0)})
    if not short:
        return None
    first = short[0]
    sku = first["sku_id"]
    opts = []
    if first["available"] > 0:
        new = [dict(ln, qty=first["available"]) if ln["sku_id"] == sku else dict(ln) for ln in lines]
        opts.append(mk("STOCK", "PARTIAL_FILL", {"sku_id": sku, "qty": first["available"]}, modifies_draft=True,
                       effect={"lines": new}))
    sub = conn.execute("SELECT s.id, s.name, st.on_hand-st.reserved AS avail FROM skus s JOIN stock st ON st.sku_id=s.id "
                       "WHERE s.substitute_of=? OR s.id=(SELECT substitute_of FROM skus WHERE id=?)", (sku, sku)).fetchone()
    if sub and sub["avail"] >= first["requested"]:
        new = [dict(ln, sku_id=sub["id"]) if ln["sku_id"] == sku else dict(ln) for ln in lines]
        opts.append(mk("STOCK", "SUBSTITUTE", {"from": sku, "to": sub["id"], "qty": first["requested"]},
                       modifies_draft=True, effect={"lines": new}))
    short_qty = first["requested"] - first["available"]
    new = [dict(ln, qty=first["available"]) if ln["sku_id"] == sku else dict(ln) for ln in lines]
    new = [ln for ln in new if ln["qty"] > 0]
    opts.append(mk("STOCK", "BACKORDER", {"sku_id": sku, "short_qty": short_qty}, modifies_draft=True,
                   effect={"lines": new, "backorder": {"sku_id": sku, "qty": short_qty}}))
    return {"rule": "STOCK", "facts": {"shortages": short}, "options": opts}


def check_credit(conn, retailer, lines):
    total = order_total(conn, lines)
    limit, out = retailer["credit_limit"], retailer["outstanding"]
    projected = out + total
    if projected <= limit:
        return None
    over = projected - limit
    headroom = max(limit - out, 0)
    opts = []
    # PARTIAL_ORDER: greedy fit of the draft inside the headroom
    remaining, fit = headroom, []
    for ln in lines:
        price = conn.execute("SELECT price FROM skus WHERE id=?", (ln["sku_id"],)).fetchone()["price"]
        q = min(ln["qty"], remaining // price)
        remaining -= q * price
        if q > 0:
            fit.append(dict(ln, qty=q))
    if fit and fit != [dict(ln) for ln in lines]:
        opts.append(mk("CREDIT", "PARTIAL_ORDER", {"fit_total": headroom - remaining}, modifies_draft=True,
                       effect={"lines": fit}))
    opts.append(mk("CREDIT", "PAY_NOW", {"collect": over}, effect={"collect": over}))
    cap = limit * POLICY["credit_exception_cap_pct"] // 100
    if over <= cap and not retailer["overdue"]:
        opts.append(mk("CREDIT", "OWNER_EXCEPTION", {"over": over}, approval=True))
    return {"rule": "CREDIT", "facts": {"order_total": total, "outstanding": out, "limit": limit,
                                        "over_limit_by": over, "headroom": headroom,
                                        "overdue": bool(retailer["overdue"])}, "options": opts}


def evaluate(conn, wf_id, retailer, lines, now):
    """Priority: DUPLICATE, STOCK, CREDIT. Returns every failure (workflow resolves one at a time)."""
    fails = []
    for f in (check_duplicate(conn, wf_id, retailer["id"], lines, now), check_stock(conn, lines),
              check_credit(conn, retailer, lines)):
        if f:
            fails.append(f)
    return fails
