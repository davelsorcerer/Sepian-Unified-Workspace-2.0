import sys
import os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from plugins.homo_beat_lights_plugin import HomoBeatLightsPlugin

plugin = HomoBeatLightsPlugin()
result = plugin.execute("pulse", {})
print(result)
