# Forced reload 2026-09-24
import asyncio
import websockets
import numpy as np
import ssl
import logging
from sepian_plugin import SepianPlugin
from plugins.aec_vad_plugin import AecVadPlugin

logger = logging.getLogger("SatelliteAudioPlugin")

class SatelliteAudioPlugin(SepianPlugin):
    def __init__(self):
        self.name = "SatelliteAudioPlugin"
        self.ws_port = 8085
        self.is_running = False
        self.server_task = None

    async def ws_handler(self, websocket):
        logger.info("Browser satellite connected via WSS")
        try:
            async for message in websocket:
                if isinstance(message, bytes):
                    # Convert raw bytes (Int16) to float32 for AecVadPlugin
                    audio_data = np.frombuffer(message, dtype=np.int16).astype(np.float32) / 32768.0
                    AecVadPlugin.push_network_audio(audio_data)
        except websockets.exceptions.ConnectionClosed:
            pass
        finally:
            logger.info("Browser satellite disconnected")

    async def start_server(self):
        ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ssl_context.load_cert_chain(certfile='certs/cert.pem', keyfile='certs/key.pem')
        
        async with websockets.serve(self.ws_handler, '0.0.0.0', self.ws_port, ssl=ssl_context):
            logger.info(f"Satellite WSS Server active on port {self.ws_port}")
            while True:
                await asyncio.sleep(3600)

    def start(self):
        import threading
        def run_async():
            asyncio.run(self.start_server())
        
        self.thread = threading.Thread(target=run_async, daemon=True)
        self.thread.start()
        self.is_running = True
        logger.info("Satellite Audio Plugin started in background thread")

    def stop(self):
        self.is_running = False

    def get_description(self):
        return "Handles WSS audio streaming from browser satellites to AecVadPlugin."

    def get_commands(self):
        return []

    def execute(self, command, *args, **kwargs):
        return f"The {self.name} does not support any executable commands."