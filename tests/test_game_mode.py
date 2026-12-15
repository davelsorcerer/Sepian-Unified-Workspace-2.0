"""Game Mode: the prompt, the shared tools, the toggle and /game.

Guards the promise the user asked for: when Adam is called into game
mode, he gets a strong software-agent prompt and the file and shell
tools, and only the owner can switch it on.

Run: venv/bin/python tests/test_game_mode.py
"""
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import prompts
from sepian_app_approval import AppApproval
from sepian_app_llm import AppLLM
from sepian_app_ui import AppUI

results = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        results.append(name)
    if detail:
        print(f"        {detail}")


class Var:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class ModeFake:
    """The fields both Game Mode toggle paths touch."""

    def __init__(self, dev=False, game=False):
        self.cfg = {"dev_mode_enabled": dev, "game_mode_enabled": game,
                    "dev_allowed_paths": ["/tmp"]}
        self._var_qs_game = Var(game)
        self._dev_plugin = None
        self.calls = []

    def _apply_dev_plugin_state(self):
        self.calls.append("tools")

    def _rebuild_system_prompt(self):
        self.calls.append("prompt")

    def _save_config(self):
        self.calls.append("save")

    def _refresh_dev_mode_button(self):
        pass

    def _say(self, text):
        self.calls.append(text)


class CommandFake:
    def __init__(self, game=False, origin=None):
        self.cfg = {"game_mode_enabled": game}
        self._pending_turn_origin = origin
        self.shown = []
        self.said = []
        self.toggled = []

    def _display(self, who, text):
        self.shown.append((who, text))

    def _say(self, text):
        self.said.append(text)

    def _toggle_game_mode_quick(self, value):
        self.toggled.append(value)


def test_prompt():
    off = prompts.build_system_prompt({}, [])
    on = prompts.build_system_prompt({"game_mode_enabled": True}, [])
    check("game block is off by default", "GAME MODE (ENABLED)" not in off)
    check("the short game request rule is always on",
          "GAME REQUESTS" in off)
    check("game block appears when enabled", "GAME MODE (ENABLED)" in on)
    check("browser test is a #selftest=1 run", "#selftest=1" in on)
    check("test command has a runnable path", "file://<" not in on)
    check("browser test asks for a long timeout", "timeout=45" in on)
    check("browser test forbids shell redirects", "no redirects" in on)
    check("the tools line does not suggest a server",
          "Use it for a local server" not in on)
    check("approval is stated in the game block", "Approve dialog" in on)
    check("the play step is stated", "play step" in on.lower())


def test_tools():
    for dev, game, want in ((False, False, False), (True, False, True),
                            (False, True, True), (True, True, True)):
        fake = ModeFake(dev, game)
        got = AppApproval._self_dev_tools_enabled(fake)
        check(f"tools dev={dev} game={game} -> {want}", got is want)


def test_toggle():
    fake = ModeFake()
    AppUI._toggle_game_mode_quick(fake, True)
    check("toggle sets the config", fake.cfg["game_mode_enabled"] is True)
    check("toggle sets the quick-settings var",
          fake._var_qs_game.get() is True)
    check("toggle applies the shared tools", "tools" in fake.calls)
    check("toggle rebuilds the prompt", "prompt" in fake.calls)
    check("toggle saves", "save" in fake.calls)
    check("toggle says it is on",
          any("Game Mode on" in call for call in fake.calls))
    AppUI._toggle_game_mode_quick(fake, False)
    check("toggle off", fake.cfg["game_mode_enabled"] is False)
    check("toggle says it is off", fake.calls[-1] == "Game Mode off.")


def test_command():
    fake = CommandFake(game=True)
    AppLLM._game_chat_command(fake, "/game off")
    check("/game off turns it off", fake.toggled == [False])
    fake = CommandFake(game=False)
    AppLLM._game_chat_command(fake, "/game")
    check("/game alone toggles it on", fake.toggled == [True])
    fake = CommandFake(game=True)
    AppLLM._game_chat_command(fake, "/game on")
    check("/game on keeps it on", fake.toggled == [True])
    fake = CommandFake()
    AppLLM._game_chat_command(fake, "/game maybe")
    check("/game with a bad argument does not toggle",
          fake.toggled == [] and fake.said)
    fake = CommandFake(origin="")
    AppLLM._game_chat_command(fake, "/game on")
    check("a chat-only account is refused",
          fake.toggled == [] and fake.said)
    fake = CommandFake(origin="unlock-token")
    AppLLM._game_chat_command(fake, "/game on")
    check("an unlocked browser may switch it", fake.toggled == [True])


test_prompt()
test_tools()
test_toggle()
test_command()

print()
if results:
    print(f"failures: {len(results)}")
    for name in results:
        print(f"  FAIL: {name}")
    raise SystemExit(1)
print("failures: 0")
