import asyncio
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from bolkhata.db import connect
from bolkhata.live_gateway import Bridge, Ev, LiveSession, register


class FakeWS:
    def __init__(self):
        self.json, self.bytes, self.q = [], [], asyncio.Queue()
    async def send_json(self, d): self.json.append(d)
    async def send_bytes(self, b): self.bytes.append(b)
    async def receive(self): return await self.q.get()


class FakeSession(LiveSession):
    """Scripted model: `script(session)` is an async generator yielding Ev; it can read self.responses."""
    def __init__(self, script):
        self.script, self.responses, self.audio_in, self.closed = script, {}, [], False
    async def send_audio(self, pcm): self.audio_in.append(pcm)
    async def send_tool_response(self, call_id, name, result): self.responses[call_id] = result
    async def events(self):
        async for e in self.script(self):
            yield e
    async def close(self): self.closed = True


def run(env, script, salesman="sm1"):
    ws, sess = FakeWS(), FakeSession(script)
    br = Bridge(env.eng, salesman, sess, ws)
    summary = asyncio.run(br.run())
    return br, ws, sess, summary


def call(i, name, **args): return Ev("tool_call", id=f"c{i}", name=name, args=args)


def test_identity_and_workflow_are_injected_not_trusted(env):
    other = env.eng.start_order("sm2")["workflow_id"]

    async def script(s):
        yield call(1, "start_order", salesman_id="owner1")           # model lies about identity
        wf = s.responses["c1"]["workflow_id"]
        yield call(2, "set_retailer", workflow_id=other, spoken_name="sai kirana")  # model targets someone else's order
        yield call(3, "get_status", workflow_id=other)
        assert s.responses["c3"]["workflow_id"] == wf
    br, ws, sess, summary = run(env, script)
    c = connect(env.db)
    assert c.execute("SELECT salesman_id FROM workflows WHERE id=?", (br.wf_id,)).fetchone()[0] == "sm1"
    assert c.execute("SELECT retailer_id FROM workflows WHERE id=?", (other,)).fetchone()[0] in (None, "")
    assert summary["invalid_actions"] == 0 and sess.closed


def test_model_cannot_approve_or_use_unknown_tools(env):
    async def script(s):
        yield call(1, "start_order")
        yield call(2, "decide_approval", approver_id="owner1", decision="approved")
        yield call(3, "drop_database")
        assert s.responses["c2"]["invalid_action"] and s.responses["c3"]["invalid_action"]
    br, ws, sess, summary = run(env, script)
    assert summary["invalid_actions"] == 2


def test_tool_before_start_and_double_start_refused(env):
    async def script(s):
        yield call(1, "validate_order")
        assert s.responses["c1"]["invalid_action"]
        yield call(2, "start_order")
        yield call(3, "start_order")
        assert s.responses["c3"]["invalid_action"]
    _, _, _, summary = run(env, script)
    assert summary["invalid_actions"] == 2


def test_invented_option_refused_and_hero_flow_resumes_same_txn(env):
    async def script(s):
        yield call(1, "start_order")
        yield call(2, "set_retailer", spoken_name="sai kirana")
        yield call(3, "add_or_update_line", spoken_item="biscuit", qty=5, heard_text="paanch")
        yield call(4, "add_or_update_line", spoken_item="biscuit", qty=6, heard_text="paanch nahi saha")
        assert s.responses["c4"]["superseded_qty"] == 5
        yield call(5, "validate_order")
        opts = s.responses["c5"]["failed_rule"]["options"]
        yield call(6, "choose_option", option_id="CREDIT.WAIVE_ALL.deadbeef")  # invented
        assert s.responses["c6"]["invalid_action"]
        oid = next(o["id"] for o in opts if o["kind"] == "OWNER_EXCEPTION")
        yield call(7, "choose_option", option_id=oid)
        assert s.responses["c7"]["state"] == "AWAIT_APPROVAL"
    br, ws, sess, summary = run(env, script)
    wf = br.wf_id
    assert summary["invalid_actions"] == 1
    # owner approves out of band, the same transaction id continues
    assert env.eng.decide_approval(wf, "owner1", "approved")["state"] == "CONFIRM"
    done = env.eng.confirm_and_execute(wf, True)
    assert done["state"] == "COMPLETE" and done["workflow_id"] == wf
    states = [m["view"]["state"] for m in ws.json if m["type"] == "state"]
    assert "AWAIT_APPROVAL" in states


def test_transcripts_audited_audio_forwarded_no_raw_audio_stored(env):
    async def script(s):
        yield Ev("in_tx", "Sai kirana")          # heard before any workflow exists
        yield call(1, "start_order")
        yield Ev("audio", b"\x01\x02")
        yield Ev("usage", {"prompt": 10, "response": 2, "total": 12})
    br, ws, sess, summary = run(env, script)
    rows = connect(env.db).execute("SELECT event, detail FROM audit WHERE workflow_id=?", (br.wf_id,)).fetchall()
    events = [r["event"] for r in rows]
    assert "TRANSCRIPT_IN" in events and "TOOL_CALL" in events
    assert ws.bytes == [b"\x01\x02"] and summary["usage"]["total"] == 12
    assert not any("\x01" in r["detail"] for r in rows)


def test_tool_call_budget(env, monkeypatch):
    monkeypatch.setattr("bolkhata.live_gateway.MAX_TOOL_CALLS", 2)
    async def script(s):
        yield call(1, "start_order")
        yield call(2, "get_status")
        yield call(3, "get_status")
        assert "budget" in s.responses["c3"]["error"]
    run(env, script)


def test_websocket_endpoint_rejects_unknown_salesman_and_owner(env):
    async def script(s):
        yield call(1, "start_order")
    async def factory(lang): return FakeSession(script)
    app = FastAPI(); register(app, env.eng, session_factory=factory)
    c = TestClient(app)
    for bad in ("nobody", "owner1"):
        with c.websocket_connect(f"/ws/salesman?salesman_id={bad}") as ws:
            assert ws.receive_json()["reason"] == "unknown salesman"
    with c.websocket_connect("/ws/salesman?salesman_id=sm1") as ws:
        assert ws.receive_json()["type"] == "ready"
        ws.send_bytes(b"\x00\x00")
        kinds = []
        for _ in range(2):
            kinds.append(ws.receive_json()["type"])
        assert "tool" in kinds


def test_repeated_identical_quantity_is_not_a_correction(env):
    wf = env.eng.start_order("sm1")["workflow_id"]
    env.eng.set_retailer(wf, "sai kirana")
    env.eng.add_or_update_line(wf, "biscuit", 5, "paanch")
    env.eng.add_or_update_line(wf, "biscuit", 6, "paanch nahi saha")
    again = env.eng.add_or_update_line(wf, "biscuit", 6, "saha")
    assert again["superseded_qty"] is None
    hist = env.eng.get_status(wf)["history"]
    assert [(h["superseded_qty"], h["new_qty"]) for h in hist] == [(5, 6)]


class TextFake(FakeSession):
    def __init__(self, script):
        super().__init__(script); self.texts = []
    async def send_text(self, text): self.texts.append(text)


def test_owner_decision_is_pushed_to_model_as_notice_without_authority(env, monkeypatch):
    monkeypatch.setattr("bolkhata.live_gateway.POLL_S", 0.05)
    async def script(s):
        yield call(1, "start_order")
        yield call(2, "set_retailer", spoken_name="sai kirana")
        yield call(3, "add_or_update_line", spoken_item="biscuit", qty=6, heard_text="saha")
        yield call(4, "validate_order")
        oid = next(o["id"] for o in s.responses["c4"]["failed_rule"]["options"] if o["kind"] == "OWNER_EXCEPTION")
        yield call(5, "choose_option", option_id=oid)
        await asyncio.sleep(0.15)
        assert s.texts == []                                  # nothing before the owner decides
        env.eng.decide_approval(s.wf, "owner1", "approved")   # out of band, like /approve
        await asyncio.sleep(0.3)
        assert len(s.texts) == 1 and "SYSTEM NOTICE" in s.texts[0] and "get_status" in s.texts[0]
        yield Ev("turn_complete")
    ws, sess = FakeWS(), TextFake(script)
    br = Bridge(env.eng, "sm1", sess, ws)
    orig = br.handle_tool
    async def spy(ev):
        await orig(ev); sess.wf = br.wf_id
    br.handle_tool = spy
    asyncio.run(br.run())
    assert any(m["type"] == "approval_notice" for m in ws.json)
    # the notice itself changed nothing: still CONFIRM only because the owner approved
    assert env.eng.get_status(br.wf_id)["state"] == "CONFIRM"


def test_spoken_correction_recovered_from_transcript_when_model_drops_it(env):
    async def script(s):
        yield Ev("in_tx", "Sai kirana stores, Sathi 5 biscuit nahin, 6 box")
        yield call(1, "start_order")
        yield call(2, "set_retailer", spoken_name="sai kirana")
        yield call(3, "add_or_update_line", spoken_item="biscuit", qty=6, heard_text="saha")  # model dropped the 5
        assert s.responses["c3"]["superseded_qty"] == 5
    run(env, script)


def test_reply_language_is_fixed_by_the_page_choice():
    from bolkhata.live_gateway import build_prompt
    assert "REPLY LANGUAGE: Marathi" in build_prompt("mr-IN")
    assert "REPLY LANGUAGE: Hindi" in build_prompt("hi-IN")
    assert "used last" not in build_prompt("mr-IN")


def test_refused_model_calls_are_persisted_in_the_audit(env):
    async def script(s):
        yield call(1, "start_order")
        yield call(2, "decide_approval", approver_id="owner1", decision="approved")
    br, ws, sess, summary = run(env, script)
    rows = connect(env.db).execute("SELECT event, detail FROM audit WHERE workflow_id=?", (br.wf_id,)).fetchall()
    refused = [r for r in rows if r["event"] == "MODEL_CALL_REFUSED"]
    assert len(refused) == 1 and "decide_approval" in refused[0]["detail"]
