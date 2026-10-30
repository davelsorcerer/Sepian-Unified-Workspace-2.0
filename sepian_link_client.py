import asyncio
import websockets
import json
import logging
import ssl

logger = logging.getLogger('SepianLinkClient')

class SepianLinkClient:
    def __init__(self, url='wss://0.0.0.0:8085'):
        self.url = url
        self.websocket = None
        self.message_handler = None
        self.is_running = False
        # Set when the socket dies, so a supervisor can wait for the
        # disconnect and reconnect instead of polling.
        self._disconnected = None
        self._stopped = False

    def _get_ssl_context(self):
        """Create SSL context for WSS with self-signed cert support"""
        ssl_context = ssl.create_default_context()
        ssl_context.check_hostname = False
        ssl_context.verify_mode = ssl.CERT_NONE
        return ssl_context

    async def connect(self, name='Adam-Controller'):
        self._stopped = False
        self._disconnected = asyncio.Event()
        try:
            # Use SSL context for WSS
            ssl_context = self._get_ssl_context() if self.url.startswith('wss://') else None
            self.websocket = await websockets.connect(self.url, ssl=ssl_context)
            # Identify as the controller
            await self.websocket.send(json.dumps({
                'type': 'identify',
                'role': 'controller',
                'name': name
            }))
            logger.info(f"Connected to SepianLink as {name}")
            self.is_running = True
            asyncio.create_task(self._listen())
            return True
        except Exception as e:
            logger.error(f"Failed to connect to SepianLink: {e}")
            self.is_running = False
            return False

    async def wait_disconnected(self):
        """Block until the socket drops. Used by the reconnect supervisor."""
        if self._disconnected is not None:
            await self._disconnected.wait()

    def stop(self):
        """Ask the supervisor loop to stop reconnecting."""
        self._stopped = True
        self.is_running = False

    def set_message_handler(self, handler):
        self.message_handler = handler

    async def _listen(self):
        try:
            async for message in self.websocket:
                if self.message_handler:
                    if isinstance(message, str):
                        try:
                            data = json.loads(message)
                        except json.JSONDecodeError:
                            data = message
                    else:
                        # Binary audio data
                        data = message
                    
                    # Handle both sync and async handlers
                    result = self.message_handler(data)
                    if hasattr(result, '__await__'):
                        await result
        except Exception as e:
            logger.error(f"SepianLink listen error: {e}")
        finally:
            self.is_running = False
            # Wake the supervisor so it can reconnect. Without this the
            # reconnect loop would wait forever on a dead socket.
            if self._disconnected is not None:
                self._disconnected.set()

    async def send(self, data):
        if self.websocket and self.is_running:
            if isinstance(data, dict):
                await self.websocket.send(json.dumps(data))
            else:
                await self.websocket.send(data)

    async def close(self):
        self.is_running = False
        if self.websocket:
            await self.websocket.close()
