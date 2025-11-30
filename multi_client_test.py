import asyncio
import websockets
import sounddevice as sd
import json

SERVER = "ws://3.77.202.1:5147"

# AUDIO CONFIG (Must match server)
RATE = 48000
CHANNELS = 1
DTYPE = 'int16'
BLOCKSIZE = 4096


async def stream_audio(endpoint):
    uri = f"{SERVER}{endpoint}"
    async with websockets.connect(uri) as ws:
        loop = asyncio.get_event_loop()
        queue = asyncio.Queue()

        def callback(indata, frames, time, status):
            loop.call_soon_threadsafe(queue.put_nowait, bytes(indata))

        # Start Recording
        with sd.InputStream(samplerate=RATE, channels=CHANNELS, dtype=DTYPE,
                            blocksize=BLOCKSIZE, callback=callback):
            while True:
                data = await queue.get()
                await ws.send(data)  # Send Binary

                # Check for transcripts (optional, can be done in parallel task)
                try:
                    msg = await asyncio.wait_for(ws.recv(), timeout=0.01)
                    print(msg)
                except:
                    pass


async def listen_analyst():
    async with websockets.connect(f"{SERVER}/ws/suggestions") as ws:
        async for msg in ws:
            print(f"🧠 AI ADVICE: {msg}")


# Run both (simulating mic + analyst)
async def main():
    await asyncio.gather(
        stream_audio("/ws/mic"),
        listen_analyst()
    )


if __name__ == "__main__":
    asyncio.run(main())