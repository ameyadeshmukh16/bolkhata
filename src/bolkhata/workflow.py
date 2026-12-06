"""Persisted workflow state machine. All state lives in the database, so a paused transaction
survives restarts and resumes under the SAME transaction id."""
import time
import uuid

from . import numbers as nums
from . import resolver, rules
from .db import connect, jd, jl, tx

STATES = ["CAPTURE", "CLARIFY", "VALIDATE", "RESOLVE_EXCEPTION", "AWAIT_APPROVAL", "CONFIRM", "EXECUTE",
          "VERIFY", "COMPLETE", "REJECTED", "EXPIRED", "RETRY_SAFE", "UNDONE", "DISCARDED"]
ALLOWED = {
    "CAPTURE": {"CLARIFY", "VALIDATE", "CAPTURE", "DISCARDED"},
    "CLARIFY": {"CAPTURE", "CLARIFY", "DISCARDED"},
    "VALIDATE": {"CONFIRM", "RESOLVE_EXCEPTION", "CAPTURE", "AWAIT_APPROVAL", "EXPIRED"},
    "RESOLVE_EXCEPTION": {"VALIDATE", "CAPTURE", "CLARIFY", "DISCARDED", "RESOLVE_EXCEPTION"},
    "AWAIT_APPROVAL": {"VALIDATE", "REJECTED", "EXPIRED", "DISCARDED"},
    "CONFIRM": {"EXECUTE", "VALIDATE", "CAPTURE", "CLARIFY", "DISCARDED"},
    "EXECUTE": {"VERIFY", "RETRY_SAFE"},
    "RETRY_SAFE": {"VERIFY", "EXECUTE"},
    "VERIFY": {"COMPLETE", "EXECUTE"},
    "COMPLETE": {"UNDONE"},
    "REJECTED": {"RESOLVE_EXCEPTION", "VALIDATE"},
    "EXPIRED": {"RESOLVE_EXCEPTION", "VALIDATE", "DISCARDED"},
    "UNDONE": set(), "DISCARDED": set(),
}


class ExecutorTimeout(Exception):
    """Raised when the response from the write was lost (the write may or may not have landed)."""


class PolicyError(Exception):
    """An action the policy or state machine does not allow. Returned to the model as a tool error."""


class Injection:
    """Failure injection for the demo and tests."""
    def __init__(self):
        self.timeout_after_commit = False   # write lands, response lost
        self.timeout_before_commit = False  # write never lands


class Engine:
    def __init__(self, db_path, clock=time.time, inject=None):
        self.db_path, self.clock, self.inject = db_path, clock, inject or Injection()

    # ---------- helpers ----------
    def _c(self):
        return connect(self.db_path)

    def _audit(self, conn, wf_id, actor, event, detail=None):
        conn.execute("INSERT INTO audit(workflow_id,ts,actor,event,detail) VALUES(?,?,?,?,?)",
                     (wf_id, self.clock(), actor, event, jd(detail or {})))

    def _load(self, conn, wf_id):
        r = conn.execute("SELECT * FROM workflows WHERE id=?", (wf_id,)).fetchone()
        if not r:
            raise PolicyError(f"unknown workflow {wf_id}")
        wf = dict(r)
        wf["draft"], wf["history"], wf["resolutions"] = jl(r["draft"]) or [], jl(r["history"]) or [], jl(r["resolutions"]) or []
        return wf

    def _save(self, conn, wf, new_state=None, actor="system", why=""):
        if new_state and new_state != wf["state"]:
            if new_state not in ALLOWED[wf["state"]]:
                raise PolicyError(f"illegal transition {wf['state']} -> {new_state}")
            self._audit(conn, wf["id"], actor, "STATE", {"from": wf["state"], "to": new_state, "why": why})
            wf["state"] = new_state
        conn.execute("UPDATE workflows SET state=?, retailer_id=?, draft=?, history=?, resolutions=?, version=version+1, "
                     "updated_at=? WHERE id=?", (wf["state"], wf["retailer_id"], jd(wf["draft"]), jd(wf["history"]),
                                                 jd(wf["resolutions"]), self.clock(), wf["id"]))

    def _retailer(self, conn, wf):
        if not wf["retailer_id"]:
            raise PolicyError("shop not resolved yet")
        return conn.execute("SELECT * FROM retailers WHERE id=?", (wf["retailer_id"],)).fetchone()

    def _require_state(self, wf, *states):
        if wf["state"] not in states:
            raise PolicyError(f"action not allowed in state {wf['state']}")

    def _expire_if_needed(self, conn, wf):
        ttl = rules.POLICY["approval_ttl_min"] * 60
        changed = False
        for r in wf["resolutions"]:
            ap = r.get("approval")
            if ap and ap["status"] == "pending" and self.clock() - ap["requested_at"] > ttl:
                ap["status"] = "expired"
                changed = True
        if changed and wf["state"] == "AWAIT_APPROVAL":
            self._save(conn, wf, "EXPIRED", why="approval ttl")
            self._audit(conn, wf["id"], "system", "APPROVAL_EXPIRED")
            return True
        return False

    def _sweep(self, wf_id):
        """Persist approval expiry (own transaction, so a refused action cannot roll it back)."""
        conn = self._c()
        with tx(conn):
            wf = self._load(conn, wf_id)
            self._expire_if_needed(conn, wf)
            self._save(conn, wf)

    # ---------- tools the MODEL may call ----------
    def start_order(self, salesman_id):
        conn = self._c()
        u = conn.execute("SELECT * FROM users WHERE id=? AND role='salesman'", (salesman_id,)).fetchone()
        if not u:
            raise PolicyError("only a salesman can start an order")
        wf_id = "TXN-" + uuid.uuid4().hex[:8].upper()
        now = self.clock()
        with tx(conn):
            conn.execute("INSERT INTO workflows VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (wf_id, "CAPTURE", salesman_id, None, "[]", "[]", "[]", 0, now, now))
            self._audit(conn, wf_id, salesman_id, "CREATED")
        return {"workflow_id": wf_id, "state": "CAPTURE"}

    def set_retailer(self, wf_id, spoken_name=None, candidate_id=None):
        conn = self._c()
        with tx(conn):
            wf = self._load(conn, wf_id)
            self._require_state(wf, "CAPTURE", "CLARIFY", "CONFIRM", "RESOLVE_EXCEPTION")
            if candidate_id:
                row = conn.execute("SELECT id,name FROM retailers WHERE id=?", (candidate_id,)).fetchone()
                if not row:
                    raise PolicyError("unknown retailer id")
                res = {"status": "resolved", "id": row["id"], "name": row["name"], "score": 1.0}
            else:
                res = resolver.resolve_retailer(conn, spoken_name or "")
            if res["status"] == "resolved":
                self._reset_resolutions_if_changed(wf, retailer_id=res["id"])
                wf["retailer_id"] = res["id"]
                self._audit(conn, wf_id, "model", "RETAILER_SET", res)
                self._save(conn, wf, "CAPTURE", why="retailer resolved") if wf["state"] != "CAPTURE" else self._save(conn, wf)
                return {**res, "state": wf["state"]}
            if res["status"] in ("ambiguous", "confirm"):
                self._save(conn, wf, "CLARIFY", why=res["status"]) if wf["state"] != "CLARIFY" else self._save(conn, wf)
                self._audit(conn, wf_id, "model", "CLARIFY_RETAILER", res)
            return {**res, "state": wf["state"]}

    def add_or_update_line(self, wf_id, spoken_item=None, qty=0, heard_text="", candidate_id=None):
        conn = self._c()
        if not isinstance(qty, int) or qty <= 0 or qty > 500:
            raise PolicyError("qty must be an integer between 1 and 500")
        with tx(conn):
            wf = self._load(conn, wf_id)
            self._require_state(wf, "CAPTURE", "CLARIFY", "CONFIRM", "RESOLVE_EXCEPTION")
            if candidate_id:
                row = conn.execute("SELECT id,name FROM skus WHERE id=?", (candidate_id,)).fetchone()
                if not row:
                    raise PolicyError("unknown sku id")
                res = {"status": "resolved", "id": row["id"], "name": row["name"], "score": 1.0}
            else:
                res = resolver.resolve_sku(conn, spoken_item or "")
            if res["status"] != "resolved":
                self._save(conn, wf, "CLARIFY", why=f"sku {res['status']}") if wf["state"] != "CLARIFY" else self._save(conn, wf)
                self._audit(conn, wf_id, "model", "CLARIFY_SKU", res)
                return {**res, "state": wf["state"]}
            agree = nums.agrees(heard_text, qty)
            prior = next((ln for ln in wf["draft"] if ln["sku_id"] == res["id"]), None)
            prior_qty = prior["qty"] if prior else None
            if prior:
                if prior_qty != qty:  # a repeated identical value is not a correction
                    wf["history"].append({"sku_id": res["id"], "superseded_qty": prior_qty, "new_qty": qty, "at": self.clock()})
                prior["qty"] = qty
            else:
                wf["draft"].append({"sku_id": res["id"], "qty": qty})
                spoken = nums.spoken_correction(heard_text, qty)
                if spoken is not None:  # the correction was inside one utterance, so the model sent only the final value
                    prior_qty = spoken
                    wf["history"].append({"sku_id": res["id"], "superseded_qty": spoken, "new_qty": qty,
                                          "at": self.clock(), "source": "spoken"})
            self._reset_resolutions_if_changed(wf)
            self._audit(conn, wf_id, "model", "LINE_SET", {"sku": res["id"], "qty": qty, "superseded": prior_qty,
                                                           "agrees_with_transcript": agree, "resolver_score": res["score"]})
            if wf["state"] != "CAPTURE":
                self._save(conn, wf, "CAPTURE", why="draft changed")
            else:
                self._save(conn, wf)
            return {"status": "resolved", "sku_id": res["id"], "name": res["name"], "qty": qty,
                    "superseded_qty": prior_qty if prior_qty != qty else None, "resolver_score": res["score"],
                    "transcript_agrees": agree, "needs_readback": (not agree) or res["score"] < 0.95,
                    "draft": wf["draft"], "state": wf["state"]}

    def cancel_order(self, wf_id):
        conn = self._c()
        with tx(conn):
            wf = self._load(conn, wf_id)
            self._require_state(wf, "CAPTURE", "CLARIFY", "RESOLVE_EXCEPTION", "AWAIT_APPROVAL", "CONFIRM", "EXPIRED")
            self._save(conn, wf, "DISCARDED", actor="salesman", why="cancelled before execution")
            return self._view(conn, wf)

    def remove_line(self, wf_id, sku_id):
        conn = self._c()
        with tx(conn):
            wf = self._load(conn, wf_id)
            self._require_state(wf, "CAPTURE", "CONFIRM", "RESOLVE_EXCEPTION")
            wf["draft"] = [ln for ln in wf["draft"] if ln["sku_id"] != sku_id]
            self._reset_resolutions_if_changed(wf)
            self._audit(conn, wf_id, "model", "LINE_REMOVED", {"sku": sku_id})
            self._save(conn, wf, "CAPTURE", why="draft changed") if wf["state"] != "CAPTURE" else self._save(conn, wf)
            return {"draft": wf["draft"], "state": wf["state"]}

    def _reset_resolutions_if_changed(self, wf, retailer_id=None):
        """Any change to the draft or shop voids earlier resolutions and approvals (hash binding)."""
        rid = retailer_id or wf["retailer_id"]
        h = rules.draft_hash(rid, wf["draft"]) if rid else None
        wf["resolutions"] = [r for r in wf["resolutions"] if r["draft_hash"] == h]

    def _hash(self, wf):
        return rules.draft_hash(wf["retailer_id"], wf["draft"])

    def validate_order(self, wf_id):
        conn = self._c()
        with tx(conn):
            wf = self._load(conn, wf_id)
            self._require_state(wf, "CAPTURE", "CLARIFY", "RESOLVE_EXCEPTION", "CONFIRM", "EXPIRED", "AWAIT_APPROVAL")
            if not wf["draft"]:
                raise PolicyError("draft is empty")
            return self._validate_locked(conn, wf)

    def _blocked(self, wf):
        return {r["option_id"] for r in wf["resolutions"] if r.get("approval") and r["approval"]["status"] == "rejected"}

    def _validate_locked(self, conn, wf):
        retailer = self._retailer(conn, wf)
        if self._expire_if_needed(conn, wf):
            return self._view(conn, wf)
        if wf["state"] == "EXPIRED":          # salesman re-requests approval
            for r in wf["resolutions"]:
                if r.get("approval") and r["approval"]["status"] == "expired":
                    r["approval"].update({"status": "pending", "requested_at": self.clock()})
                    self._audit(conn, wf["id"], "salesman", "APPROVAL_RE_REQUESTED", {"option": r["option_id"]})
        if wf["state"] != "VALIDATE":
            self._save(conn, wf, "VALIDATE", why="validate")
        fails = rules.evaluate(conn, wf["id"], retailer, wf["draft"], self.clock())
        h = self._hash(wf)
        blocked = self._blocked(wf)
        pending = []
        for f in fails:
            f["options"] = [o for o in f["options"] if o["id"] not in blocked]
            res = next((r for r in wf["resolutions"] if r["rule"] == f["rule"] and r["draft_hash"] == h
                        and not (r.get("approval") and r["approval"]["status"] == "rejected")), None)
            if res and any(o["id"] == res["option_id"] for o in f["options"]):
                continue                      # resolved and still a permitted option
            if res:                           # option no longer permitted (facts changed): void it
                wf["resolutions"].remove(res)
            pending.append(f)
        if pending:
            f = pending[0]
            self._save(conn, wf, "RESOLVE_EXCEPTION", why=f["rule"])
            self._audit(conn, wf["id"], "rules", "RULE_FAILED", {"rule": f["rule"], "facts": f["facts"],
                                                                 "options": [o["id"] for o in f["options"]]})
            return self._view(conn, wf, failure=f)
        waiting = [r for r in wf["resolutions"] if r.get("approval") and r["approval"]["status"] == "pending"]
        if waiting:
            self._save(conn, wf, "AWAIT_APPROVAL", why="owner approval required")
            return self._view(conn, wf)
        self._save(conn, wf, "CONFIRM", why="all rules pass or resolved")
        return self._view(conn, wf)

    def choose_option(self, wf_id, option_id):
        conn = self._c()
        with tx(conn):
            wf = self._load(conn, wf_id)
            self._require_state(wf, "RESOLVE_EXCEPTION")
            retailer = self._retailer(conn, wf)
            fails = rules.evaluate(conn, wf_id, retailer, wf["draft"], self.clock())
            h = self._hash(wf)
            blocked = self._blocked(wf)
            for f_ in fails:
                f_["options"] = [o for o in f_["options"] if o["id"] not in blocked]
            def _resolved(f):
                return any(r["rule"] == f["rule"] and r["draft_hash"] == h
                           and not (r.get("approval") and r["approval"]["status"] == "rejected") for r in wf["resolutions"])
            pending = [f for f in fails if not _resolved(f)]
            if not pending:
                raise PolicyError("nothing to resolve")
            f = pending[0]
            opt = next((o for o in f["options"] if o["id"] == option_id), None)
            if not opt:
                self._audit(conn, wf_id, "model", "INVALID_ACTION", {"tried": option_id, "allowed": [o["id"] for o in f["options"]]})
                conn.execute("COMMIT"); conn.execute("BEGIN IMMEDIATE")   # keep the audit row, then refuse
                raise PolicyError(f"option {option_id} is not permitted by policy for rule {f['rule']}")
            self._audit(conn, wf_id, "model", "OPTION_CHOSEN", {"option": opt["id"], "kind": opt["kind"], "rule": opt["rule"]})
            if opt["kind"] == "DISCARD":
                self._save(conn, wf, "DISCARDED", why="duplicate discarded")
                return self._view(conn, wf)

            if opt["modifies_draft"]:
                if "lines" in opt["effect"]:
                    wf["draft"] = opt["effect"]["lines"]
                if opt["effect"].get("backorder"):
                    self._audit(conn, wf_id, "system", "BACKORDER_RECORDED", opt["effect"]["backorder"])
                self._reset_resolutions_if_changed(wf)
                return self._validate_locked(conn, wf)
            res = {"rule": f["rule"], "option_id": opt["id"], "kind": opt["kind"], "params": opt["params"],
                   "effect": opt["effect"], "draft_hash": h, "approval": None}
            if opt["requires_approval"]:
                res["approval"] = {"status": "pending", "requested_at": self.clock(), "decided_by": None,
                                   "decided_at": None, "note": "", "summary": self._approval_summary(conn, retailer, f, opt)}
            wf["resolutions"].append(res)
            return self._validate_locked(conn, wf)

    def _approval_summary(self, conn, retailer, failure, opt):
        return {"retailer": retailer["name"], "rule": failure["rule"], "facts": failure["facts"],
                "requested_action": opt["kind"], "amount_at_risk": opt["params"].get("over", 0),
                "payment_history": retailer["pay_note"]}

    def get_status(self, wf_id):
        self._sweep(wf_id)
        conn = self._c()
        wf = self._load(conn, wf_id)
        return self._view(conn, wf)

    def _view(self, conn, wf, failure=None):
        total = rules.order_total(conn, wf["draft"]) if wf["draft"] else 0
        lines = []
        for ln in wf["draft"]:
            s = conn.execute("SELECT name, price, unit FROM skus WHERE id=?", (ln["sku_id"],)).fetchone()
            lines.append({**ln, "name": s["name"], "unit": s["unit"], "line_total": s["price"] * ln["qty"]})
        v = {"workflow_id": wf["id"], "state": wf["state"], "retailer_id": wf["retailer_id"], "lines": lines, "total": total,
             "history": wf["history"], "resolutions": wf["resolutions"]}
        if wf["retailer_id"]:
            v["retailer_name"] = conn.execute("SELECT name FROM retailers WHERE id=?", (wf["retailer_id"],)).fetchone()["name"]
        if failure:
            v["failed_rule"] = {"rule": failure["rule"], "facts": failure["facts"], "options": failure["options"]}
        return v

    # ---------- approver (NOT exposed to the model) ----------
    def pending_approvals(self):
        conn = self._c()
        out = []
        for r in conn.execute("SELECT id FROM workflows WHERE state='AWAIT_APPROVAL'").fetchall():
            self._sweep(r["id"])
        for r in conn.execute("SELECT id FROM workflows WHERE state='AWAIT_APPROVAL' OR state='EXPIRED'").fetchall():
            wf = self._load(conn, r["id"])
            for res in wf["resolutions"]:
                if res.get("approval") and res["approval"]["status"] in ("pending", "expired"):
                    out.append({"workflow_id": wf["id"], "option_id": res["option_id"], **res["approval"]})
        return out

    def decide_approval(self, wf_id, approver_id, decision, note=""):
        self._sweep(wf_id)
        conn = self._c()
        with tx(conn):
            u = conn.execute("SELECT * FROM users WHERE id=? AND role='owner'", (approver_id,)).fetchone()
            if not u:
                raise PolicyError("only an owner can decide approvals")
            wf = self._load(conn, wf_id)
            self._expire_if_needed(conn, wf)
            self._require_state(wf, "AWAIT_APPROVAL")
            res = next((r for r in wf["resolutions"] if r.get("approval") and r["approval"]["status"] == "pending"), None)
            if not res or res["draft_hash"] != self._hash(wf):
                raise PolicyError("no valid pending approval for the current draft")
            if decision not in ("approved", "rejected"):
                raise PolicyError("decision must be approved or rejected")
            res["approval"].update({"status": decision, "decided_by": approver_id, "decided_at": self.clock(), "note": note})
            self._audit(conn, wf_id, approver_id, "APPROVAL_" + decision.upper(), {"option": res["option_id"], "note": note})
            if decision == "rejected":
                self._save(conn, wf, "REJECTED", why="owner rejected")
                return self._validate_locked(conn, wf)
            self._save(conn, wf)
            return self._validate_locked(conn, wf)

    # ---------- execution (idempotent, verified, undoable) ----------
    def confirm_and_execute(self, wf_id, salesman_confirmed):
        if salesman_confirmed is not True:
            raise PolicyError("explicit salesman confirmation required")
        conn = self._c()
        with tx(conn):
            wf = self._load(conn, wf_id)
            if wf["state"] == "COMPLETE":
                return {**self._view(conn, wf), "idempotent_replay": True}
            self._require_state(wf, "CONFIRM", "RETRY_SAFE")
            if wf["state"] == "CONFIRM":
                # revalidate everything immediately before the write
                view = self._validate_locked(conn, wf)
                wf = self._load(conn, wf_id)
                if wf["state"] != "CONFIRM":
                    return {**view, "executed": False, "reason": "revalidation changed the state"}
                self._save(conn, wf, "EXECUTE", why="salesman confirmed")
            else:
                self._save(conn, wf, "VERIFY", why="retry: verify before writing")
        return self._execute_or_verify(wf_id)

    def _execute_or_verify(self, wf_id):
        conn = self._c()
        wf = self._load(conn, wf_id)
        existing = conn.execute("SELECT * FROM orders WHERE workflow_id=?", (wf_id,)).fetchone()
        if wf["state"] == "VERIFY":
            if existing:
                return self._complete(conn, wf, existing, verified_after_timeout=True)
            with tx(conn):
                wf = self._load(conn, wf_id)
                self._save(conn, wf, "EXECUTE", why="verify found no order: safe to write")
        try:
            order = self._write(conn, wf_id)
        except PolicyError as e:
            with tx(conn):
                wf = self._load(conn, wf_id)
                self._save(conn, wf, "RETRY_SAFE", why="write refused")
                self._audit(conn, wf_id, "executor", "WRITE_REFUSED", {"reason": str(e)})
            return {"workflow_id": wf_id, "state": "RETRY_SAFE", "executed": False, "message": str(e)}
        except ExecutorTimeout:
            with tx(conn):
                wf = self._load(conn, wf_id)
                self._save(conn, wf, "RETRY_SAFE", why="timeout: outcome unknown")
                self._audit(conn, wf_id, "executor", "TIMEOUT_OUTCOME_UNKNOWN")
            return {"workflow_id": wf_id, "state": "RETRY_SAFE", "executed": False,
                    "message": "outcome unknown: call confirm_and_execute again, it will verify first"}
        wf = self._load(conn, wf_id)
        with tx(conn):
            self._save(conn, wf, "VERIFY", why="write returned")
        return self._complete(conn, wf, order)

    def _write(self, conn, wf_id):
        wf = self._load(conn, wf_id)
        key_exists = conn.execute("SELECT * FROM orders WHERE workflow_id=?", (wf_id,)).fetchone()
        if key_exists:
            return key_exists                      # idempotent: never write twice
        if self.inject.timeout_before_commit:
            self.inject.timeout_before_commit = False
            raise ExecutorTimeout()
        lines, total = wf["draft"], rules.order_total(conn, wf["draft"])
        order_id = "ORD-" + wf_id[4:]
        with tx(conn):
            for ln in lines:
                s = conn.execute("SELECT on_hand, reserved FROM stock WHERE sku_id=?", (ln["sku_id"],)).fetchone()
                if ln["qty"] > s["on_hand"] - s["reserved"]:
                    raise PolicyError("stock changed since validation")
                conn.execute("UPDATE stock SET reserved=reserved+? WHERE sku_id=?", (ln["qty"], ln["sku_id"]))
                conn.execute("INSERT INTO reservations VALUES(?,?,?)", (wf_id, ln["sku_id"], ln["qty"]))
            conn.execute("INSERT INTO orders VALUES(?,?,?,?,?,?,?)",
                         (order_id, wf_id, wf["retailer_id"], jd(lines), total, "PLACED", self.clock()))
            conn.execute("INSERT INTO ledger(workflow_id,retailer_id,amount,kind) VALUES(?,?,?,'ORDER')",
                         (wf_id, wf["retailer_id"], total))
            conn.execute("UPDATE retailers SET outstanding=outstanding+? WHERE id=?", (total, wf["retailer_id"]))
            for r in wf["resolutions"]:
                if r["kind"] == "PAY_NOW":
                    amt = r["effect"]["collect"]
                    conn.execute("INSERT INTO ledger(workflow_id,retailer_id,amount,kind) VALUES(?,?,?,'COLLECTION')",
                                 (wf_id, wf["retailer_id"], -amt))
                    conn.execute("UPDATE retailers SET outstanding=outstanding-? WHERE id=?", (amt, wf["retailer_id"]))
            self._audit(conn, wf_id, "executor", "ORDER_WRITTEN", {"order_id": order_id, "total": total})
        if self.inject.timeout_after_commit:
            self.inject.timeout_after_commit = False
            raise ExecutorTimeout()                # write landed, caller never saw the response
        return conn.execute("SELECT * FROM orders WHERE workflow_id=?", (wf_id,)).fetchone()

    def _complete(self, conn, wf, order, verified_after_timeout=False):
        with tx(conn):
            wf = self._load(conn, wf["id"])
            self._save(conn, wf, "COMPLETE", why="verified")
            self._audit(conn, wf["id"], "executor", "VERIFIED_COMPLETE", {"order_id": order["id"], "after_timeout": verified_after_timeout})
        orders = conn.execute("SELECT COUNT(*) n FROM orders WHERE workflow_id=?", (wf["id"],)).fetchone()["n"]
        return {"workflow_id": wf["id"], "state": "COMPLETE", "executed": True, "order_id": order["id"], "total": order["total"],
                "orders_for_this_transaction": orders, "verified_after_timeout": verified_after_timeout,
                "readback": {"retailer": self._view(conn, wf)["retailer_name"], "lines": self._view(conn, wf)["lines"],
                             "total": order["total"], "order_id": order["id"], "transaction_id": wf["id"]}}

    def undo_order(self, wf_id, salesman_confirmed):
        if salesman_confirmed is not True:
            raise PolicyError("explicit confirmation required")
        conn = self._c()
        with tx(conn):
            wf = self._load(conn, wf_id)
            if wf["state"] == "UNDONE":
                return {"workflow_id": wf_id, "state": "UNDONE", "idempotent_replay": True}
            self._require_state(wf, "COMPLETE")
            o = conn.execute("SELECT * FROM orders WHERE workflow_id=?", (wf_id,)).fetchone()
            for r in conn.execute("SELECT * FROM reservations WHERE workflow_id=?", (wf_id,)).fetchall():
                conn.execute("UPDATE stock SET reserved=reserved-? WHERE sku_id=?", (r["qty"], r["sku_id"]))
            conn.execute("DELETE FROM reservations WHERE workflow_id=?", (wf_id,))
            for l in conn.execute("SELECT * FROM ledger WHERE workflow_id=?", (wf_id,)).fetchall():
                conn.execute("UPDATE retailers SET outstanding=outstanding-? WHERE id=?", (l["amount"], l["retailer_id"]))
            conn.execute("INSERT INTO ledger(workflow_id,retailer_id,amount,kind) SELECT workflow_id,retailer_id,-SUM(amount),'REVERSAL' "
                         "FROM ledger WHERE workflow_id=? GROUP BY workflow_id,retailer_id", (wf_id,))
            conn.execute("UPDATE orders SET status='CANCELLED' WHERE workflow_id=?", (wf_id,))
            self._save(conn, wf, "UNDONE", why="compensating transaction")
            self._audit(conn, wf_id, "executor", "UNDONE", {"order_id": o["id"]})
        return {"workflow_id": wf_id, "state": "UNDONE", "order_id": o["id"]}
