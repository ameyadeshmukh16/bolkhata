import asyncio
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from bolkhata.access import AccessKey
from bolkhata.live_gateway import register
from test_gateway import FakeSession, call


def make_app(env, key, factory=None):
    app = FastAPI()
    @app.get("/x")
    def x(): return {"ok": True}
    register(app, env.eng, session_factory=factory)
    app.add_middleware(AccessKey, key=key)
    return app


def test_no_key_configured_means_open(env):
    assert TestClient(make_app(env, None)).get("/x").status_code == 200


def test_key_required_for_http_and_sets_cookie(env):
    c = TestClient(make_app(env, "s3cret"), base_url="https://testserver")
    assert c.get("/x").status_code == 401
    assert c.get("/x?key=wrong").status_code == 401
    r = c.get("/x?key=s3cret", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/x"  # the key is stripped from the address bar
    assert "bk=s3cret" in r.headers["set-cookie"]
    assert c.get("/x").status_code == 200  # cookie now carries it


def test_redirect_keeps_other_params_and_leaves_api_alone(env):
    app = make_app(env, "s3cret")
    @app.get("/api/y")
    def y(): return {"ok": True}
    c = TestClient(app, base_url="https://testserver")
    r = c.get("/x?lang=mr&key=s3cret", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/x?lang=mr" and "key" not in r.headers["location"]
    assert c.get("/api/y?key=s3cret").status_code == 200  # API clients are not redirected


def test_websocket_refused_without_key_and_allowed_with_cookie(env):
    async def script(s):
        yield call(1, "start_order")
    async def factory(lang): return FakeSession(script)
    c = TestClient(make_app(env, "s3cret", factory), base_url="https://testserver")
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect("/ws/salesman?salesman_id=sm1"):
            pass
    # explicit header: the test client will not replay a Secure cookie over ws://; browsers do over wss://
    with c.websocket_connect("/ws/salesman?salesman_id=sm1", headers={"cookie": "bk=s3cret"}) as ws:
        assert ws.receive_json()["type"] == "ready"


def test_concurrent_session_cap(env, monkeypatch):
    monkeypatch.setattr("bolkhata.live_gateway.MAX_SESSIONS", 1)
    gate = asyncio.Event()
    async def script(s):
        await gate.wait()
        yield call(1, "start_order")
    async def factory(lang): return FakeSession(script)
    c = TestClient(make_app(env, None, factory))
    with c.websocket_connect("/ws/salesman?salesman_id=sm1") as first:
        assert first.receive_json()["type"] == "ready"
        with c.websocket_connect("/ws/salesman?salesman_id=sm2") as second:
            assert "too many" in second.receive_json()["reason"]
