from flask import Flask, request, render_template
from flask_cors import CORS
import subprocess
import socket
import signal
import re

app = Flask(__name__)

CORS(app)

import subprocess
import re

# -----------------------------
# Get USB capture devices and their paths
# -----------------------------
result = subprocess.run(["v4l2-ctl", "--list-devices"], capture_output=True, text=True)
output = result.stdout

devices = output.strip().split("\n\n")
hub_port_mapping = {}  # map USB path to /dev/videoX

for block in devices:
    lines = block.splitlines()
    if len(lines) < 2:
        continue

    device_name = lines[0]
    if "usb" in device_name.lower():  # consider USB devices only
        # USB path is inside parentheses
        match = re.search(r"\((usb[^\)]+)\)", device_name)
        if match:
            usb_path = match.group(1)
            # Collect all /dev/video* lines in this block
            video_lines = [line.strip() for line in lines[1:] if line.strip().startswith("/dev/video")]
            if video_lines:
                # Pick the lowest numbered /dev/video device
                hub_port_mapping[usb_path] = sorted(video_lines, key=lambda x: int(x.replace("/dev/video","")))[0]


# -----------------------------
# Select the device for Port 2 on any detected hub
# -----------------------------
usb_video = None

# We look for the pattern: ...-1.<hub_number>.2
# This ensures we always grab the 2nd physical port of whichever hub is active
port_2_pattern = r"usb-0000:01:00\.0-1\.\d+\.2"

# Sort keys to ensure we check hubs in order (1.1.2, 1.2.2, etc.)
for usb_path in sorted(hub_port_mapping.keys()):
    if re.search(port_2_pattern, usb_path):
        usb_video = hub_port_mapping[usb_path]
        print(f"Matched Port 2 on hub path: {usb_path}")
        break

# Fallback: if no device is on Port 2, take the first available device from the mapping
if not usb_video and hub_port_mapping:
    usb_video = list(hub_port_mapping.values())[0]
    print(f"Fallback: Port 2 not found. Using first available: {usb_video}")

print(f"Final Virtual Desk video device: {usb_video}")



USTREAMER_CMD = [
    "./ustreamer/ustreamer",
    f"--device={usb_video}",
    "--format=uyvy",
    "--resolution=1920x1080",
    "--encoder=m2m-image",
    "--drop-same-frames=45",
    "--host=0.0.0.0",
    "--port=9002"
]

ustream_proc = None

def get_local_ip():
    """Dynamically finds the local IP address of the machine."""
    s = None
    try:
        # Create a temporary socket to connect to an external address 
        # (doesn't actually send data) to determine the network interface's IP.
        # Using Google's public DNS address (8.8.8.8) is common practice.
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip_address = s.getsockname()[0]
        return ip_address
    except Exception as e:
        print(f"Error getting local IP: {e}. Falling back to 127.0.0.1.")
        return "127.0.0.1"
    finally:
        if s:
            s.close()

@app.route("/")
def index():
    rpi_ip = get_local_ip()
    return render_template("index.html", stream_host="100.88.75.90")

@app.route("/start_stream1")
def start_stream():
    global ustream_proc

    if ustream_proc is not None and ustream_proc.poll() is None:
        return {"status": "already running"}

    try:
        print("[*] Starting uStreamer...")
        ustream_proc = subprocess.Popen(USTREAMER_CMD)
        return {"status": "started"}
    except Exception as e:
        return {"status": "error", "detail": str(e)}

@app.route("/stop_stream1")
def stop_stream():
    global ustream_proc

    if ustream_proc is not None and ustream_proc.poll() is None:
        print("[*] Stopping uStreamer...")
        ustream_proc.send_signal(signal.SIGINT)
        ustream_proc.wait()
        ustream_proc = None
        return {"status": "stopped"}
    else:
        return {"status": "not running"}

if __name__ == "__main__":
    ustream_proc = None

    try:
        print("[*] Starting Flask app on port 9003...")
        app.run(host="0.0.0.0", port=9003)
    finally:
        print("[*] Shutting down uStreamer...")
        if ustream_proc is not None and ustream_proc.poll() is None:
            ustream_proc.send_signal(signal.SIGINT)
            ustream_proc.wait()