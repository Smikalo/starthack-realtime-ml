import asyncio
import websockets
import sounddevice as sd
import sys
import json

SAMPLE_RATE = 48000
CHANNELS = 1
CHUNK_SIZE = 4096
# Replace with your EC2 IP if testing remotely
HOST = "3.77.202.1"
PORT = "5147"


async def mic_stream(ws):
    loop = asyncio.get_event_loop()
    q = asyncio.Queue()

    def callback(indata, frames, time, status):
        loop.call_soon_threadsafe(q.put_nowait, bytes(indata))

    with sd.InputStream(samplerate=SAMPLE_RATE, channels=CHANNELS, dtype='int16', callback=callback):
        print("🎤 Mic Active. Speaking to server...")
        while True:
            data = await q.get()
            await ws.send(data)


async def listen(ws, label):
    try:
        async for msg in ws:
            data = json.loads(msg)
            if data['type'] == 'transcript':
                print(f"[{label}] {data['speaker']}: {data['text']}")
            elif data['type'] == 'suggestion':
                print(f"\n🚀 SUGGESTION: {data['text']}\n")
    except Exception:
        pass


async def main():
    uri_mic = f"ws://{HOST}:{PORT}/ws/mic"
    uri_suggestions = f"ws://{HOST}:{PORT}/ws/suggestions"

    print(f"Connecting to {uri_mic}...")

    # We connect to BOTH to prove they both work,
    # but now /ws/mic also returns suggestions.
    async with websockets.connect(uri_mic) as ws_mic, \
            websockets.connect(uri_suggestions) as ws_sugg:
        print("✅ Connected!")
        await asyncio.gather(
            mic_stream(ws_mic),
            listen(ws_mic, "MIC-SOCKET"),
            listen(ws_sugg, "SUGG-SOCKET")
        )


if __name__ == "__main__":
    asyncio.run(main())