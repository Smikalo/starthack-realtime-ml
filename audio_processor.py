import asyncio
import json
import logging
import sys
import time
import traceback
import re
from typing import AsyncGenerator, Any, List, Dict, Optional
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from amazon_transcribe.client import TranscribeStreamingClient
from amazon_transcribe.handlers import TranscriptResultStreamHandler
from amazon_transcribe.model import TranscriptEvent
import boto3
import asyncpg
from botocore.config import Config

# --- CONFIGURATION & LOGGING ---
sys.stdout.reconfigure(line_buffering=True)

router = APIRouter()
# CHANGED: Matched to your .env
REGION = "eu-west-1"
SAMPLE_RATE = 48000
MAX_AWS_CHUNK_SIZE = 32 * 1024  # 32 KB Safety Limit for AWS

# Bedrock Client
bedrock_runtime = boto3.client(
    "bedrock-runtime",
    region_name=REGION,
    # CHANGED: Increased to 20s to fix the ReadTimeout errors you saw
    config=Config(read_timeout=20, connect_timeout=10, retries={'max_attempts': 0})
)


# --- SHARED STATE MANAGEMENT ---

class ConversationManager:
    """Thread-safe Singleton to store conversation history."""

    def __init__(self):
        self.history: List[Dict[str, Any]] = []
        self.lock = asyncio.Lock()

    async def add_transcript(self, speaker: str, text: str):
        async with self.lock:
            entry = {"speaker": speaker, "text": text, "timestamp": time.time()}
            self.history.append(entry)
            if len(self.history) > 50:
                self.history.pop(0)
            print(f"[GLOBAL STATE] Added {speaker}: '{text}'", flush=True)

    async def get_recent_context(self, seconds: int = 15) -> str:
        async with self.lock:
            now = time.time()
            cutoff = now - seconds
            relevant = [x for x in self.history if x['timestamp'] >= cutoff]
            if not relevant: return ""
            return "\n".join([f"{x['speaker']}: {x['text']}" for x in relevant])


conversation_manager = ConversationManager()


# --- HELPER CLASSES ---

class ChunkSlicer:
    @staticmethod
    async def send_safely(stream, chunk: bytes, log_tag: str):
        if not isinstance(chunk, bytes): return
        total = len(chunk)
        for i in range(0, total, MAX_AWS_CHUNK_SIZE):
            slice_data = chunk[i: i + MAX_AWS_CHUNK_SIZE]
            try:
                await stream.input_stream.send_audio_event(audio_chunk=slice_data)
            except Exception as e:
                print(f"{log_tag} ❌ AWS Write Error: {e}", flush=True)
                raise e


class WebSocketAudioProvider:
    def __init__(self, websocket: WebSocket, log_tag: str):
        self.websocket = websocket
        self.log_tag = log_tag
        self.first_chunk_checked = False

    async def mic_stream(self) -> AsyncGenerator[bytes, None]:
        chunk_count = 0
        try:
            while True:
                message = await self.websocket.receive()
                if message["type"] == "websocket.disconnect":
                    print(f"{self.log_tag} Client disconnected.", flush=True)
                    break
                data = message.get("bytes")
                if not data: continue

                # Diagnostic logs
                chunk_count += 1
                if not self.first_chunk_checked:
                    print(f"{self.log_tag} First Chunk: {len(data)} bytes.", flush=True)
                    self.first_chunk_checked = True

                yield data
        except WebSocketDisconnect:
            print(f"{self.log_tag} Disconnected.", flush=True)
        except Exception as e:
            print(f"{self.log_tag} ❌ Input Error: {e}", flush=True)


class TranscriptionHandler(TranscriptResultStreamHandler):
    def __init__(self, stream, websocket: WebSocket, speaker_name: str, log_tag: str):
        super().__init__(stream)
        self.websocket = websocket
        self.speaker_name = speaker_name
        self.log_tag = log_tag

    async def handle_transcript_event(self, transcript_event: TranscriptEvent):
        for result in transcript_event.transcript.results:
            if not result.alternatives: continue
            text = result.alternatives[0].transcript
            is_partial = result.is_partial

            if not is_partial:
                print(f"{self.log_tag} 📝 Final: '{text}'", flush=True)
                await conversation_manager.add_transcript(self.speaker_name, text)

            try:
                await self.websocket.send_text(json.dumps({
                    "type": "transcript",
                    "speaker": self.speaker_name,
                    "text": text,
                    "is_partial": is_partial
                }))
            except:
                break


# --- ANALYST LOGIC ---

def _invoke_bedrock_sync(body: str):
    return bedrock_runtime.invoke_model(
        modelId="openai.gpt-oss-120b-1:0",
        contentType="application/json",
        accept="application/json",
        body=body
    )


async def run_analyst_loop(websocket: WebSocket, log_tag: str):
    """
    Background task that sends suggestions to the provided websocket.
    """
    print(f"{log_tag} 🧠 Analyst Loop Started.", flush=True)

    # 1. Fetch Goal
    from main import get_pool
    try:
        pool = await get_pool()
        row = await pool.fetchrow(
            "SELECT strategy FROM negotiation WHERE status = 'active' ORDER BY created_at DESC LIMIT 1")
        goal = row['strategy'] if row else "Negotiate the best possible price."
    except Exception:
        goal = "Negotiate effectively."

    loop = asyncio.get_running_loop()

    try:
        while True:
            await asyncio.sleep(10)  # Analysis Interval

            context = await conversation_manager.get_recent_context(seconds=15)
            if not context or len(context) < 10:
                continue

            print(f"{log_tag} 🤔 Analyzing...", flush=True)
            prompt = f"Role: Tactical Coach. Goal: {goal}. Transcript:\n{context}\nInstruction: Provide ONE short, direct tactical instruction (3-6 words) for the user. No explanations."

            body = json.dumps({
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": 1000,
                "temperature": 0.6
            })

            try:
                response = await loop.run_in_executor(None, _invoke_bedrock_sync, body)
                result = json.loads(response["body"].read())
                raw = result["choices"][0]["message"]["content"]
                suggestion = re.sub(r'<reasoning>.*?</reasoning>', '', raw, flags=re.DOTALL).strip()

                if suggestion:
                    print(f"{log_tag} 💡 Suggestion: {suggestion}", flush=True)
                    await websocket.send_text(json.dumps({
                        "type": "suggestion",
                        "text": suggestion,
                        "timestamp": time.time()
                    }))
            except Exception as e:
                print(f"{log_tag} ❌ Bedrock Error: {e}", flush=True)
                if "send" in str(e) or "close" in str(e): break

    except asyncio.CancelledError:
        print(f"{log_tag} 🛑 Analyst Loop Cancelled.", flush=True)
    except Exception as e:
        print(f"{log_tag} ❌ Analyst Critical: {e}", flush=True)


# --- WEBSOCKET HANDLERS ---

async def _handle_audio_connection(websocket: WebSocket, speaker_name: str, log_tag: str, enable_analyst: bool = False):
    await websocket.accept()
    print(f"{log_tag} Connected. Speaker: {speaker_name}", flush=True)

    client = TranscribeStreamingClient(region=REGION)
    provider = WebSocketAudioProvider(websocket, log_tag)

    # Start Analyst if requested (Attached to MIC socket)
    analyst_task = None
    if enable_analyst:
        analyst_task = asyncio.create_task(run_analyst_loop(websocket, f"{log_tag}-AI"))

    try:
        stream = await client.start_stream_transcription(
            language_code="en-US", media_sample_rate_hz=SAMPLE_RATE, media_encoding="pcm"
        )
        handler = TranscriptionHandler(stream.output_stream, websocket, speaker_name, log_tag)

        async def write_loop():
            try:
                async for chunk in provider.mic_stream():
                    await ChunkSlicer.send_safely(stream, chunk, log_tag)
            finally:
                await stream.input_stream.end_stream()

        await asyncio.gather(write_loop(), handler.handle_events())
    except Exception as e:
        if "ConnectionClosed" not in str(type(e)):
            print(f"{log_tag} ❌ Error: {e}", flush=True)
    finally:
        if analyst_task: analyst_task.cancel()
        print(f"{log_tag} Closed.", flush=True)


@router.websocket("/ws/mic")
async def websocket_mic(websocket: WebSocket):
    # ENABLE ANALYST HERE so clients connecting only to Mic still get suggestions
    await _handle_audio_connection(websocket, "User", "[MIC]", enable_analyst=True)


@router.websocket("/ws/system")
async def websocket_system(websocket: WebSocket):
    await _handle_audio_connection(websocket, "Opponent", "[SYS]", enable_analyst=False)


@router.websocket("/ws/suggestions")
async def websocket_analyst(websocket: WebSocket):
    await websocket.accept()
    # Standalone analyst endpoint
    await run_analyst_loop(websocket, "[ANALYST-SOLO]")