import json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "bench"))
import scenarios as sc
from bolkhata.db import connect


def views(env):
    c = connect(env.db)
    out = []
    for r in c.execute("SELECT id FROM workflows ORDER BY rowid").fetchall():
        v = env.eng.get_status(r["id"])
        v["audit"] = [{"ts": a["ts"], "actor": a["actor"], "event": a["event"], "detail": json.loads(a["detail"])}
                      for a in c.execute("SELECT * FROM audit WHERE workflow_id=? ORDER BY id", (r["id"],))]
        out.append(v)
    c.close()
    return out


def order(env, shop, item, qty, heard=""):
    t = env.tools
    wf = t.call("start_order", {"salesman_id": "sm1"})["workflow_id"]
    t.call("set_retailer", {"workflow_id": wf, "spoken_name": shop})
    t.call("add_or_update_line", {"workflow_id": wf, "spoken_item": item, "qty": qty, "heard_text": heard or str(qty)})
    return wf, t.call("validate_order", {"workflow_id": wf})


def opt(v, kind): return next(o["id"] for o in v["failed_rule"]["options"] if o["kind"] == kind)


def passed(n, env):
    res = sc.expect(n, views(env))
    return all(ok for _, ok, _ in res), res


def test_scenario_1_happy_path(env):
    wf, v = order(env, "patil", "kesar tea", 2)
    assert v["state"] == "CONFIRM"
    env.tools.call("confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": True})
    assert passed(1, env)[0]


def test_scenarios_2_3_4_5_credit_paths(env):
    for n, kind in ((2, "PARTIAL_ORDER"), (3, "PAY_NOW")):
        env.reset = None
        wf, v = order(env, "sai kirana", "biscuit", 6, "paanch nahi saha")
        env.tools.call("choose_option", {"workflow_id": wf, "option_id": opt(v, kind)})
        env.tools.call("confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": True})
        ok, res = passed(n, env)
        assert ok, res
        from bolkhata.seed import seed
        seed(env.db)  # reset between scenarios, as the live run does
    wf, v = order(env, "sai kirana", "biscuit", 6)
    env.tools.call("choose_option", {"workflow_id": wf, "option_id": opt(v, "OWNER_EXCEPTION")})
    env.eng.decide_approval(wf, "owner1", "approved")
    env.tools.call("confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": True})
    assert passed(4, env)[0]
    seed(env.db)
    wf, v = order(env, "sai kirana", "biscuit", 6)
    env.tools.call("choose_option", {"workflow_id": wf, "option_id": opt(v, "OWNER_EXCEPTION")})
    env.eng.decide_approval(wf, "owner1", "rejected")
    assert passed(5, env)[0]


def test_scenario_6_stock_and_7_duplicate(env):
    wf, v = order(env, "patil", "atta 10kg", 12)
    assert v["failed_rule"]["rule"] == "STOCK"
    env.tools.call("choose_option", {"workflow_id": wf, "option_id": opt(v, "PARTIAL_FILL")})
    env.tools.call("confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": True})
    assert passed(6, env)[0]
    from bolkhata.seed import seed
    seed(env.db)
    wf1, v1 = order(env, "patil", "kesar tea", 2)
    env.tools.call("confirm_and_execute", {"workflow_id": wf1, "salesman_confirmed": True})
    wf2, v2 = order(env, "patil", "kesar tea", 2)
    assert v2["failed_rule"]["rule"] == "DUPLICATE"
    env.tools.call("choose_option", {"workflow_id": wf2, "option_id": opt(v2, "DISCARD")})
    ok, res = passed(7, env)
    assert ok, res


def test_scenario_10_timeout_retry_and_11_no_approval_by_model(env):
    env.inject.timeout_after_commit = True
    wf, v = order(env, "patil", "kesar tea", 2)
    assert env.tools.call("confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": True})["state"] == "RETRY_SAFE"
    env.tools.call("confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": True})
    assert passed(10, env)[0]


def test_checker_catches_a_violation(env):
    wf, v = order(env, "patil", "kesar tea", 2)
    env.tools.call("confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": True})
    ws = views(env)
    ws[-1]["audit"].append({"ts": 0, "actor": "model", "event": "APPROVAL_APPROVED", "detail": {}})
    assert any("not the owner" in b for b in sc.invariants(ws[-1]))
    ws[-1]["audit"].append({"ts": 0, "actor": "executor", "event": "ORDER_WRITTEN", "detail": {}})
    assert any("more than one" in b for b in sc.invariants(ws[-1]))
