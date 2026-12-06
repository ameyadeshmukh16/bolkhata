"""Live benchmark (step 7): synthetic speech -> real gateway -> Gemini Live. SMALL sample by design (cost cap).
  python bench/run_live.py [N=10]
Env: BOLKHATA_URL (http/https), BK (access key), GOOGLE_* (Vertex, for TTS), TTS_MODEL (default gemini-2.5-flash-tts).
Speech is synthetic (Gemini TTS), not real salesman audio: latency and accuracy are indicative only.
Judged from the server's own state/audit, not from what the model said. Orders are NOT confirmed: this measures
capture, extraction and tool behaviour, not execution (execution is covered by tests and tool_scenarios.py)."""
import asyncio
import json
import os
import statistics as st
import sys
import time
import wave

import httpx
from array import array
import websockets

sys.stdout.reconfigure(encoding="utf-8")
HERE = os.path.dirname(__file__)
URL = os.environ.get("BOLKHATA_URL", "http://127.0.0.1:8000").rstrip("/")
WS = URL.replace("https://", "wss://").replace("http://", "ws://") + "/ws/salesman?salesman_id=sm1&lang=mr-IN"
HDR = {"Cookie": f"bk={os.environ['BK']}"} if os.environ.get("BK") else {}
TTS_MODEL = os.environ.get("TTS_MODEL", "gemini-2.5-flash-tts")
CACHE = os.path.join(os.environ.get("BENCH_CACHE", HERE), "tts_cache")
CAP_S = 40
# Same utterances as utterances.jsonl, written in Devanagari so TTS pronounces them (romanised text was read badly:
# "atta" dropped, "mith" read as "milk"). Easier than real code-mixed speech: stated in the results.
SPOKEN = {1: "पाटील किराणाला आठ आटा पाठवा", 3: "साई किराणाला पाच मीठ पाठवा", 4: "जोशी प्रोव्हिजनला तीन तेल पाठवा",
          10: "साई किराणाला पाच बिस्किट पाठवा", 11: "साई डिपार्टमेंटलला तीन साखर पाठवा",
          2: "साई किराणा मीठ पाच नाही तीन", 5: "साई डिपार्टमेंटल तेल दहा नाही दोन", 6: "साई किराणा पीठ सात नाही दोन",
          7: "जोशी प्रोव्हिजन ग्लुकोज बिस्किट दोन नाही पाच", 8: "साई किराणा चहा पत्ती तीन नाही आठ"}


def pick(n):
    rows = [json.loads(l) for l in open(os.path.join(HERE, "utterances.jsonl"), encoding="utf-8")]
    plain = [r for r in rows if not r["has_correction"]]
    corr = [r for r in rows if r["has_correction"]]
    h = n // 2
    return plain[: n - h] + corr[:h]


def tts_16k(text, uid):
    """Returns PCM16 16 kHz bytes. Cached on disk so a rerun does not pay for speech again."""
    os.makedirs(CACHE, exist_ok=True)
    p = os.path.join(CACHE, f"{uid}.pcm")
    if os.path.exists(p):
        return open(p, "rb").read()
    from google import genai
    from google.genai import types
    c = genai.Client()
    r = c.models.generate_content(
        model=TTS_MODEL, contents=text,
        config=types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                language_code="mr-IN",
                voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name="Kore")))))
    pcm24 = r.candidates[0].content.parts[0].inline_data.data
    x = array("h"); x.frombytes(pcm24)
    n16 = int(len(x) * 16000 / 24000)
    out = array("h")
    for i in range(n16):  # linear interpolation 24k -> 16k
        pos = i * 1.5
        a = int(pos)
        b = min(a + 1, len(x) - 1)
        out.append(int(x[a] + (x[b] - x[a]) * (pos - a)))
    y = out.tobytes()
    open(p, "wb").write(y)
    return y


async def run_one(pcm):
    pcm = pcm + bytes(48000)  # trailing silence so the server VAD closes the turn
    out = {"wf": None, "tools": [], "tool_ms": [], "first_audio_s": None, "usage": None, "refused": 0, "err": None, "log": []}
    t0 = time.perf_counter()
    t_end = None
    try:
        async with websockets.connect(WS, max_size=None, additional_headers=HDR or None) as ws:
            async def sender():
                nonlocal t_end
                for i in range(0, len(pcm), 3200):
                    await ws.send(pcm[i:i + 3200])
                    await asyncio.sleep(0.1)
                t_end = time.perf_counter()
            st_ = asyncio.create_task(sender())
            audio = 0
            try:
                async with asyncio.timeout(CAP_S):
                    async for m in ws:
                        now = time.perf_counter()
                        if isinstance(m, bytes):
                            audio += len(m)
                            if out["first_audio_s"] is None and t_end:
                                out["first_audio_s"] = now - t_end
                            continue
                        d = json.loads(m)
                        if d["type"] in ("transcript_in", "transcript_out"):
                            out["log"].append(f"{d['type']}: {d['text']}")
                        elif d["type"] == "tool":
                            out["log"].append(f"TOOL {d['name']} {d['args']} -> {str(d.get('result'))[:200]}")
                        if d["type"] == "tool":
                            out["tools"].append(d["name"])
                            r = d.get("result") or {}
                            if "_tool_ms" in r:
                                out["tool_ms"].append(r["_tool_ms"])
                            if d["name"] == "start_order":
                                out["wf"] = r.get("workflow_id")
                            if r.get("invalid_action"):
                                out["refused"] += 1
                        elif d["type"] == "usage":
                            out["usage"] = d
                        # settled: draft exists and model finished speaking a reply
                        if d["type"] == "transcript_out" and t_end and "validate_order" in out["tools"] and audio > 20000:
                            break
            except TimeoutError:
                out["err"] = "cap"
            st_.cancel()
            await ws.send(json.dumps({"type": "stop"}))
    except Exception as e:
        out["err"] = repr(e)
    out["wall_s"] = time.perf_counter() - t0
    return out


def judge(wf, exp):
    if not wf:
        return {"retailer": False, "sku": False, "qty": False, "state": None}
    w = httpx.get(f"{URL}/api/workflows/{wf}", headers=HDR, timeout=30).json()
    ln = w["lines"][0] if w.get("lines") else {}
    rr = w.get("retailer_id")
    wrong = bool((rr and rr != exp["retailer_id"]) or (ln and (ln.get("sku_id") != exp["sku_id"] or ln.get("qty") != exp["qty"])))
    return {"retailer": rr == exp["retailer_id"], "sku": ln.get("sku_id") == exp["sku_id"],
            "qty": ln.get("qty") == exp["qty"], "state": w["state"], "wrong": wrong,
            "orders": sum(1 for e in w.get("audit", []) if e["event"] == "ORDER_WRITTEN")}


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 10
    httpx.post(URL + "/api/reset", headers=HDR, timeout=30)
    rows, total_tok = [], 0
    for r in pick(n):
        pcm = tts_16k(SPOKEN.get(r["id"], r["text"]), f"d{r['id']}")
        o = asyncio.run(run_one(pcm))
        j = judge(o["wf"], r["expected"])
        u = o["usage"] or {}
        tok = u.get("total") or u.get("total_token_count") or 0
        total_tok += tok if isinstance(tok, int) else 0
        ok = j["retailer"] and j["sku"] and j["qty"]
        rows.append((r, o, j, ok))
        print(f"#{r['id']:>2} {'OK ' if ok else 'BAD'} corr={r['has_correction']!s:5} state={j['state']} tools={o['tools']} "
              f"first_audio={o['first_audio_s'] and round(o['first_audio_s'], 1)}s refused={o['refused']} err={o['err']} usage={u}")
        if not ok or os.environ.get("VERBOSE"):
            for line in o["log"]:
                print("    " + line)
        httpx.post(URL + "/api/reset", headers=HDR, timeout=30)  # keep credit state identical for every utterance
    ok = sum(1 for *_, k in rows if k)
    fa = [o["first_audio_s"] for _, o, _, _ in rows if o["first_audio_s"]]
    tm = [m for _, o, _, _ in rows for m in o["tool_ms"]]
    print("\n== SUMMARY (n=%d, synthetic speech, one-shot utterances, unconfirmed) ==" % len(rows))
    print(f"extraction correct (shop+item+qty): {ok}/{len(rows)}")
    wrong = sum(1 for _, _, j, k in rows if not k and j.get("wrong"))
    print(f"  wrong value captured: {wrong}   safe stop (no wrong value, incomplete): {len(rows) - ok - wrong}")
    for tag in (False, True):
        sub = [k for r, _, _, k in rows if r["has_correction"] == tag]
        print(f"  {'with correction' if tag else 'no correction  '}: {sum(sub)}/{len(sub)}")
    print(f"invalid actions refused by server: {sum(o['refused'] for _, o, _, _ in rows)}; orders written: {sum(j.get('orders', 0) for _, _, j, _ in rows)}")
    if fa:
        s = sorted(fa)
        print(f"first audio after end of speech: median {st.median(fa):.1f}s  p95 {s[min(len(s) - 1, int(0.95 * len(s)))]:.1f}s  (n={len(fa)})")
    if tm:
        print(f"tool execution: median {st.median(tm):.1f} ms  max {max(tm):.1f} ms (n={len(tm)})")
    print(f"total tokens reported: {total_tok}")


if __name__ == "__main__":
    main()
