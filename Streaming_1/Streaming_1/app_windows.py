from flask import Flask, Response, jsonify, render_template
from flask_cors import CORS
import cv2
import socket
import threading
import time
import os

app = Flask(__name__)
CORS(app)

# -----------------------------
# Windows-friendly camera streaming
# Auto-allocates Stream 1 to the first detected capture device
# -----------------------------

STREAM_PORT = int(os.getenv("APP_PORT", "9003"))
FRAME_WIDTH = int(os.getenv("FRAME_WIDTH", "1920"))
FRAME_HEIGHT = int(os.getenv("FRAME_HEIGHT", "1080"))
JPEG_QUALITY = int(os.getenv("JPEG_QUALITY", "80"))
FPS_LIMIT = int(os.getenv("FPS_LIMIT", "30"))
MAX_CAMERA_SCAN = int(os.getenv("MAX_CAMERA_SCAN", "10"))
CAMERA_WARMUP_SECONDS = float(os.getenv("CAMERA_WARMUP_SECONDS", "0.5"))

camera = None
camera_lock = threading.Lock()
stream_running = False
latest_frame = None
capture_thread = None
stop_event = threading.Event()
assigned_camera_index = None
available_camera_indexes = []


def get_local_ip():
    s = None
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception as e:
        print(f"Error getting local IP: {e}. Falling back to 127.0.0.1.")
        return "127.0.0.1"
    finally:
        if s:
            s.close()


def configure_camera(cap):
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, FRAME_WIDTH)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, FRAME_HEIGHT)
    cap.set(cv2.CAP_PROP_FPS, FPS_LIMIT)


def try_open_camera(camera_index: int):
    """Try to open a Windows camera index using DirectShow."""
    cap = cv2.VideoCapture(camera_index, cv2.CAP_DSHOW)
    if not cap.isOpened():
        cap.release()
        return None

    configure_camera(cap)
    time.sleep(CAMERA_WARMUP_SECONDS)

    ok, frame = cap.read()
    if not ok or frame is None or frame.size == 0:
        cap.release()
        return None

    return cap


def detect_available_cameras(max_index: int = MAX_CAMERA_SCAN):
    """Probe camera indexes and return the ones that are readable right now."""
    detected = []
    print(f"[*] Scanning Windows camera indexes 0 to {max_index - 1}...")

    for idx in range(max_index):
        cap = try_open_camera(idx)
        if cap is not None:
            print(f"[+] Camera detected at index {idx}")
            detected.append(idx)
            cap.release()
        else:
            print(f"[-] No readable camera at index {idx}")

    return detected


def auto_allocate_camera_index():
    global available_camera_indexes
    available_camera_indexes = detect_available_cameras()
    if not available_camera_indexes:
        return None
    return available_camera_indexes[0]


def capture_frames(camera_index: int):
    global camera, latest_frame, stream_running, assigned_camera_index

    print(f"[*] Opening auto-assigned Windows camera index {camera_index} for Stream 1...")
    local_camera = try_open_camera(camera_index)
    if local_camera is None:
        print(f"[!] Failed to open auto-assigned camera index {camera_index}")
        assigned_camera_index = None
        stream_running = False
        return

    with camera_lock:
        camera = local_camera

    assigned_camera_index = camera_index
    frame_interval = 1.0 / max(FPS_LIMIT, 1)

    while not stop_event.is_set():
        ok, frame = local_camera.read()
        if not ok or frame is None:
            print(f"[!] Failed to read frame from camera index {camera_index}")
            time.sleep(0.1)
            continue

        ret, buffer = cv2.imencode(
            ".jpg",
            frame,
            [int(cv2.IMWRITE_JPEG_QUALITY), JPEG_QUALITY],
        )
        if ret:
            latest_frame = buffer.tobytes()

        time.sleep(frame_interval)

    print(f"[*] Releasing camera index {camera_index}...")
    local_camera.release()
    with camera_lock:
        camera = None
    assigned_camera_index = None
    stream_running = False


def mjpeg_generator():
    while True:
        if not stream_running or latest_frame is None:
            time.sleep(0.1)
            continue

        yield (
            b"--frame\r\n"
            b"Content-Type: image/jpeg\r\n\r\n" + latest_frame + b"\r\n"
        )


@app.route("/")
def index():
    host_ip = get_local_ip()
    return render_template("index_windows.html", stream_host=host_ip, app_port=STREAM_PORT)


@app.route("/stream")
def stream():
    if not stream_running:
        return jsonify({"status": "not running", "detail": "Stream is stopped"}), 503
    return Response(mjpeg_generator(), mimetype="multipart/x-mixed-replace; boundary=frame")


@app.route("/detect_cameras")
def detect_cameras_route():
    detected = detect_available_cameras()
    return jsonify({
        "status": "ok",
        "detected_camera_indexes": detected,
        "count": len(detected)
    })


@app.route("/start_stream1")
def start_stream():
    global stream_running, capture_thread, latest_frame, assigned_camera_index

    if stream_running:
        return jsonify({
            "status": "already running",
            "camera_index": assigned_camera_index,
            "stream_url": f"http://{get_local_ip()}:{STREAM_PORT}/stream"
        })

    camera_index = auto_allocate_camera_index()
    if camera_index is None:
        return jsonify({
            "status": "error",
            "detail": "No readable capture device found on Windows",
            "detected_camera_indexes": []
        }), 500

    latest_frame = None
    stop_event.clear()
    stream_running = True

    capture_thread = threading.Thread(target=capture_frames, args=(camera_index,), daemon=True)
    capture_thread.start()

    time.sleep(1.0)
    if not stream_running:
        return jsonify({
            "status": "error",
            "detail": f"Auto-detected camera index {camera_index} could not be opened",
            "detected_camera_indexes": available_camera_indexes
        }), 500

    return jsonify({
        "status": "started",
        "mode": "auto-allocation",
        "camera_index": camera_index,
        "detected_camera_indexes": available_camera_indexes,
        "stream_url": f"http://{get_local_ip()}:{STREAM_PORT}/stream"
    })


@app.route("/stop_stream1")
def stop_stream():
    global stream_running, capture_thread

    if not stream_running:
        return jsonify({"status": "not running"})

    print("[*] Stopping camera stream...")
    stop_event.set()

    if capture_thread is not None and capture_thread.is_alive():
        capture_thread.join(timeout=3)

    capture_thread = None
    return jsonify({"status": "stopped"})


if __name__ == "__main__":
    print(f"[*] Starting Windows Flask app on port {STREAM_PORT}...")
    print("[*] Stream 1 camera assignment mode: auto-allocation")
    app.run(host="0.0.0.0", port=STREAM_PORT, threaded=True)
