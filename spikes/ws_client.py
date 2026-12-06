"""Send a WAV through the local gateway like a browser would. Usage: python spikes/ws_client.py clip.wav [ws_url]
Hard caps: one connection, 45 s wall clock."""
import sys; sys.stdout.reconfigure(encoding="utf-8")
import asyncio, json, time, wave, websockets

async def main(path, url):
    with wave.open(path, "rb") as w:
        pcm = w.readframes(w.getnframes()) + bytes(48000)
    import os
    hdr = {"Cookie": "bk=" + os.environ["BK"]} if os.environ.get("BK") else None
    async with websockets.connect(url, max_size=None, additional_headers=hdr) as ws:
        t0 = time.perf_counter(); t_end = None; first_audio = None; audio = 0
        async def sender():
            nonlocal t_end
            for i in range(0, len(pcm), 3200):
                await ws.send(pcm[i:i+3200]); await asyncio.sleep(0.1)
            t_end = time.perf_counter()
        st = asyncio.create_task(sender())
        try:
            async with asyncio.timeout(45):
                async for m in ws:
                    now = time.perf_counter()
                    if isinstance(m, bytes):
                        audio += len(m)
                        if first_audio is None and t_end: first_audio = now - t_end
                        continue
                    d = json.loads(m); k = d["type"]
                    if k == "tool": print(f"[{now-t0:5.1f}s] TOOL {d['name']} {d['args']} -> {str(d['result'])[:140]}")
                    elif k in ("transcript_in", "transcript_out"): print(f"[{now-t0:5.1f}s] {k}: {d['text']}")
                    elif k == "state": print(f"[{now-t0:5.1f}s] STATE {d['view']['state']} lines={[(l['qty'], l['name']) for l in d['view']['lines']]} total={d['view']['total']}")
                    elif k in ("usage", "ready", "closed"): print(f"[{now-t0:5.1f}s] {d}")
                    if k == "transcript_out" and audio > 100000: break
        except TimeoutError:
            print("(45 s cap reached)")
        print(f"audio_bytes={audio} first_audio_after_end_of_speech={first_audio}")
        await ws.send(json.dumps({"type": "stop"}))
asyncio.run(main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "ws://127.0.0.1:8000/ws/salesman?salesman_id=sm1&lang=mr-IN"))
