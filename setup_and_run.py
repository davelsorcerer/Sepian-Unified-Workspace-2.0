#!/usr/bin/env python3
import subprocess
import sys
import time
import os

# Ensure we are in the correct directory
script_dir = os.path.dirname(os.path.abspath(__file__))
os.chdir(script_dir)
sys.path.insert(0, '.')

def run_sudo(cmd):
    """Run a command with sudo, prompting for password if needed."""
    try:
        # Use subprocess with sudo -S to read password from stdin if needed.
        # We'll let the user enter the password in the terminal.
        result = subprocess.run(["sudo"] + cmd, check=True, text=True)
        return result
    except subprocess.CalledProcessError as e:
        print(f"Sudo command failed: {e}")
        return None

def fix_kernel_modules():
    """Ensure v4l2loopback and snd-aloop are properly configured and loaded."""
    print("Checking and fixing kernel module configurations...")
    # Fix v4l2loopback config
    v4l2_conf = '/etc/modprobe.d/adam-virtualcam.conf'
    correct_line = 'options v4l2loopback devices=1 video_nr=10 card_label="Adam Virtual Camera" exclusive_caps=1'
    try:
        with open(v4l2_conf, 'r') as f:
            lines = f.readlines()
        # If the file is empty or the line is not correct, replace it.
        if not lines or lines[0].strip() != correct_line:
            print(f"Fixing {v4l2_conf}")
            run_sudo(['bash', '-c', f'echo "{correct_line}" > {v4l2_conf}'])
            run_sudo(['modprobe', '-r', 'v4l2loopback'])
            run_sudo(['modprobe', 'v4l2loopback'])
        else:
            print(f"{v4l2_conf} is already correct.")
    except Exception as e:
        print(f"Could not fix {v4l2_conf}: {e}")
    
    # Fix snd-aloop config (usually just ensure the module is loaded with correct options)
    # The options are set via modprobe command line in /etc/modules-load.d/adam-aloop.conf
    alsa_conf = '/etc/modules-load.d/adam-aloop.conf'
    correct_alsa_line = 'snd-aloop'
    try:
        with open(alsa_conf, 'r') as f:
            lines = f.readlines()
        if not lines or lines[0].strip() != correct_alsa_line:
            print(f"Fixing {alsa_conf}")
            run_sudo(['bash', '-c', f'echo "{correct_alsa_line}" > {alsa_conf}'])
            # Remove and reload the module
            run_sudo(['modprobe', '-r', 'snd_aloop'])
            run_sudo(['modprobe', 'snd_aloop', 'card_index=3', 'card_label="Adam Voice"'])
        else:
            print(f"{alsa_conf} is already correct.")
            # Ensure the module is loaded with the correct options; if not, reload.
            # Check if snd_aloop is loaded with card_index=3 and card_label="Adam Voice"
            # We'll just reload to be safe.
            run_sudo(['modprobe', '-r', 'snd_aloop'])
            run_sudo(['modprobe', 'snd_aloop', 'card_index=3', 'card_label="Adam Voice"'])
    except Exception as e:
        print(f"Could not fix {alsa_conf}: {e}")

def sepianai_is_running():
    try:
        output = subprocess.check_output(["pgrep", "-f", "sepianai.py"], stderr=subprocess.STDOUT)
        return len(output.strip()) > 0
    except subprocess.CalledProcessError:
        return False

def start_sepianai():
    if not sepianai_is_running():
        print("Starting SepianAI...")
        # Start SepianAI, redirect output to a log file
        with open("sepianai.log", "w") as log_file:
            subprocess.Popen(["./venv/bin/python", "sepianai.py"], stdout=log_file, stderr=subprocess.STDOUT)
        # Wait for the GUI to start
        time.sleep(5)
    else:
        print("SepianAI is already running.")

def get_sepianai_window_geometry():
    window_title = "Sepian-Unified-Workspace 2.0"
    max_attempts = 10
    for i in range(max_attempts):
        try:
            result = subprocess.run(["xwininfo", "-name", window_title], 
                                    capture_output=True, text=True, timeout=5)
            if result.returncode == 0:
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
                if x is not None and y is not None and width is not None and height is not None:
                    return (x, y, width, height)
            # If not found, wait and try again
        except Exception as e:
            print(f"Error checking for window: {e}")
        time.sleep(2)
    print("Could not find SepianAI window after several attempts.")
    return None

def main():
    # Step 0: Fix kernel module configurations (requires sudo)
    fix_kernel_modules()
    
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
    # Based on typical SepianAI GUI layout, the head_canvas is in the upper part.
    # We'll try an offset of 20 pixels from left and 80 pixels from top, and size 400x400.
    # These values may need adjustment.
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
    else:
        print("\nWARNING: Virtual camera or audio may not be fully ready.")
        print("Check the status above for details.")

if __name__ == "__main__":
    main()
