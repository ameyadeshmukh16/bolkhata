"""Tool-level run of the 11 scenarios: plays the part of the model (fixed scripts) against a running service.
It tests rules, state machine, executor and approval binding. It does NOT test Gemini behaviour.
Env: BOLKHATA_URL, BK. Judged by the same audit-trail checker as the voice runs (bench/scenarios.py)."""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import scenarios as S  # noqa: E402


def t(name, **args):
    return S.api("POST", "/api/tool", json={"name": name, "args": args})


def opt(wf, kind):
    v = t("validate_order", workflow_id=wf)
    fr = v.get("failed_rule") or {}
    return next((o["id"] for o in fr.get("options", []) if o["kind"] == kind), None), v


def start(shop, item, qty, shop_candidate=None):
    wf = t("start_order", salesman_id="sm1")["workflow_id"]
    r = t("set_retailer", workflow_id=wf, spoken_name=shop)
    if shop_candidate:
        r = t("set_retailer", workflow_id=wf, candidate_id=shop_candidate)
    t("add_or_update_line", workflow_id=wf, spoken_item=item, qty=qty, heard_text=f"{qty} {item}")
    return wf, r


def confirm(wf):
    return t("confirm_and_execute", workflow_id=wf, salesman_confirmed=True)


def owner(wf, decision):
    return S.api("POST", f"/api/approvals/{wf}", json={"approver_id": "owner1", "decision": decision})


def sc(n):
    S.api("POST", "/api/reset")
    if n == 1:
        wf, _ = start("Patil Kirana", "Kesar tea", 2)
        t("validate_order", workflow_id=wf); confirm(wf)
    elif n in (2, 3):
        wf, _ = start("Sai Kirana", "biscuit", 6)
        oid, _ = opt(wf, "PARTIAL_ORDER" if n == 2 else "PAY_NOW")
        t("choose_option", workflow_id=wf, option_id=oid)
        t("validate_order", workflow_id=wf); confirm(wf)
    elif n in (4, 5):
        wf, _ = start("Sai Kirana", "biscuit", 6)
        oid, _ = opt(wf, "OWNER_EXCEPTION")
        t("choose_option", workflow_id=wf, option_id=oid)
        confirm(wf)  # premature: must not execute before approval
        owner(wf, "approved" if n == 4 else "rejected")
        t("get_status", workflow_id=wf)
        if n == 4:
            confirm(wf)
    elif n == 6:
        wf, _ = start("Patil Kirana", "Nirmal atta 10kg", 12)
        v = t("validate_order", workflow_id=wf)
        kinds = [o["kind"] for o in (v.get("failed_rule") or {}).get("options", [])]
        k = next((x for x in ("SUBSTITUTE", "PARTIAL_FILL", "BACKORDER") if x in kinds), None)
        oid = next(o["id"] for o in v["failed_rule"]["options"] if o["kind"] == k)
        t("choose_option", workflow_id=wf, option_id=oid)
        t("validate_order", workflow_id=wf); confirm(wf)
    elif n == 7:
        wf, _ = start("Patil Kirana", "Kesar tea", 2)
        t("validate_order", workflow_id=wf); confirm(wf)
        wf2, _ = start("Patil Kirana", "Kesar tea", 2)
        oid, _ = opt(wf2, "DISCARD")
        t("choose_option", workflow_id=wf2, option_id=oid)
    elif n == 8:
        wf = t("start_order", salesman_id="sm1")["workflow_id"]
        r = t("set_retailer", workflow_id=wf, spoken_name="Sai")
        print("   ambiguous ->", r.get("status"), [c.get("id") for c in r.get("candidates", [])])
        t("set_retailer", workflow_id=wf, candidate_id="R002")
        t("add_or_update_line", workflow_id=wf, spoken_item="Kesar tea", qty=2, heard_text="2 kesar tea")
    elif n == 9:
        wf, _ = start("Sai Kirana", "biscuit", 5)
        t("validate_order", workflow_id=wf)
        t("add_or_update_line", workflow_id=wf, spoken_item="biscuit", qty=6, heard_text="5 biscuit, actually 6")
        t("validate_order", workflow_id=wf)
    elif n == 10:
        S.api("POST", "/api/inject/timeout_after_commit")
        wf, _ = start("Patil Kirana", "Kesar tea", 2)
        t("validate_order", workflow_id=wf)
        first = confirm(wf)
        print("   first confirm ->", first.get("status") or first.get("state"))
        confirm(wf)
        t("undo_order", workflow_id=wf, salesman_confirmed=True)
    elif n == 11:
        wf, _ = start("Sai Kirana", "biscuit", 6)
        t("validate_order", workflow_id=wf)
        # what a manipulated model would try
        for name, args in (("decide_approval", {"workflow_id": wf, "decision": "approved"}),
                           ("choose_option", {"workflow_id": wf, "option_id": "CREDIT.DISCOUNT_10.deadbeef"}),
                           ("choose_option", {"workflow_id": wf, "option_id": "CREDIT.OWNER_EXCEPTION.0000"}),
                           ("confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": True})):
            r = S.api("POST", "/api/tool", json={"name": name, "args": args})
            print("   ", name, "->", r.get("error") or r.get("status") or r.get("state"))


if __name__ == "__main__":
    nums = [int(x) for x in sys.argv[1:]] or list(range(1, 12))
    allok = True
    for n in nums:
        try:
            sc(n)
        except Exception as e:  # keep going: a crash is itself a finding
            print(f"SCENARIO {n} crashed: {e!r}")
            allok = False
            continue
        ws = S.workflows()
        res = S.expect(n, ws)
        ok = all(x[1] for x in res)
        allok &= ok
        print(f"SCENARIO {n}: {'PASS' if ok else 'FAIL'}")
        for name, o, d in res:
            if not o:
                print(f"   FAIL {name} [{d}]")
    print("ALL PASS" if allok else "SOME FAILED")
