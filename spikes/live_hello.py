"""Step 1 spike: one Live session on Vertex AI.
Sends a WAV (16 kHz mono PCM16) of a Marathi order, prints input transcript, first tool call,
first-audio latency and token usage. Usage: python spikes/live_hello.py spikes/marathi_sample.wav [lang]
Everything printed is observed output; nothing here assumes model behaviour."""
import sys; sys.stdout.reconfigure(encoding="utf-8")
import asyncio, os, sys, time, wave
from google import genai
from google.genai import types
import google.genai as _g
import tempfile
from bolkhata.tools import TOOLS, ToolRunner
from bolkhata.seed import seed
from bolkhata.workflow import Engine
_db = os.path.join(tempfile.mkdtemp(), "spike.db"); seed(_db)
RUNNER = ToolRunner(Engine(_db))

MODEL = os.environ.get("LIVE_MODEL", "gemini-live-2.5-flash-native-audio")
LANG = sys.argv[2] if len(sys.argv) > 2 else "mr-IN"


def load_pcm(path):
    with wave.open(path, "rb") as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1 and w.getsampwidth() == 2, \
            f"need 16kHz mono PCM16, got {w.getframerate()} Hz {w.getnchannels()}ch {w.getsampwidth()*8}bit"
        return w.readframes(w.getnframes())


async def main(path):
    client = genai.Client(vertexai=True,
                          project=os.environ["GOOGLE_CLOUD_PROJECT"],
                          location=os.environ.get("GOOGLE_CLOUD_LOCATION", "us-central1"))
    prompt = open(os.path.join(os.path.dirname(__file__), "..", "docs", "SYSTEM_PROMPT.md"), encoding="utf-8").read()
    cfg = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction=prompt,
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        speech_config=types.SpeechConfig(language_code=LANG),
        tools=[types.Tool(function_declarations=TOOLS)],
    )
    pcm = load_pcm(path) + bytes(48000)  # 1.5 s trailing silence so VAD sees end of speech
    print(f"sdk google-genai {_g.__version__} model={MODEL} location={client._api_client.location} lang={LANG}")
    async with client.aio.live.connect(model=MODEL, config=cfg) as s:
        t_send = time.perf_counter()
        step = 3200  # 100 ms
        for i in range(0, len(pcm), step):
            await s.send_realtime_input(audio=types.Blob(data=pcm[i:i+step], mime_type="audio/pcm;rate=16000"))
            await asyncio.sleep(0.1)
        await s.send_realtime_input(audio_stream_end=True)
        t_end = time.perf_counter()
        first_audio = first_tool = None
        in_tx = out_tx = ""
        audio_bytes = 0
        MAX_AUDIO = 24000 * 2 * 20  # cap: 20 s of 24 kHz PCM16 output, then stop
        usage = None; done = False
        for _round in range(6):  # bounded: at most 6 receive rounds
            if done: break
            async for m in s.receive():
                now = time.perf_counter()
                print(f'[{now - t_end:+.2f}s] msg:', [k for k in ('server_content','tool_call','usage_metadata','go_away','setup_complete') if getattr(m,k,None)], flush=True)
                if m.server_content and m.server_content.model_turn:
                    audio_bytes += sum(len(p.inline_data.data) for p in m.server_content.model_turn.parts if p.inline_data)
                    if audio_bytes > MAX_AUDIO:
                        print("STOP: output audio cap reached"); done = True; break
                sc = m.server_content
                if sc:
                    if sc.input_transcription and sc.input_transcription.text:
                        in_tx += sc.input_transcription.text
                    if sc.output_transcription and sc.output_transcription.text:
                        out_tx += sc.output_transcription.text
                    if sc.model_turn and first_audio is None and any(p.inline_data for p in sc.model_turn.parts):
                        first_audio = now - t_end
                    if sc.turn_complete and (first_audio is not None or out_tx):
                        done = True; break
                if m.tool_call:
                    first_tool = first_tool or now - t_end
                    for fc in m.tool_call.function_calls:
                        args = dict(fc.args or {})
                        print(f"[{now - t_end:+.2f}s] TOOL CALL:", fc.name, args, flush=True)
                        if fc.name == "start_order":
                            args["salesman_id"] = "sm1"  # server-side injection, model value ignored
                        out = RUNNER.call(fc.name, args)
                        print("TOOL RESULT:", str(out)[:300])
                        await s.send_tool_response(function_responses=[types.FunctionResponse(
                            id=fc.id, name=fc.name, response=out)])
                if m.usage_metadata:
                    usage = m.usage_metadata
        print(f'audio_bytes={audio_bytes} rounds={_round+1}')
        print("INPUT TRANSCRIPT:", in_tx)
        print("OUTPUT TRANSCRIPT:", out_tx)
        print(f"latency after end of speech: first_tool={first_tool} first_audio={first_audio}")
        print("USAGE:", usage)


asyncio.run(asyncio.wait_for(main(sys.argv[1]), timeout=60))  # hard wall-clock cap, single session, no loops
