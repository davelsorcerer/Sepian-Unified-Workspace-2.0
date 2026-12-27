import logging
import json
import os
import tempfile
import time
from typing import List, Dict, Any, Optional
from sepian_plugin import SepianPlugin

logger = logging.getLogger(__name__)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Expression signal file (similar to person detector signal)
EXPRESSION_SIGNAL_FILE = os.environ.get(
    "SEPIAN_EXPRESSION_SIGNAL",
    os.path.join(ROOT, "sepian_expression_signal"),
)

def write_expression_signal(expression: str, duration_seconds: float = 60.0):
    """Write expression signal to file atomically."""
    payload = {
        "expression": expression,
        "duration": duration_seconds,
        "timestamp": time.time(),
    }
    directory = os.path.dirname(EXPRESSION_SIGNAL_FILE)
    os.makedirs(directory, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(prefix=".sepian_expression_signal.", dir=directory)
    try:
        with os.fdopen(fd, "w") as signal:
            json.dump(payload, signal)
        os.replace(temp_path, EXPRESSION_SIGNAL_FILE)
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)

def clear_expression_signal():
    """Clear the expression signal file."""
    if os.path.exists(EXPRESSION_SIGNAL_FILE):
        try:
            os.remove(EXPRESSION_SIGNAL_FILE)
        except OSError:
            pass

class AvatarPlugin(SepianPlugin):
    """
    AvatarPlugin allows controlling the visual expressions of the Sepian avatar
    by writing expression signals to a file that the manager plugin monitors.
    """

    def __init__(self):
        super().__init__()

    def get_description(self) -> str:
        return "Controls the visual expressions and mood of the Sepian avatar."

    def get_commands(self) -> List[str]:
        return ["set_expression", "reset_expression"]

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if command == "set_expression":
            expression = args.get("expression", "neutral")
            duration = args.get("duration", 60.0)  # Default 1 minute
            if expression == "neutral":
                clear_expression_signal()
                return {"ok": True, "result": "Avatar expression reset to neutral"}
            else:
                write_expression_signal(expression, duration)
                return {"ok": True, "result": f"Avatar expression set to {expression} for {duration}s"}

        elif command == "reset_expression":
            clear_expression_signal()
            return {"ok": True, "result": "Avatar expression reset to neutral"}

        return {"ok": False, "result": f"Unknown command: {command}"}

    def handle_voice_command(self, text: str) -> Optional[str]:
        # Simple keyword mapping for voice triggers
        text = text.lower()
        mapping = {
            "happy": "happy",
            "sad": "sad",
            "surprised": "surprised",
            "thinking": "thinking",
            "neutral": "neutral"
        }
        
        for keyword, expr in mapping.items():
            if keyword in text:
                duration = 60.0 if expr != "neutral" else 0
                self.execute("set_expression", {"expression": expr, "duration": duration})
                return f"Setting expression to {expr}"
        
        return None
