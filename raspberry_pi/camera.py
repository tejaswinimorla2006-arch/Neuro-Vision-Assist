"""
camera.py - Neuro Vision Assist
MJPEG camera capture using libcamera-vid and OpenCV.
Preserves the existing camera API.
"""

import cv2
import subprocess
import threading
import time

_process = None
_latest_frame = None
_frame_lock = threading.Lock()
_frame_event = threading.Event()
_running = False
_capture_thread = None


def open_camera():
    global _process, _running, _capture_thread, _latest_frame

    if _running:
        return True

    try:
        command = [
            "libcamera-vid",
            "-t", "0",
            "--codec", "mjpeg",
            "--width", "640",
            "--height", "480",
            "--framerate", "15",
            "-o", "-"
        ]

        _process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0
        )

        _running = True
        _latest_frame = None

        _capture_thread = threading.Thread(
            target=_capture_loop,
            daemon=True
        )
        _capture_thread.start()

        # Wait briefly for the first frame.
        deadline = time.time() + 5
        while time.time() < deadline:
            if _frame_event.wait(timeout=0.1):
                print("[CAMERA] MJPEG camera started.")
                return True

            if _process.poll() is not None:
                break

        print("[CAMERA ERROR] No camera frame received.")
        close_camera()
        return False

    except Exception as e:
        print(f"[CAMERA ERROR] {e}")
        close_camera()
        return False


def _read_exact_frame():
    """Read one complete JPEG image from the MJPEG stream."""
    global _process

    buffer = bytearray()

    while _running and _process and _process.poll() is None:
        chunk = _process.stdout.read(4096)

        if not chunk:
            return None

        buffer.extend(chunk)

        start = buffer.find(b"\xff\xd8")
        if start == -1:
            buffer = buffer[-1:]
            continue

        end = buffer.find(b"\xff\xd9", start + 2)

        if end != -1:
            jpeg = bytes(buffer[start:end + 2])
            return jpeg

        # Prevent unlimited buffer growth if the stream is corrupted.
        if len(buffer) > 2_000_000:
            buffer = buffer[-4096:]

    return None


def _capture_loop():
    global _latest_frame

    while _running:
        try:
            jpeg = _read_exact_frame()

            if jpeg is None:
                time.sleep(0.01)
                continue

            import numpy as np
            frame = cv2.imdecode(
                np.frombuffer(jpeg, dtype=np.uint8),
                cv2.IMREAD_COLOR
            )

            if frame is not None:
                with _frame_lock:
                    _latest_frame = frame

                _frame_event.set()

        except Exception as e:
            print(f"[CAMERA CAPTURE ERROR] {e}")
            time.sleep(0.05)


def read_frame():
    _frame_event.wait(timeout=0.1)

    with _frame_lock:
        if _latest_frame is None:
            return False, None

        frame = _latest_frame.copy()
        _frame_event.clear()
        return True, frame


def read_frame_nowait():
    with _frame_lock:
        if _latest_frame is None:
            return False, None

        return True, _latest_frame.copy()


def close_camera():
    global _process, _running, _latest_frame

    _running = False
    _frame_event.set()

    if _process:
        try:
            _process.terminate()
            _process.wait(timeout=3)
        except Exception:
            try:
                _process.kill()
            except Exception:
                pass

        _process = None

    with _frame_lock:
        _latest_frame = None

    print("[CAMERA] Closed.")
