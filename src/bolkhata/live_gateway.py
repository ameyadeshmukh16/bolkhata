"""Voice gateway: bridges a browser mic WebSocket to a Gemini Live session.

Trust boundary (see CLAUDE.md rules 3, 5, 6):
- The model may only call tools in tools.TOOLS, executed through ToolRunner.
- salesman_id is injected here from the authenticated connection. Any model value is discarded.
- workflow_id is owned by this session. The model cannot touch another workflow.
- Raw audio is never stored. Only transcripts and tool actions are audited.

The Live session is behind a tiny adapter (`LiveSession`) so the bridge is testable without Gemini.
Wire protocol with the browser:
  client -> server: binary = PCM16 mono 16 kHz; text JSON {"type":"stop"}
  server -> client: binary = PCM16 mono 24 kHz model audio; text JSON events:
    {"type":"ready","salesman_id":..}, {"type":"transcript_in"|"transcript_out","text":..},
    {"type":"tool","name":..,"args":..,"result":..,"ms":..}, {"type":"state","view":..},
    {"type":"interrupted"}, {"type":"usage",...}, {"type":"closed","reason":..}
"""
import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field

from . import numbers as nums
from .db import connect
from .tools import MODEL_TOOLS, TOOLS, ToolRunner
from .workflow import Engine

MAX_SESSION_SECONDS = int(os.environ.get("BOLKHATA_MAX_SESSION_S", "300"))
MAX_SESSIONS = int(os.environ.get("BOLKHATA_MAX_SESSIONS", "3"))
POLL_S =float(os.environ.get("BOLKHATA_APPROVAL_POLL_S", "1.0"))
MAX_TOOL_CALLS = int(os.environ.get("BOLKHATA_MAX_TOOL_CALLS", "60"))
log = logging.getLogger("uvicorn.error")
LANG_NAMES = {"mr-IN": "Marathi", "hi-IN": "Hindi", "en-IN": "English"}


def build_prompt(language):
    """System prompt plus a fixed reply language chosen by the user on the page, so the model does not drift
    when the transcript is noisy or the salesman mixes words from other languages."""
    base = open(SYSTEM_PROMPT_PATH, encoding="utf-8").read()
    name = LANG_NAMES.get(language, "Marathi")
    return base + (f"\n\nREPLY LANGUAGE: {name}. Always speak and write your replies in {name}, in Devanagari where the "
                   f"language uses it. Do not switch language even if the salesman mixes in Hindi or English words. "
                   f"Product and shop names may stay as they are.")
SYSTEM_PROMPT_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "docs", "SYSTEM_PROMPT.md")


# ---------- events from a Live session, normalised ----------
@dataclass
class Ev:
    kind: str  # audio | in_tx | out_tx | tool_call | interrupted | turn_complete | usage
    data: object = None
    id: str = ""
    name: str = ""
    args: dict = field(default_factory=dict)


class LiveSession:
    """Adapter interface. Real: GenaiLive. Tests: scripted fake."""
    async def send_audio(self, pcm: bytes): ...
    async def send_tool_response(self, call_id: str, name: str, result: dict): ...
    async def send_text(self, text: str): ...  # out-of-band system notice, not user speech
    def events(self):  # async iterator of Ev, runs until the session closes
        ...
    async def close(self): ...


class GenaiLive(LiveSession):
    """google-genai Live on Vertex AI. Config fields were verified against the installed SDK (3.7.0)."""
    def __init__(self, model=None, language="mr-IN"):
        self.model = model or os.environ.get("LIVE_MODEL", "gemini-live-2.5-flash-native-audio")
        self.language = language
        self._cm = self._s = None

    async def open(self):
        from google import genai
        from google.genai import types
        self._types = types
        client = genai.Client(vertexai=True, project=os.environ["GOOGLE_CLOUD_PROJECT"],
                              location=os.environ.get("GOOGLE_CLOUD_LOCATION", "us-central1"))
        prompt = build_prompt(self.language)
        cfg = types.LiveConnectConfig(
            response_modalities=["AUDIO"], system_instruction=prompt,
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            speech_config=types.SpeechConfig(language_code=self.language),
            tools=[types.Tool(function_declarations=TOOLS)])
        self._cm = client.aio.live.connect(model=self.model, config=cfg)
        self._s = await self._cm.__aenter__()

    async def send_audio(self, pcm):
        await self._s.send_realtime_input(audio=self._types.Blob(data=pcm, mime_type="audio/pcm;rate=16000"))

    async def send_text(self, text):
        await self._s.send_realtime_input(text=text)

    async def send_tool_response(self, call_id, name, result):
        await self._s.send_tool_response(function_responses=[
            self._types.FunctionResponse(id=call_id, name=name, response=result)])

    async def events(self):
        while True:  # receive() ends at each turn_complete; keep listening
            async for m in self._s.receive():
                sc = m.server_content
                if sc:
                    if sc.interrupted:
                        yield Ev("interrupted")
                    if sc.input_transcription and sc.input_transcription.text:
                        yield Ev("in_tx", sc.input_transcription.text)
                    if sc.output_transcription and sc.output_transcription.text:
                        yield Ev("out_tx", sc.output_transcription.text)
                    if sc.model_turn:
                        for p in sc.model_turn.parts:
                            if p.inline_data and p.inline_data.data:
                                yield Ev("audio", p.inline_data.data)
                    if sc.turn_complete:
                        yield Ev("turn_complete")
                if m.tool_call:
                    for fc in m.tool_call.function_calls:
                        yield Ev("tool_call", id=fc.id, name=fc.name, args=dict(fc.args or {}))
                if m.usage_metadata:
                    u = m.usage_metadata
                    yield Ev("usage", {"prompt": u.prompt_token_count, "response": u.response_token_count,
                                       "total": u.total_token_count})

    async def close(self):
        if self._cm:
            await self._cm.__aexit__(None, None, None)


# ---------- the bridge ----------
class Bridge:
    """One browser connection <-> one Live session. `ws` needs send_json, send_bytes, receive()."""
    def __init__(self, engine: Engine, salesman_id: str, session: LiveSession, ws, clock=time.monotonic):
        self.engine, self.salesman_id, self.session, self.ws, self.clock = engine, salesman_id, session, ws, clock
        self.runner = ToolRunner(engine)  # per-session counters
        self.wf_id = None
        self.pending_tx = []  # transcripts heard before a workflow exists
        self.tool_calls = 0
        self.usage = {}
        self.t0 = clock()
        self.utterance = ""  # rolling input transcript, used only to recover a spoken correction

    # -- identity and workflow ownership are enforced here, never by the model --
    def sanitise(self, name, args):
        args = dict(args or {})
        args.pop("salesman_id", None)
        args.pop("workflow_id", None)
        if name == "add_or_update_line" and isinstance(args.get("qty"), int):
            if nums.spoken_correction(args.get("heard_text", ""), args["qty"]) is None                     and nums.spoken_correction(self.utterance, args["qty"]) is not None:
                args["heard_text"] = self.utterance  # model dropped the earlier number; transcript still has it
            self.utterance = ""
        if name == "start_order":
            args["salesman_id"] = self.salesman_id
        elif self.wf_id:
            args["workflow_id"] = self.wf_id
        return args

    def audit(self, event, detail):
        if not self.wf_id:
            self.pending_tx.append((event, detail))
            return
        conn = connect(self.engine.db_path)
        with conn:
            for ev, d in self.pending_tx + [(event, detail)]:
                self.engine._audit(conn, self.wf_id, "model-io", ev, d)
        self.pending_tx = []

    async def handle_tool(self, ev: Ev):
        self.tool_calls += 1
        if self.tool_calls > MAX_TOOL_CALLS:
            out = {"error": "tool call budget exhausted for this session", "invalid_action": True}
        elif ev.name not in MODEL_TOOLS:
            out = self.runner.call(ev.name, {})  # counts the invalid action, executes nothing
        elif ev.name != "start_order" and not self.wf_id:
            self.runner.invalid_actions += 1
            out = {"error": "no order started yet; call start_order first", "invalid_action": True}
        elif ev.name == "start_order" and self.wf_id:
            self.runner.invalid_actions += 1
            out = {"error": f"order {self.wf_id} already in progress; cancel it first", "invalid_action": True}
        else:
            t = time.perf_counter()
            args = self.sanitise(ev.name, ev.args)
            out = await asyncio.to_thread(self.runner.call, ev.name, args)
            out["_tool_ms"] = round((time.perf_counter() - t) * 1000, 1)
            if ev.name == "start_order" and "workflow_id" in out:
                self.wf_id = out["workflow_id"]
            self.audit("TOOL_CALL", {"name": ev.name, "args": args, "state": out.get("state")})
        if out.get("invalid_action"):  # persist refusals so a run can be audited for invalid actions
            self.audit("MODEL_CALL_REFUSED", {"tool": ev.name, "args": ev.args, "why": str(out.get("error"))[:200]})
        await self.session.send_tool_response(ev.id, ev.name, out)
        await self.ws.send_json({"type": "tool", "name": ev.name, "args": ev.args, "result": out})
        if self.wf_id:
            try:
                view = await asyncio.to_thread(self.engine.get_status, self.wf_id)
                await self.ws.send_json({"type": "state", "view": view})
            except Exception as e:  # status is advisory for the UI
                await self.ws.send_json({"type": "state_error", "error": str(e)})

    async def model_to_client(self):
        n_audio_in = 0
        async for ev in self.session.events():
            if ev.kind != "audio":
                log.info("live event %s %s", ev.kind, (ev.name or "") + " " + str(ev.data or ev.args or "")[:120])
            if self.clock() - self.t0 > MAX_SESSION_SECONDS:
                await self.ws.send_json({"type": "closed", "reason": "session time budget reached"})
                return
            if ev.kind == "audio":
                await self.ws.send_bytes(ev.data)
            elif ev.kind in ("in_tx", "out_tx"):
                await self.ws.send_json({"type": "transcript_in" if ev.kind == "in_tx" else "transcript_out", "text": ev.data})
                if ev.kind == "in_tx":
                    self.utterance = (self.utterance + " " + ev.data)[-300:]
                    self.audit("TRANSCRIPT_IN", {"text": ev.data})
            elif ev.kind == "tool_call":
                await self.handle_tool(ev)
            elif ev.kind == "interrupted":
                await self.ws.send_json({"type": "interrupted"})
            elif ev.kind == "usage":
                self.usage = ev.data
                await self.ws.send_json({"type": "usage", **ev.data})

    async def watch_approval(self):
        """Tell the model when the owner decides. The notice carries no authority: the model must call get_status,
        and only the rules engine and the owner's recorded decision change anything."""
        last = None
        while True:
            await asyncio.sleep(POLL_S)
            if not self.wf_id:
                continue
            try:
                state = (await asyncio.to_thread(self.engine.get_status, self.wf_id))["state"]
            except Exception:
                continue
            if last == "AWAIT_APPROVAL" and state != "AWAIT_APPROVAL":
                msg = (f"[SYSTEM NOTICE, not the salesman speaking] The owner has decided on order {self.wf_id}. "
                       "Call get_status now and tell the salesman exactly what it returns.")
                self.audit("APPROVAL_NOTICE_SENT", {"state": state})
                await self.session.send_text(msg)
                await self.ws.send_json({"type": "approval_notice", "state": state})
            last = state

    async def client_to_model(self):
        while True:
            msg = await self.ws.receive()
            if msg.get("type") == "websocket.disconnect":
                return
            if msg.get("bytes"):
                self.audio_chunks = getattr(self, "audio_chunks", 0) + 1
                if self.audio_chunks in (1, 50, 500):
                    log.info("mic chunks received from browser: %d (%d bytes each)", self.audio_chunks, len(msg["bytes"]))
                await self.session.send_audio(msg["bytes"])
            elif msg.get("text"):
                try:
                    if json.loads(msg["text"]).get("type") == "stop":
                        return
                except ValueError:
                    pass

    async def run(self):
        await self.ws.send_json({"type": "ready", "salesman_id": self.salesman_id})
        tasks = [asyncio.create_task(self.model_to_client()), asyncio.create_task(self.client_to_model())]
        watcher = asyncio.create_task(self.watch_approval())
        try:
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            for t in done:
                t.result()
        finally:
            for t in tasks + [watcher]:
                t.cancel()
            await self.session.close()
        return {"workflow_id": self.wf_id, "invalid_actions": self.runner.invalid_actions,
                "tool_calls": self.tool_calls, "usage": self.usage}


def register(app, engine: Engine, session_factory=None):
    """Mount /ws/salesman. Authentication is out of scope for the prototype: the salesman comes from the
    query string and must be an existing salesman user. The model never supplies it."""
    from fastapi import WebSocket
    active = {"n": 0}

    async def default_factory(language):
        s = GenaiLive(language=language)
        await s.open()
        return s

    @app.websocket("/ws/salesman")
    async def ws_salesman(ws: WebSocket, salesman_id: str = "sm1", lang: str = "mr-IN"):
        conn = connect(engine.db_path)
        row = conn.execute("SELECT role FROM users WHERE id=?", (salesman_id,)).fetchone()
        await ws.accept()
        if not row or row["role"] != "salesman":
            await ws.send_json({"type": "closed", "reason": "unknown salesman"})
            await ws.close()
            return
        if active["n"] >= MAX_SESSIONS:  # spend guard: each session is a paid Gemini Live session
            await ws.send_json({"type": "closed", "reason": "too many voice sessions open, try again shortly"})
            await ws.close()
            return
        active["n"] += 1
        try:
            session = await (session_factory or default_factory)(lang)
            await Bridge(engine, salesman_id, session, ws).run()
        except Exception as e:
            await ws.send_json({"type": "closed", "reason": f"gateway error: {type(e).__name__}"})
        finally:
            active["n"] -= 1
            try:
                await ws.close()
            except Exception:
                pass
