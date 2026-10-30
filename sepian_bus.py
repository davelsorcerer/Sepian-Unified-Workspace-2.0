import logging
from collections import defaultdict

logger = logging.getLogger("SepianBus")

class SepianBus:
    """
    A lightweight internal message bus for Sepian components to communicate
    asynchronously via events.
    """
    def __init__(self):
        self._listeners = defaultdict(list)

    def on(self, event_name, callback):
        """Register a callback for a specific event."""
        self._listeners[event_name].append(callback)
        logger.debug(f"Registered listener for event: {event_name}")

    def emit(self, event_name, data=None):
        """Trigger all callbacks registered for a specific event."""
        logger.debug(f"Emitting event: {event_name} with data: {data}")
        for callback in self._listeners[event_name]:
            try:
                callback(data)
            except Exception as e:
                logger.error(f"Error in listener for {event_name}: {e}")

    def off(self, event_name, callback):
        """Remove a callback from an event."""
        if callback in self._listeners[event_name]:
            self._listeners[event_name].remove(callback)
