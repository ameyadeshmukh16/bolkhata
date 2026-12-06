"""Convert any audio file to 16 kHz mono PCM16 WAV. Usage: python spikes/to_wav16k.py in.mp3 out.wav"""
import sys, wave, av
src, dst = sys.argv[1:3]
rs = av.AudioResampler(format="s16", layout="mono", rate=16000)
buf = bytearray()
with av.open(src) as c:
    for f in c.decode(audio=0):
        for o in rs.resample(f):
            buf += bytes(o.planes[0])[: o.samples * 2]
    for o in rs.resample(None):
        buf += bytes(o.planes[0])[: o.samples * 2]
with wave.open(dst, "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(bytes(buf))
print(f"{dst}: {len(buf)/32000:.1f}s")
