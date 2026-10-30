#!/usr/bin/env python3
import subprocess
import sys
import time
import os

# Add the current directory to the path to import Sepian modules
sys.path.insert(0, '.')

def sepianai_is_running():
    """Check if SepianAI process is running."""
    try:
        output = subprocess.check_output(["pgrep", "-f", "sepianai.py"], stderr=subprocess.STDOUT)
        return len(output.strip()) > 0
    except subprocess.CalledProcessError:
        return False

def start_sepianai():
    """Start SepianAI in the background."""
    if not sepianai_is_running():
        print("Starting SepianAI...")
        # Start SepianAI, redirect output to a log file
        with open("sepianai.log", "w") as log_file:
            subprocess.Popen(["./venv/bin/python", "sepianai.py"], stdout=log_file, stderr=subprocess.STDOUT)
        # Wait for the GUI to start
        time.sleep(10)  # Increased wait time for GUI to stabilize
    else:
        print("SepianAI is already running.")

def get_sepianai_window_geometry():
    """Get the geometry of the SepianAI window using xwininfo."""
    window_title = "Sepian-Unified-Workspace 2.0"
    max_attempts = 15
    for i in range(max_attempts):
        try:
            # Run xwininfo to get the window info
            result = subprocess.run(["xwininfo", "-name", window_title], 
                                    capture_output=True, text=True, timeout=5)
            if result.returncode == 0:
                # Parse the output to get the geometry
                lines = result.stdout.split('\n')
                x = y = width = height = None
                for line in lines:
                    if line.strip().startswith("Absolute upper-left X:"):
                        x = int(line.split(':')[1].strip())
                    elif line.strip().startswith("Absolute upper-left Y:"):
                        y = int(line.split(':')[1].strip())
                    elif line.strip().startswith("Width:"):
                        width = int(line.split(':')[1].strip())
                    elif line.strip().startswith("Height:"):
                        height = int(line.split(':')[1].strip())
                # If we found all four, return the geometry
                if x is not None and y is not None and width is not None and height is not None:
                    return (x, y, width, height)
            else:
                # Window not found yet
                pass
        except Exception as e:
            print(f"Error checking for window: {e}")
        time.sleep(2)
    print("Could not find SepianAI window after several attempts.")
    return None

def main():
    # Step 1: Ensure SepianAI is running
    start_sepianai()
    
    # Step 2: Get the window geometry
    print("Waiting for SepianAI window to appear...")
    geom = get_sepianai_window_geometry()
    if geom is None:
        print("Failed to get SepianAI window geometry. Exiting.")
        sys.exit(1)
    x, y, width, height = geom
    print(f"SepianAI window geometry: x={x}, y={y}, width={width}, height={height}")
    
    # Step 3: Estimate the head_canvas geometry within the window.
    # Based on the SepianAI GUI layout, the head_canvas is likely placed in the upper part of the window.
    # We'll make an educated guess: the head_canvas starts at (x + 20, y + 80) and is 400x400 pixels.
    # These values may need adjustment based on the actual SepianAI GUI.
    canvas_x = x + 20
    canvas_y = y + 80
    canvas_width = 400
    canvas_height = 400
    print(f"Estimated head_canvas geometry: x={canvas_x}, y={canvas_y}, width={canvas_width}, height={canvas_height}")
    
    # Step 4: Import the plugin manager and VirtualCamPlugin
    from plugin_manager import PluginManager
    pm = PluginManager(plugin_dir='plugins')
    pm.load_from_directory()
    pm.load_config()
    vc = pm.get_plugin('VirtualCamPlugin')
    if vc is None:
        print("Error: VirtualCamPlugin not found.")
        sys.exit(1)
    
    # Step 5: Start the avatar camera with the estimated geometry
    print("Starting avatar camera with estimated geometry...")
    result_cam = vc.execute('start_avatar_camera', {
        "x": canvas_x,
        "y": canvas_y,
        "w": canvas_width,
        "h": canvas_height
    })
    print(f"Start avatar camera result: {result_cam}")
    
    # Step 6: Start the virtual audio
    print("Starting virtual audio...")
    result_audio = vc.execute('start_virtual_audio', {})
    print(f"Start virtual audio result: {result_audio}")
    
    # Step 7: Check the final status
    print("Checking final status...")
    status = vc.execute('virtual_cam_status', {})
    print(f"Final status: {status}")
    
    # Indicate success if ready
    if status.get('ready', False):
        print("\nSUCCESS: Virtual camera and audio are ready!")
        print("You can now use Facebook video messaging in SepianAI.")
        print("Try using the VideoCallPlugin commands in SepianAI chat.")
    else:
        print("\nWARNING: Virtual camera or audio may not be fully ready.")
        print("Check the status above for details.")
        print("You may need to adjust the head_canvas geometry estimates.")

if __name__ == "__main__":
    main()
