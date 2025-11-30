import asyncio
import websockets
import sounddevice as sd
import sys
import json

SAMPLE_RATE = 48000
CHANNELS = 1
CHUNK_SIZE = 4096
SERVER_URL = "ws://localhost:5147/ws/transcribe"

async def send_audio(ws):
    loop = asyncio.get_event_loop()
    q = asyncio.Queue()

    def callback(indata, frames, time, status):
        if status: print(status, file=sys.stderr)
        loop.call_soon_threadsafe(q.put_nowait, bytes(indata))

    with sd.InputStream(samplerate=SAMPLE_RATE, channels=CHANNELS, dtype='int16', callback=callback, blocksize=CHUNK_SIZE):
        print(f"Microphone active ({SAMPLE_RATE}Hz)...")
        while True:
            data = await q.get()
            await ws.send(data)

async def receive_text(ws):
    try:
        print("\n--- Live Transcript & Recommendations ---")
        async for message in ws:
            data = json.loads(message)
            if data.get("type") == "transcript":
                sys.stdout.write(f"\r[You]: {data.get('text')}")
                sys.stdout.flush()
            elif data.get("type") == "recommendation":
                print(f"\n\n\033[92m>>> 🤖 TIP: {data.get('text')}\033[0m\n")
    except Exception as e:
        print(f"\nClosed: {e}")

async def main():
    async with websockets.connect(SERVER_URL) as ws:
        await asyncio.gather(send_audio(ws), receive_text(ws))

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass