"""
Xenon Sender with Audio Streaming (Async Version)
- Replaces SepianXenonSender in sepianai.py
- Sends visemes + audio chunks to SepianLink server via WebSocket (WSS)
- Handles audio chunking and timing
"""
import asyncio
import threading
import time
import json
import base64
import tempfile
import os
import subprocess
import logging
import ssl

logger = logging.getLogger('XenonSender')
# sepianai.py never calls logging.basicConfig(), so without a handler every
# message here is discarded and a dead audio link looks identical to a
# healthy one. Attach stdout (the app's stdout goes to launch_logs/).
if not logger.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("[XENON] %(levelname)s: %(message)s"))
    logger.addHandler(_h)
    logger.setLevel(logging.INFO)
    logger.propagate = False
DEFAULT_XENON_URL = os.environ.get("XENON_URL", "wss://127.0.0.1:8085")

class XenonAudioSender:
    """Sends visemes AND audio to SepianLink server via WebSocket (async)"""
    
    def __init__(self, url=DEFAULT_XENON_URL, sample_rate=48000):
        logger.info(f"[XenonAudioSender] __init__ called with url={url}")
        self.url = url
        self.ws = None
        self.lock = threading.Lock()
        self.sample_rate = sample_rate
        self._message_handler = None
        self._stop_event = threading.Event()
        self._loop = None
        self._thread = None
        self._connected = threading.Event()
        self._ping_task = None
        self._receiver_task = None
        
        # Audio streaming config
        self.chunk_duration_ms = 100  # Send audio in 100ms chunks
        self.chunk_samples = int(sample_rate * self.chunk_duration_ms / 1000)
        self.chunk_bytes = self.chunk_samples * 2  # 16-bit mono
        
        # Start the async event loop in a background thread
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="xenon-async-loop")
        self._thread.start()
        # Wait for connection
        self._connected.wait(timeout=10)

    def _run_loop(self):
        """Run the asyncio event loop in a background thread"""
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._async_main())
        except Exception as e:
            logger.error(f"[Xenon] Async loop error: {e}")
        finally:
            self._loop.close()

    async def _async_main(self):
        """Main async routine.

        Keeps the loop alive for the lifetime of the sender.

        This used to be `await self._stop_event.wait()`, but _stop_event is
        a threading.Event whose wait() returns a bool — awaiting it raised
        "object bool can't be used in 'await' expression", which killed the
        loop right after connecting. Every later send then failed silently
        (run_coroutine_threadsafe against a closed loop), so the satellite
        never heard a single TTS chunk. Poll instead.
        """
        await self._connect()
        while not self._stop_event.is_set():
            await asyncio.sleep(0.25)

    async def _connect(self):
        """Connect to SepianLink server with TLS"""
        logger.info(f"[XenonAudioSender] Connecting to {self.url}")
        try:
            # Create SSL context for WSS
            ssl_context = ssl.create_default_context()
            ssl_context.check_hostname = False
            ssl_context.verify_mode = ssl.CERT_NONE
            
            self.ws = await asyncio.wait_for(
                __import__('websockets').connect(self.url, ssl=ssl_context),
                timeout=10
            )
            logger.info(f"[Xenon] Connected to {self.url}")
            
            # Send identify message as sender
            await self.ws.send(json.dumps({
                "type": "identify",
                "role": "sender",
                "id": "sepian-main"
            }))
            logger.info("[Xenon] Identified as sender")
            
            self._connected.set()
            
            # Start ping task and receiver task - keep references to prevent GC
            self._ping_task = asyncio.create_task(self._ping_loop())
            self._receiver_task = asyncio.create_task(self._receiver_loop())
            
        except Exception as e:
            logger.error(f"[Xenon] Connection failed: {e}")
            self._connected.set()  # Don't block forever
            self.ws = None

    async def _safe_send(self, msg: str) -> bool:
        """Safely send a message, reconnecting if needed"""
        with self.lock:
            if not self.ws:
                await self._connect()
            if not self.ws:
                return False
            try:
                await self.ws.send(msg)
                return True
            except Exception as e:
                logger.error(f"[Xenon] Send failed: {e}")
                self.ws = None
                # Retry once
                await self._connect()
                if self.ws:
                    try:
                        await self.ws.send(msg)
                        return True
                    except Exception as e2:
                        logger.error(f"[Xenon] Retry send failed: {e2}")
                        self.ws = None
                return False

    def _safe_send_sync(self, msg: str) -> bool:
        """Thread-safe sync wrapper for _safe_send"""
        if not self._loop:
            return False
        future = asyncio.run_coroutine_threadsafe(self._safe_send(msg), self._loop)
        try:
            return future.result(timeout=5)
        except Exception as e:
            logger.error(f"[Xenon] Sync send failed: {e}")
            return False
    
    async def _ping_loop(self):
        """Send periodic pings for keepalive"""
        while not self._stop_event.is_set():
            if self.ws:
                msg = json.dumps({'type': 'ping', 'server_time': time.time()})
                try:
                    await self.ws.send(msg)
                except Exception:
                    break
            await asyncio.sleep(5)
    
    def send_viseme(self, viseme_id: str):
        """Send viseme ID to all clients via server"""
        def _send():
            msg = json.dumps({'type': 'viseme', 'id': viseme_id})
            self._safe_send_sync(msg)
        threading.Thread(target=_send, daemon=True).start()

    def send_text_response(self, text: str):
        """Send response text so the satellite bridge can speak it"""
        def _send():
            msg = json.dumps({
                'type': 'text_response',
                'text': text,
                'timestamp': time.time(),
            })
            self._safe_send_sync(msg)
        threading.Thread(target=_send, daemon=True).start()
    
    def send_audio_start(self, duration: float, server_timestamp: float = None):
        """Signal audio playback start"""
        if server_timestamp is None:
            server_timestamp = time.time() + 0.05
        def _send():
            msg = json.dumps({
                'type': 'broadcast_audio_start',
                'duration': duration,
                'server_timestamp': server_timestamp,
                'sample_rate': self.sample_rate
            })
            self._safe_send_sync(msg)
        threading.Thread(target=_send, daemon=True).start()
    
    def send_audio_file(self, audio_file: str, duration: float, server_timestamp: float = None):
        """Stream audio file in chunks"""
        # Convert to raw PCM if needed (assume MP3 from edge-tts)
        pcm_file = self._convert_to_pcm(audio_file)
        if not pcm_file:
            return
            
        self.send_audio_start(duration, server_timestamp)
        
        def _stream():
            try:
                with open(pcm_file, 'rb') as f:
                    chunk_index = 0
                    chunks = []
                    while True:
                        chunk = f.read(self.chunk_bytes)
                        if not chunk:
                            break
                        # Pad last chunk if needed
                        if len(chunk) < self.chunk_bytes:
                            chunk += b'\x00' * (self.chunk_bytes - len(chunk))
                        chunks.append(chunk)
                        chunk_index += 1
                    
                    total_chunks = len(chunks)
                    for i, chunk in enumerate(chunks):
                        if not self.ws:
                            break
                        self._send_audio_chunk_sync(chunk, i, total_chunks)
                        # Throttle to real-time (approximately)
                        time.sleep(self.chunk_duration_ms / 1000.0 * 0.9)
                    
                    self.send_audio_end()
            except Exception as e:
                logger.error(f"[Xenon] Audio streaming error: {e}")
            finally:
                try:
                    os.unlink(pcm_file)
                except:
                    pass
        
        threading.Thread(target=_stream, daemon=True).start()
    
    def _send_audio_chunk_sync(self, pcm_bytes: bytes, chunk_index: int, total_chunks: int):
        """Send single audio chunk"""
        payload = base64.b64encode(pcm_bytes).decode('ascii')
        msg = json.dumps({
            'type': 'broadcast_audio_chunk',
            'encoding': 'pcm',
            'data': payload,
            'chunk_index': chunk_index,
            'total_chunks': total_chunks,
            'frame_size': self.chunk_samples
        })
        self._safe_send_sync(msg)
    
    def send_audio_end(self):
        """Signal audio stream end"""
        def _send():
            msg = json.dumps({'type': 'broadcast_audio_end'})
            self._safe_send_sync(msg)
        threading.Thread(target=_send, daemon=True).start()
    
    def _convert_to_pcm(self, audio_file: str) -> str:
        """Convert MP3/WAV to raw 16-bit mono PCM at sample_rate"""
        pcm_file = tempfile.mktemp(suffix='.pcm')
        try:
            # Use ffmpeg to convert
            cmd = [
                'ffmpeg', '-y', '-i', audio_file,
                '-f', 's16le', '-acodec', 'pcm_s16le',
                '-ar', str(self.sample_rate), '-ac', '1',
                pcm_file
            ]
            result = subprocess.run(cmd, capture_output=True, timeout=30)
            if result.returncode == 0 and os.path.exists(pcm_file):
                return pcm_file
        except Exception as e:
            logger.error(f"[Xenon] Audio conversion failed: {e}")
        return None
    
    async def _receiver_loop(self):
        """Background task to receive and handle incoming messages"""
        try:
            async for message in self.ws:
                if self._stop_event.is_set():
                    break
                try:
                    if isinstance(message, bytes):
                        message = message.decode('utf-8')
                    data = json.loads(message)
                    if self._message_handler:
                        try:
                            self._message_handler(data)
                        except Exception as e:
                            logger.error(f"[Xenon] Message handler error: {e}")
                except json.JSONDecodeError:
                    pass
                except Exception as e:
                    logger.debug(f"[Xenon] Receiver error: {e}")
        except Exception as e:
            logger.debug(f"[Xenon] Receiver loop ended: {e}")
        finally:
            self.ws = None

    def set_message_handler(self, handler):
        self._message_handler = handler

    def close(self):
        self._stop_event.set()
        if self._loop:
            asyncio.run_coroutine_threadsafe(self._close_async(), self._loop)
        if self._thread:
            self._thread.join(timeout=3.0)

    async def _close_async(self):
        if self.ws:
            try:
                await self.ws.close()
            except:
                pass
            self.ws = None


# Backward-compatible wrapper for existing SepianXenonSender interface
class SepianXenonSender:
    """Drop-in replacement that also supports audio"""
    
    def __init__(self, url=DEFAULT_XENON_URL):
        self.audio_sender = XenonAudioSender(url)
        self.last_viseme = None
    
    def send_viseme(self, viseme_id: str):
        """Original interface - sends viseme only"""
        if viseme_id != self.last_viseme:
            self.audio_sender.send_viseme(viseme_id)
            self.last_viseme = viseme_id
    
    def send_audio(self, audio_file: str, duration: float):
        """New: send audio file for synchronized playback"""
        self.audio_sender.send_audio_file(audio_file, duration)
    
    def close(self):
        self.audio_sender.close()


# Integration helper for TTSManager
def create_xenon_audio_sender(tts_manager, xenon_url=DEFAULT_XENON_URL):
    """
    Wraps TTSManager to also stream audio to SepianLink.
    Call this after TTSManager is created.

    The hook is installed on _generate_audio, NOT on _speak_sync.

    _speak_sync is unreliable as a hook point because AecVadPlugin also
    monkey-patches it, and its wrapper re-implements playback end to end,
    calling the previous _speak_sync only on its *error* paths. Since the
    AEC plugin loads after this sender, it shadowed the old hook
    completely: Adam's voice played locally, but no audio ever reached the
    satellite, so it behaved as a microphone only.

    _generate_audio is called exactly once per utterance by both playback
    paths (the plain one and AEC's), so hooking it streams the reply
    regardless of which path wins, and regardless of plugin load order.
    """
    logger.info(f"[create_xenon_audio_sender] Called with tts_manager={tts_manager}, xenon_url={xenon_url}")
    sender = XenonAudioSender(xenon_url)

    original_generate_audio = tts_manager._generate_audio

    def generate_audio_with_xenon(text):
        result = original_generate_audio(text)
        try:
            audio_file, duration = result
        except (TypeError, ValueError):
            return result
        if not audio_file:
            return result

        # Both of these hand off to their own threads, so local playback
        # is never delayed.
        try:
            sender.send_text_response(text)
            server_timestamp = time.time() + tts_manager.audio_latency_offset
            sender.send_audio_file(audio_file, duration, server_timestamp)
        except Exception as e:
            logger.error(f"[Xenon] failed to queue audio for satellite: {e}")
        return result

    tts_manager._generate_audio = generate_audio_with_xenon
    return sender


# Usage in sepianai.py:
# In SepianApp.__init__, after creating self.tts:
#   self.xenon_sender = create_xenon_audio_sender(self.tts, "wss://127.0.0.1:8085")
# 
# In _on_tts_audio_event, when event == "start":
#   # Audio already sent to SepianLink in _speak_sync, just start local lip-sync
#   self.head.start_lip_sync(duration, playback_start_time)
