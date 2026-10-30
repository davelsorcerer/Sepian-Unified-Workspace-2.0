"""End-to-end satellite audio test.

Acts as the browser satellite: connects to the bridge over WSS, sends a
query like the page does, and reports every message type received. Proves
whether Adam's TTS audio now reaches the satellite as playable WAV.
"""
import asyncio
import base64
import json
import ssl
import struct
import wave
import io
import sys

import websockets

BRIDGE = "wss://localhost:8086"


async def main():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    wavs = []
    texts = []
    other = []

    async with websockets.connect(BRIDGE, ssl=ctx) as ws:
        await ws.send(json.dumps({
            "type": "identify", "role": "satellite_browser",
            "id": "test-satellite"
        }))
        print("connected to bridge")

        # Ask something short so TTS is quick.
        await ws.send(json.dumps({
            "type": "satellite_query", "text": "say hello in three words"
        }))
        print("query sent\n")

        try:
            async with asyncio.timeout(75):
                async for msg in ws:
                    if isinstance(msg, (bytes, bytearray)):
                        wavs.append(bytes(msg))
                        if len(wavs) <= 3 or len(wavs) % 10 == 0:
                            print(f"  [audio chunk {len(wavs)}] "
                                  f"{len(msg)} bytes")
                    else:
                        try:
                            d = json.loads(msg)
                        except ValueError:
                            other.append(str(msg)[:60])
                            continue
                        t = d.get("type")
                        if t == "text_response":
                            texts.append(d.get("text", ""))
                            print(f"  [text] {d.get('text','')[:90]}")
                        else:
                            other.append(t)
                            if t in ("audio_start", "audio_end", "status",
                                     "ack", "error"):
                                print(f"  [{t}] {str(d)[:90]}")
        except TimeoutError:
            print("  (no more messages)")

    print(f"\nSUMMARY: {len(wavs)} audio chunks, {len(texts)} text, "
          f"other={sorted(set(other))}")

    if not wavs:
        print("RESULT: NO AUDIO — satellite is still mic-only")
        return 1

    total_pcm = 0
    for i, w in enumerate(wavs):
        with wave.open(io.BytesIO(w), "rb") as f:
            dur = f.getnframes() / f.getframerate()
            total_pcm += f.getnframes()
            if i < 3:
                print(f"  chunk {i}: {f.getnchannels()}ch "
                      f"{f.getframerate()}Hz {f.getsampwidth()*8}bit "
                      f"{dur*1000:.0f}ms")
    print(f"  total audio: {total_pcm/48000:.2f}s across {len(wavs)} chunks")
    print("RESULT: AUDIO RECEIVED and all chunks are valid WAV")
    return 0


sys.exit(asyncio.run(main()))
