import os
import subprocess
from sepian_plugin import SepianPlugin

class AppLauncherPlugin(SepianPlugin):
    """Plugin to launch local applications"""
    
    def __init__(self):
        super().__init__(
            name="AppLauncherPlugin",
            description="Launches local applications on the system"
        )

    def execute(self, command, args):
        if command == "launch":
            app_name = args.get("app_name")
            if not app_name:
                return {"ok": False, "error": "No app_name provided"}
            
            try:
                # This is a basic implementation that tries to launch by name
                # In a real Linux environment, this might use 'gtk-launch' or 'xdg-open'
                # For this demo, we'll use subprocess.Popen to start the process
                subprocess.Popen([app_name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return {"ok": True, "message": f"Successfully launched {app_name}"}
            except Exception as e:
                return {"ok": False, "error": f"Failed to launch {app_name}: {str(e)}"}
        
        return {"ok": False, "error": f"Unknown command '{command}'"}
