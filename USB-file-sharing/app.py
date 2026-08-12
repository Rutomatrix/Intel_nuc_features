import os
import threading
import time
import shutil
import logging

from flask import (
    Flask,
    request,
    jsonify,
    render_template,
    send_file
)
from flask_cors import CORS

# =====================================================
# Logging Configuration
# =====================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)

# =====================================================
# Flask App
# =====================================================

app = Flask(__name__)
CORS(app)

USB_DRIVE_LETTER = None
PORT = 8081

# =====================================================
# USB Detection
# =====================================================

def find_usb_drive():
    global USB_DRIVE_LETTER

    logging.info("Searching for USB drive...")

    while True:
        try:
            for letter in "DEFGHIJKLMNOPQRSTUVWXYZ":
                drive = f"{letter}:/"

                if os.path.isdir(drive):
                    USB_DRIVE_LETTER = letter
                    logging.info(f"USB detected at {drive}")
                    return

        except Exception as e:
            logging.exception(f"USB detection failed: {e}")

        time.sleep(2)

# =====================================================
# Request Logging
# =====================================================

@app.before_request
def log_request():
    logging.info(
        f"{request.remote_addr} "
        f"{request.method} "
        f"{request.path}"
    )

# =====================================================
# Routes
# =====================================================

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/list")
def list_files():
    try:
        if not USB_DRIVE_LETTER:
            logging.warning("USB drive not detected")
            return jsonify([]), 404

        sub = request.args.get("path", "").strip("/")

        base = os.path.join(
            f"{USB_DRIVE_LETTER}:/",
            sub
        )

        logging.info(f"Listing: {base}")

        if not os.path.exists(base):
            return jsonify([])

        entries = [
            {
                "name": name,
                "is_folder": os.path.isdir(
                    os.path.join(base, name)
                )
            }
            for name in os.listdir(base)
        ]

        return jsonify(entries)

    except Exception as e:
        logging.exception("Error listing files")
        return jsonify({"error": str(e)}), 500


@app.route("/get_file")
def get_file():
    try:
        if not USB_DRIVE_LETTER:
            return "USB drive not detected", 404

        p = request.args.get("path", "").strip("/")

        full_path = os.path.join(
            f"{USB_DRIVE_LETTER}:/",
            p
        )

        logging.info("=" * 60)
        logging.info(f"Download Requested")
        logging.info(f"USB Drive: {USB_DRIVE_LETTER}")
        logging.info(f"Requested Path: {p}")
        logging.info(f"Full Path: {full_path}")
        logging.info(f"Exists: {os.path.exists(full_path)}")
        logging.info("=" * 60)

        if not os.path.exists(full_path):
            logging.error(f"File not found: {full_path}")
            return "File not found", 404

        return send_file(
            full_path,
            as_attachment=True,
            download_name=os.path.basename(full_path)
        )

    except Exception as e:
        logging.exception("Download failed")
        return str(e), 500


@app.route("/upload", methods=["POST"])
def upload_file():
    try:
        path = request.form.get("path", "").strip("/")
        file = request.files["file"]

        destination = os.path.join(
            f"{USB_DRIVE_LETTER}:/",
            path,
            file.filename
        )

        os.makedirs(
            os.path.dirname(destination),
            exist_ok=True
        )

        file.save(destination)

        logging.info(f"Uploaded: {destination}")

        return "OK"

    except Exception as e:
        logging.exception("Upload failed")
        return str(e), 500


@app.route("/mkdir", methods=["POST"])
def make_folder():
    try:
        data = request.json

        folder = os.path.join(
            f"{USB_DRIVE_LETTER}:/",
            data["path"].strip("/"),
            data["name"]
        )

        os.makedirs(folder, exist_ok=True)

        logging.info(f"Folder created: {folder}")

        return "OK"

    except Exception as e:
        logging.exception("Folder creation failed")
        return str(e), 500


@app.route("/touch", methods=["POST"])
def make_file():
    try:
        data = request.json

        file_path = os.path.join(
            f"{USB_DRIVE_LETTER}:/",
            data["path"].strip("/"),
            data["name"]
        )

        open(file_path, "w").close()

        logging.info(f"File created: {file_path}")

        return "OK"

    except Exception as e:
        logging.exception("File creation failed")
        return str(e), 500


@app.route("/delete", methods=["POST"])
def delete_item():
    try:
        data = request.json

        full_path = os.path.join(
            f"{USB_DRIVE_LETTER}:/",
            data["path"].strip("/")
        )

        if data.get("is_folder"):
            shutil.rmtree(full_path)
            logging.info(f"Folder deleted: {full_path}")
        else:
            os.remove(full_path)
            logging.info(f"File deleted: {full_path}")

        return "OK"

    except Exception as e:
        logging.exception("Delete failed")
        return str(e), 500


@app.route("/read_file")
def read_file():
    try:
        p = request.args.get("path", "").strip("/")

        file_path = os.path.join(
            f"{USB_DRIVE_LETTER}:/",
            p
        )

        with open(
            file_path,
            "r",
            encoding="utf-8"
        ) as file:
            return jsonify({
                "content": file.read()
            })

    except Exception as e:
        logging.exception("Read file failed")
        return str(e), 500


@app.route("/write_file", methods=["POST"])
def write_file():
    try:
        data = request.json

        file_path = os.path.join(
            f"{USB_DRIVE_LETTER}:/",
            data["path"].strip("/")
        )

        with open(
            file_path,
            "w",
            encoding="utf-8"
        ) as file:
            file.write(data["content"])

        logging.info(f"Updated file: {file_path}")

        return "OK"

    except Exception as e:
        logging.exception("Write file failed")
        return str(e), 500


@app.route("/health")
def health():
    return jsonify({
        "status": "running",
        "usb_drive": USB_DRIVE_LETTER,
        "port": PORT
    })

# =====================================================
# Main
# =====================================================

if __name__ == "__main__":
    logging.info("=" * 60)
    logging.info("USB FILE SERVER STARTING")
    logging.info(f"Port: {PORT}")
    logging.info("=" * 60)

    threading.Thread(
        target=find_usb_drive,
        daemon=True
    ).start()

    from waitress import serve

    logging.info(f"Listening on 0.0.0.0:{PORT}")

    serve(
        app,
        host="0.0.0.0",
        port=PORT
    )
 