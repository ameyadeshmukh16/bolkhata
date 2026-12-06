import importlib
import os
from fastapi.testclient import TestClient


def test_http_flow(tmp_path, monkeypatch):
    monkeypatch.setenv("BOLKHATA_DB", str(tmp_path / "api.db"))
    import bolkhata.api as api
    importlib.reload(api)
    c = TestClient(api.app)
    call = lambda n, a: c.post("/api/tool", json={"name": n, "args": a}).json()
    wf = call("start_order", {"salesman_id": "sm1"})["workflow_id"]
    call("set_retailer", {"workflow_id": wf, "spoken_name": "sai kirana"})
    call("add_or_update_line", {"workflow_id": wf, "spoken_item": "biscuit", "qty": 6})
    v = call("validate_order", {"workflow_id": wf})
    oid = next(o["id"] for o in v["failed_rule"]["options"] if o["kind"] == "OWNER_EXCEPTION")
    assert call("choose_option", {"workflow_id": wf, "option_id": oid})["state"] == "AWAIT_APPROVAL"
    assert c.get("/api/approvals").json()[0]["workflow_id"] == wf
    assert "Approve" in c.get("/approve").text and "workflow console" in c.get("/console").text
    assert c.post(f"/api/approvals/{wf}", json={"approver_id": "sm1", "decision": "approved"}).status_code == 400
    assert c.post(f"/api/approvals/{wf}", json={"decision": "approved"}).json()["state"] == "CONFIRM"
    c.post("/api/inject/timeout_after_commit")
    assert call("confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": True})["state"] == "RETRY_SAFE"
    done = call("confirm_and_execute", {"workflow_id": wf, "salesman_confirmed": True})
    assert done["state"] == "COMPLETE" and done["orders_for_this_transaction"] == 1
    assert any(e["event"] == "VERIFIED_COMPLETE" for e in c.get(f"/api/workflows/{wf}").json()["audit"])


def test_salesman_page_served_and_script_is_valid_js(tmp_path, monkeypatch):
    import re, shutil, subprocess
    monkeypatch.setenv("BOLKHATA_DB", str(tmp_path / "p.db"))
    import bolkhata.api as api
    importlib.reload(api)
    html = TestClient(api.app).get("/salesman").text
    for needle in ("/ws/salesman", "superseded_qty", "getUserMedia", "Raw audio is not stored", "changed to"):
        assert needle in html
    assert "decide_approval" not in html and "approved" not in html.split("<script>")[1]  # page can never approve
    if shutil.which("node"):
        js = re.search(r"<script>(.*)</script>", html, re.S).group(1)
        f = tmp_path / "page.js"; f.write_text(js, encoding="utf-8")
        assert subprocess.run(["node", "--check", str(f)], capture_output=True).returncode == 0
