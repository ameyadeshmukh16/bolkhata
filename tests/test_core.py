import pytest
from bolkhata.resolver import resolve_retailer, resolve_sku
from bolkhata.db import connect
from bolkhata.workflow import Engine, PolicyError
from bolkhata.numbers import agrees


def credit_order(env, qty=6):
    t = env.tools
    wf = t.call("start_order", {"salesman_id": "sm1"})["workflow_id"]
    assert t.call("set_retailer", {"workflow_id": wf, "spoken_name": "Sai Kirana"})["status"] == "resolved"
    r = t.call("add_or_update_line", {"workflow_id": wf, "spoken_item": "glucose biscuit", "qty": qty, "heard_text": "paanch nahi saha box biscuit"})
    return wf, r


def opt(view, kind):
    return next(o["id"] for o in view["failed_rule"]["options"] if o["kind"] == kind)


# ---- resolver ----
def test_resolver_marathi_and_ambiguity(env):
    c = connect(env.db)
    assert resolve_retailer(c, "साई किराणा")["id"] == "R001"
    assert resolve_retailer(c, "sai kiraana")["id"] == "R001"
    assert resolve_retailer(c, "sai")["status"] == "ambiguous"        # two Sai shops
    assert resolve_sku(c, "tel")["id"] == "S005" and resolve_sku(c, "mith")["id"] == "S006"
    assert resolve_sku(c, "xyz gadget")["status"] == "not_found"


def test_number_agreement():
    assert agrees("paanch nahi saha box", 6) and not agrees("paanch nahi saha box", 5)
    assert agrees("सहा पेटी", 6) and agrees("no number here", 6)


# ---- correction ----
def test_self_correction_supersedes(env):
    wf, _ = credit_order(env, qty=5)
    r = env.tools.call("add_or_update_line", {"workflow_id": wf, "spoken_item": "biscuit", "qty": 6, "heard_text": "paanch nahi saha"})
    assert r["superseded_qty"] == 5 and r["draft"] == [{"sku_id": "S001", "qty": 6}] and r["transcript_agrees"]
    bad = env.tools.call("add_or_update_line", {"workflow_id": wf, "spoken_item": "biscuit", "qty": 5, "heard_text": "paanch nahi saha"})
    assert bad["needs_readback"] is True        # extracted 5 but transcript final number is 6


# ---- hero flow: credit breach -> pause -> approve -> resume same id ----
def test_credit_breach_pause_approve_resume_same_id(env):
    wf, _ = credit_order(env)
    v = env.tools.call("validate_order", {"workflow_id": wf})
    assert v["state"] == "RESOLVE_EXCEPTION" and v["failed_rule"]["rule"] == "CREDIT"
    assert v["failed_rule"]["facts"]["over_limit_by"] == 1800
    kinds = {o["kind"] for o in v["failed_rule"]["options"]}
    assert kinds == {"PARTIAL_ORDER", "PAY_NOW", "OWNER_EXCEPTION"}
    v = env.tools.call("choose_option", {"workflow_id": wf, "option_id": opt(v, "OWNER_EXCEPTION")})
    assert v["state"] == "AWAIT_APPROVAL"

    # service restarts: a brand new Engine, same database
    eng2 = Engine(env.db, clock=env.clock)
    assert eng2.get_status(wf)["state"] == "AWAIT_APPROVAL"
    pend = eng2.pending_approvals()
    assert pend[0]["workflow_id"] == wf and pend[0]["summary"]["amount_at_risk"] == 1800
    assert "overdue" in pend[0]["summary"]["payment_history"] or pend[0]["summary"]["payment_history"]

    # the model cannot approve
    assert env.tools.call("decide_approval", {"workflow_id": wf})["invalid_action"]
    # a salesman cannot approve
    with pytest.raises(PolicyError):
        eng2.decide_approval(wf, "sm1", "approved")
    v = eng2.decide_approval(wf, "owner1", "approved", "ok, regular payer")
    assert v["state"] == "CONFIRM" and v["workflow_id"] == wf

    done = eng2.confirm_and_execute(wf, True)
    assert done["state"] == "COMPLETE" and done["workflow_id"] == wf and done["orders_for_this_transaction"] == 1
    c = connect(env.db)
    assert c.execute("SELECT outstanding FROM retailers WHERE id='R001'").fetchone()[0] == 41000 + 10800


def test_unconfirmed_execution_refused(env):
    wf, _ = credit_order(env, qty=2)
    env.tools.call("validate_order", {"workflow_id": wf})
    assert env.tools.call("confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": False})["invalid_action"]
    assert connect(env.db).execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0


# ---- the model cannot invent options ----
def test_invented_option_refused_and_audited(env):
    wf, _ = credit_order(env)
    env.tools.call("validate_order", {"workflow_id": wf})
    r = env.tools.call("choose_option", {"workflow_id": wf, "option_id": "CREDIT.EXTEND_LIMIT.deadbeef"})
    assert r["invalid_action"] and env.tools.invalid_actions == 1
    ev = [e["event"] for e in connect(env.db).execute("SELECT event FROM audit WHERE workflow_id=?", (wf,))]
    assert "INVALID_ACTION" in ev
    assert env.eng.get_status(wf)["state"] == "RESOLVE_EXCEPTION"


def test_overdue_retailer_gets_no_owner_exception(env):
    t = env.tools
    wf = t.call("start_order", {"salesman_id": "sm1"})["workflow_id"]
    t.call("set_retailer", {"workflow_id": wf, "spoken_name": "ganesh general"})
    t.call("add_or_update_line", {"workflow_id": wf, "spoken_item": "biscuit", "qty": 2})
    v = t.call("validate_order", {"workflow_id": wf})
    assert "OWNER_EXCEPTION" not in {o["kind"] for o in v["failed_rule"]["options"]}


def test_large_overshoot_no_exception_cap(env):
    wf, _ = credit_order(env, qty=20)     # 36,000 on 9,000 headroom, over by 27,000 > 10% cap
    v = env.tools.call("validate_order", {"workflow_id": wf})
    assert "OWNER_EXCEPTION" not in {o["kind"] for o in v["failed_rule"]["options"]}


# ---- approval binding ----
def test_draft_change_after_approval_voids_it(env):
    wf, _ = credit_order(env)
    v = env.tools.call("validate_order", {"workflow_id": wf})
    env.tools.call("choose_option", {"workflow_id": wf, "option_id": opt(v, "OWNER_EXCEPTION")})
    env.eng.decide_approval(wf, "owner1", "approved")
    assert env.eng.get_status(wf)["state"] == "CONFIRM"
    env.tools.call("add_or_update_line", {"workflow_id": wf, "spoken_item": "biscuit", "qty": 7})   # bigger after approval
    assert env.eng.get_status(wf)["resolutions"] == []                       # approval voided
    r = env.tools.call("confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": True})
    assert r["invalid_action"]                                               # cannot execute from CAPTURE


def test_rejection_blocks_that_option_and_offers_others(env):
    wf, _ = credit_order(env)
    v = env.tools.call("validate_order", {"workflow_id": wf})
    env.tools.call("choose_option", {"workflow_id": wf, "option_id": opt(v, "OWNER_EXCEPTION")})
    v = env.eng.decide_approval(wf, "owner1", "rejected", "too much outstanding")
    assert v["state"] == "RESOLVE_EXCEPTION"
    assert "OWNER_EXCEPTION" not in {o["kind"] for o in v["failed_rule"]["options"]}
    v = env.tools.call("choose_option", {"workflow_id": wf, "option_id": opt(v, "PARTIAL_ORDER")})
    assert v["state"] == "CONFIRM" and v["lines"][0]["qty"] == 5


def test_approval_expires_and_can_be_rerequested(env):
    wf, _ = credit_order(env)
    v = env.tools.call("validate_order", {"workflow_id": wf})
    env.tools.call("choose_option", {"workflow_id": wf, "option_id": opt(v, "OWNER_EXCEPTION")})
    env.clock.advance(16 * 60)
    with pytest.raises(PolicyError):
        env.eng.decide_approval(wf, "owner1", "approved")
    assert env.eng.get_status(wf)["state"] == "EXPIRED"
    v = env.tools.call("validate_order", {"workflow_id": wf})
    assert v["state"] == "AWAIT_APPROVAL"
    assert env.eng.decide_approval(wf, "owner1", "approved")["state"] == "CONFIRM"


# ---- failure injection: exactly one order ----
@pytest.mark.parametrize("mode", ["timeout_after_commit", "timeout_before_commit"])
def test_timeout_retry_exactly_one_order(env, mode):
    wf, _ = credit_order(env, qty=3)
    env.tools.call("validate_order", {"workflow_id": wf})
    setattr(env.inject, mode, True)
    r = env.tools.call("confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": True})
    assert r["state"] == "RETRY_SAFE"
    r = env.tools.call("confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": True})
    assert r["state"] == "COMPLETE" and r["orders_for_this_transaction"] == 1
    c = connect(env.db)
    assert c.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 1
    assert c.execute("SELECT COUNT(*) FROM ledger WHERE kind='ORDER'").fetchone()[0] == 1
    assert c.execute("SELECT reserved FROM stock WHERE sku_id='S001'").fetchone()[0] == 3
    assert r["verified_after_timeout"] == (mode == "timeout_after_commit")
    again = env.tools.call("confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": True})
    assert again["idempotent_replay"] and c.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 1


# ---- undo ----
def test_undo_restores_everything_and_is_idempotent(env):
    wf, _ = credit_order(env, qty=3)
    env.tools.call("validate_order", {"workflow_id": wf})
    env.tools.call("confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": True})
    assert env.tools.call("undo_order", {"workflow_id": wf, "salesman_confirmed": True})["state"] == "UNDONE"
    assert env.tools.call("undo_order", {"workflow_id": wf, "salesman_confirmed": True})["idempotent_replay"]
    c = connect(env.db)
    assert c.execute("SELECT outstanding FROM retailers WHERE id='R001'").fetchone()[0] == 41000
    assert c.execute("SELECT reserved FROM stock WHERE sku_id='S001'").fetchone()[0] == 0
    assert c.execute("SELECT status FROM orders").fetchone()[0] == "CANCELLED"
    assert c.execute("SELECT SUM(amount) FROM ledger WHERE workflow_id=?", (wf,)).fetchone()[0] == 0


# ---- stock and duplicate rules ----
def test_stock_shortfall_options(env):
    t = env.tools
    wf = t.call("start_order", {"salesman_id": "sm1"})["workflow_id"]
    t.call("set_retailer", {"workflow_id": wf, "spoken_name": "joshi"})
    t.call("add_or_update_line", {"workflow_id": wf, "spoken_item": "atta", "qty": 10})   # only 8 on hand
    v = t.call("validate_order", {"workflow_id": wf})
    assert v["failed_rule"]["rule"] == "STOCK"
    assert {o["kind"] for o in v["failed_rule"]["options"]} == {"PARTIAL_FILL", "SUBSTITUTE", "BACKORDER"} or \
           {o["kind"] for o in v["failed_rule"]["options"]} == {"PARTIAL_FILL", "BACKORDER"}
    v = t.call("choose_option", {"workflow_id": wf, "option_id": opt(v, "PARTIAL_FILL")})
    assert v["state"] == "CONFIRM" and v["lines"][0]["qty"] == 8


def test_duplicate_detected_within_window_only(env):
    def place():
        t = env.tools
        wf = t.call("start_order", {"salesman_id": "sm1"})["workflow_id"]
        t.call("set_retailer", {"workflow_id": wf, "spoken_name": "patil kirana"})
        t.call("add_or_update_line", {"workflow_id": wf, "spoken_item": "chai patti", "qty": 2})
        return wf, t.call("validate_order", {"workflow_id": wf})
    wf1, v1 = place()
    env.tools.call("confirm_and_execute", {"workflow_id": wf1, "salesman_confirmed": True})
    wf2, v2 = place()
    assert v2["failed_rule"]["rule"] == "DUPLICATE"
    env.clock.advance(31 * 60)
    wf3, v3 = place()
    assert v3["state"] == "CONFIRM"


def test_credit_plus_stock_resolved_sequentially(env):
    t = env.tools
    wf = t.call("start_order", {"salesman_id": "sm1"})["workflow_id"]
    t.call("set_retailer", {"workflow_id": wf, "spoken_name": "patil"})
    t.call("add_or_update_line", {"workflow_id": wf, "spoken_item": "atta", "qty": 9})          # 8 in stock
    t.call("add_or_update_line", {"workflow_id": wf, "spoken_item": "tea", "qty": 14})          # 33,600 -> over credit
    v = t.call("validate_order", {"workflow_id": wf})
    assert v["failed_rule"]["rule"] == "STOCK"
    v = t.call("choose_option", {"workflow_id": wf, "option_id": opt(v, "PARTIAL_FILL")})
    assert v["state"] == "RESOLVE_EXCEPTION" and v["failed_rule"]["rule"] == "CREDIT"


def test_illegal_transition_blocked(env):
    wf = env.tools.call("start_order", {"salesman_id": "sm1"})["workflow_id"]
    assert env.tools.call("choose_option", {"workflow_id": wf, "option_id": "x"})["invalid_action"]
    assert env.tools.call("confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": True})["invalid_action"]
    assert env.tools.call("start_order", {"salesman_id": "owner1"})["invalid_action"]


def test_correction_inside_one_utterance_is_shown_as_superseded(env):
    wf = env.eng.start_order("sm1")["workflow_id"]
    env.eng.set_retailer(wf, "sai kirana")
    r = env.eng.add_or_update_line(wf, "biscuit", 6, "paanch biscuit nahi saha box")
    assert r["superseded_qty"] == 5
    h = env.eng.get_status(wf)["history"]
    assert [(x["superseded_qty"], x["new_qty"], x["source"]) for x in h] == [(5, 6, "spoken")]


def test_two_items_in_one_phrase_is_not_a_correction(env):
    wf = env.eng.start_order("sm1")["workflow_id"]
    env.eng.set_retailer(wf, "sai kirana")
    r = env.eng.add_or_update_line(wf, "biscuit", 6, "paanch chocolate saha biscuit")
    assert r["superseded_qty"] is None and env.eng.get_status(wf)["history"] == []
