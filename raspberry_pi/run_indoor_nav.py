"""
run_indoor_nav.py  –  Neuro Vision Assist
==========================================
Full indoor navigation runner.

Workflow
--------
1. Laptop audio client connects (port 5006).
2. Pi captures source and destination together from one voice response.
3. Pi POSTs /navigate to the Android app on port 8080.
4. Android fills the route fields, calculates the route, and starts navigation.
5. Android POSTs live events to the Pi on port 8765; the Pi relays them through /events.
6. YOLO obstacle detection runs in parallel.

Run:
    cd raspberry_pi
    python3 run_indoor_nav.py --phone-ip <PHONE_IP>

Requires:
    • laptop/audio_client.py running on laptop
    • Android app open with the Pi address configured in Debug/Pi
    • phone_gps_server.py NOT needed (this file replaces it)
"""

import os
import sys
import threading
import time
import json
import re
import argparse
import math
import signal
import socket
import uuid
from collections import deque
from queue import Empty, Queue
from typing import Optional
from urllib.parse import urlsplit

# ── Display / headless ─────────────────────────────────────────────────────────
HEADLESS = os.environ.get("DISPLAY", "") == ""
if not HEADLESS:
    os.environ.setdefault("DISPLAY", ":0")
    os.environ.setdefault("XAUTHORITY", "/home/raspberrypi/.Xauthority")
    os.environ.setdefault("QT_QPA_PLATFORM", "xcb")

try:
    import cv2
    _CV2_OK = True
except ImportError:
    _CV2_OK = False

sys.path.insert(0, os.path.dirname(__file__))

from config import (
    FRAME_WIDTH, FRAME_HEIGHT, SEND_INTERVAL, NAV_REPEAT_INTERVAL,
    PI_HTTP_PORT,
)
from audio_bridge import (
    is_connected,
    speak,
    listen,
    start_if_needed as start_audio_bridge_if_needed,
    stop as stop_bridge,
)
from indoor_nav.floor_map import NODES as FLOOR_NODES, ALIASES
from indoor_nav.path_planner import resolve
from werkzeug.serving import ThreadedWSGIServer, WSGIRequestHandler

try:
    import requests
except ImportError as error:
    raise SystemExit("Install Raspberry Pi dependencies with: python3 -m pip install -r ../requirements_pi.txt") from error

# Optional hardware modules — degrade gracefully if not installed
try:
    from object_detector import submit_frame, get_latest_result, start_inference_thread, stop_inference_thread
    _YOLO_OK = True
except (ImportError, Exception) as _e:
    print(f"[WARN] YOLO unavailable: {_e}. Obstacle detection disabled.")
    _YOLO_OK = False
    def submit_frame(f): pass
    def get_latest_result(): return None, []
    def start_inference_thread(): pass
    def stop_inference_thread(): pass

try:
    from camera import open_camera, read_frame, close_camera
    _CAM_OK = True
except (ImportError, Exception) as _e:
    print(f"[WARN] Camera unavailable: {_e}.")
    _CAM_OK = False
    def open_camera(): return False
    def read_frame(): return False, None
    def close_camera(): pass

try:
    from navigation_logic import generate_instruction
except (ImportError, Exception):
    def generate_instruction(d, t): return ""

# ── Flask HTTP server for Android ──────────────────────────────────────────────
from flask import Flask, Response, jsonify, request as flask_request, stream_with_context

_flask_app = Flask(__name__)
_event_lock = threading.Lock()
_seen_event_ids: dict[str, None] = {}
_seen_instruction_keys: set[tuple[str, str, str]] = set()
_instruction_key_order: deque[tuple[str, str, str]] = deque()
_sse_lock = threading.Lock()
_sse_sequence = 0
_sse_history = deque(maxlen=1024)
_sse_subscribers: set[Queue] = set()
_shutdown_requested = threading.Event()


class QuietRequestHandler(WSGIRequestHandler):
    def log_request(self, code="-", size="-"):
        if str(code).startswith(("4", "5")):
            super().log_request(code, size)


class ReadyThreadedWSGIServer(ThreadedWSGIServer):
    def __init__(self, *args, **kwargs):
        self.serve_loop_ready = threading.Event()
        self._serve_thread_id = None
        super().__init__(*args, **kwargs)

    def serve_forever(self, poll_interval=0.5):
        self._serve_thread_id = threading.get_ident()
        try:
            super().serve_forever(poll_interval=poll_interval)
        finally:
            self.serve_loop_ready.clear()
            self._serve_thread_id = None

    def shutdown(self):
        if (
            self.serve_loop_ready.is_set()
            and threading.get_ident() != self._serve_thread_id
        ):
            _close_sse_subscribers()
            super().shutdown()

    def service_actions(self):
        self.serve_loop_ready.set()
        super().service_actions()


@_flask_app.route("/nav", methods=["POST"])
def _receive_nav():
    payload = flask_request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify(accepted=False, error="JSON required"), 400
    nav_type = payload.get("type", "")
    if not nav_type:
        return jsonify(accepted=False, error="Missing type"), 400
    print(
        f"[ANDROID→PI] Received {nav_type}: "
        f"{json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}",
        flush=True,
    )
    _publish_android_event(payload)
    return jsonify(accepted=True, event_id=payload.get("event_id", ""))


def _publish_android_event(payload: dict):
    global _sse_sequence
    with _sse_lock:
        _sse_sequence += 1
        message = (_sse_sequence, dict(payload))
        _sse_history.append(message)
        for subscriber in tuple(_sse_subscribers):
            subscriber.put_nowait(message)


def _current_sse_cursor() -> int:
    with _sse_lock:
        return _sse_sequence


def _close_sse_subscribers():
    with _sse_lock:
        subscribers = tuple(_sse_subscribers)
    for subscriber in subscribers:
        subscriber.put_nowait(None)


@_flask_app.route("/events", methods=["GET"])
def _navigation_events():
    try:
        cursor = int(flask_request.args.get("since", "0"))
    except ValueError:
        return jsonify(error="since must be an integer"), 400

    subscriber: Queue = Queue()
    with _sse_lock:
        replay = [item for item in _sse_history if item[0] > cursor]
        _sse_subscribers.add(subscriber)

    @stream_with_context
    def generate():
        try:
            for sequence, payload in replay:
                yield f"id: {sequence}\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n"
            while not _shutdown_requested.is_set():
                try:
                    message = subscriber.get(timeout=2)
                except Empty:
                    yield ": keep-alive\n\n"
                    continue
                if message is None:
                    return
                sequence, payload = message
                yield f"id: {sequence}\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n"
        finally:
            with _sse_lock:
                _sse_subscribers.discard(subscriber)

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

@_flask_app.route("/nav", methods=["GET"])
def _nav_status():
    return jsonify(active=_nav_state.get("navigating", False))

# ── Command queue: Pi → Android (HTTP polling) ─────────────────────────────────
_cmd_queue: list = []
_cmd_lock = threading.Lock()

@_flask_app.route("/cmd", methods=["GET"])
def _get_cmd():
    """Android polls this to receive commands from Pi."""
    with _cmd_lock:
        if _cmd_queue:
            return jsonify(_cmd_queue[0])
    return jsonify(type="NONE")

@_flask_app.route("/cmd/ack", methods=["POST"])
def _ack_cmd():
    payload = flask_request.get_json(silent=True)
    command_id = payload.get("command_id") if isinstance(payload, dict) else None
    if not command_id:
        return jsonify(accepted=False, error="command_id required"), 400
    with _cmd_lock:
        for index, command in enumerate(_cmd_queue):
            if command.get("command_id") == command_id:
                _cmd_queue.pop(index)
                return jsonify(accepted=True, command_id=command_id)
    return jsonify(accepted=False, error="unknown command_id"), 404

@_flask_app.route("/ping", methods=["GET", "POST"])
def _ping():
    return jsonify(status="ok", service="Neuro Vision Assist")

@_flask_app.route("/", methods=["GET"])
def _root():
    return jsonify(status="ok", service="Neuro Vision Assist", port=PI_HTTP_PORT)

# ── Shared state ───────────────────────────────────────────────────────────────
_lock = threading.Lock()
_state = {
    "tilt_alert":       False,
    "last_detections":  [],
    "last_instruction": "",
}
_nav_state = {
    "navigating":       False,
    "step_index":       0,
    "total_steps":      0,
    "remaining_m":      0.0,
    "destination":      "",
    "start":            "",
    "total_dist_m":     0.0,
    "steps":            [],
    "route":            None,
    "route_id":         "",
    "current_location": "",
    "next_location":   "",
    "current_instruction": "",
    "next_instruction": "",
    "heading_degrees": None,
    "expected_heading_degrees": None,
    "motion_state": "",
    "phone_step_count": None,
    "distance_walked_on_current_step": 0.0,
    "travelled_m":      0.0,
    "route_error":      "",
    "expected_route_id": "",
    "cancelled":        False,
    "termination":      "",
    "live_header_printed": False,
    "navigation_start_reported": False,
    "route_ready":      threading.Event(),
    "route_error_event": threading.Event(),
    "nav_started":      threading.Event(),
    "waypoint_event":   threading.Event(),
    "waypoint_payload": None,
    "completed":        threading.Event(),
}

_tts_lock = threading.Lock()
_instruction_tts_queue: Queue[str] = Queue()
_instruction_tts_thread: Optional[threading.Thread] = None
_instruction_tts_lock = threading.Lock()
_last_obs_time = 0.0
_last_obs_msg  = ""


def _request_shutdown(_signum=None, _frame=None):
    _shutdown_requested.set()


# ── Speak wrapper (prints + routes to laptop earbuds) ─────────────────────────

def _speak(text: str):
    with _tts_lock:
        speak(text)


def _announce_instruction(text: str):
    _instruction_tts_queue.put(text)


def _start_instruction_tts_worker():
    global _instruction_tts_thread
    with _instruction_tts_lock:
        if _instruction_tts_thread and _instruction_tts_thread.is_alive():
            return
        _instruction_tts_thread = threading.Thread(
            target=_instruction_tts_loop,
            daemon=True,
            name="NavigationInstructionTTS",
        )
        _instruction_tts_thread.start()


def _instruction_tts_loop():
    while True:
        text = _instruction_tts_queue.get()
        try:
            print("[TTS] Speaking...")
            _speak(text)
        finally:
            _instruction_tts_queue.task_done()


# ── Android event handler ──────────────────────────────────────────────────────

def _on_android_event(payload: dict):
    event_id = str(payload.get("event_id", ""))
    if event_id:
        with _event_lock:
            if event_id in _seen_event_ids:
                return
            _seen_event_ids[event_id] = None
            if len(_seen_event_ids) > 4096:
                _seen_event_ids.pop(next(iter(_seen_event_ids)))

    nav_type = payload.get("type", "")
    instruction = str(payload.get("instruction") or "")
    remaining_value = payload.get(
        "distance_remaining",
        payload.get("distance_remaining_meters", _nav_state["remaining_m"]),
    )
    try:
        remaining = float(remaining_value)
    except (TypeError, ValueError):
        remaining = _nav_state["remaining_m"]
    if not math.isfinite(remaining) or remaining < 0:
        remaining = _nav_state["remaining_m"]
    for payload_key, state_key in (
        ("heading", "heading_degrees"),
        ("expected_heading", "expected_heading_degrees"),
        ("motion_state", "motion_state"),
        ("motionState", "motion_state"),
        ("step_count", "phone_step_count"),
        ("distance_walked_on_current_step", "distance_walked_on_current_step"),
        ("distance_walked_step", "distance_walked_on_current_step"),
    ):
        value = payload.get(payload_key)
        if value is None:
            continue
        if state_key in ("heading_degrees", "distance_walked_on_current_step"):
            try:
                value = float(value)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(value):
                continue
        elif state_key == "phone_step_count":
            try:
                value = int(value)
            except (TypeError, ValueError):
                continue
            if value < 0:
                continue
        elif not isinstance(value, str):
            continue
        _nav_state[state_key] = value
    if instruction:
        _nav_state["current_instruction"] = instruction
    event_route_id = str(payload.get("route_id", ""))
    expected_route_id = _nav_state["expected_route_id"]
    if expected_route_id and event_route_id and event_route_id != expected_route_id:
        return
    if instruction and _is_duplicate_instruction(payload, nav_type, instruction):
        return

    if nav_type in ("ROUTE_READY", "NAVIGATION_STATE_SYNC"):
        route = payload.get("route")
        if (
            (not isinstance(route, dict) or not isinstance(route.get("steps"), list))
            and not _nav_state["steps"]
        ):
            _nav_state["route_error"] = "Android route payload was missing or malformed."
            _nav_state["route_error_event"].set()
            _nav_state["route_ready"].set()
            return

        if isinstance(route, dict) and isinstance(route.get("steps"), list):
            route_start = route.get("start")
            route_destination = route.get("destination")
            total = route.get(
                "total_distance_meters",
                payload.get("total_distance", _nav_state["total_dist_m"]),
            )
            _nav_state["route"] = route
            _nav_state["steps"] = route["steps"]
            _nav_state["total_steps"] = len(route["steps"])
            if isinstance(route_start, dict):
                _nav_state["start"] = str(route_start.get("name") or _nav_state["start"])
            if isinstance(route_destination, dict):
                _nav_state["destination"] = str(
                    route_destination.get("name") or _nav_state["destination"]
                )
            try:
                total = float(total)
                if math.isfinite(total) and total >= 0:
                    _nav_state["total_dist_m"] = total
            except (TypeError, ValueError):
                pass
        _nav_state["route_id"] = str(
            payload.get("route_id") or _nav_state["expected_route_id"]
        )
        if payload.get("start"):
            _nav_state["start"] = str(payload["start"])
        if payload.get("destination"):
            _nav_state["destination"] = str(payload["destination"])
        if payload.get("total_steps") is not None:
            try:
                _nav_state["total_steps"] = max(0, int(payload["total_steps"]))
            except (TypeError, ValueError):
                pass
        _nav_state["remaining_m"] = remaining
        _update_android_progress(payload, remaining)
        if nav_type == "ROUTE_READY":
            _nav_state["route_error"] = ""
            _nav_state["route_error_event"].clear()
            _nav_state["route_ready"].set()
        else:
            _nav_state["route_ready"].set()
            _nav_state["navigating"] = bool(payload.get("is_navigating", False)) and not bool(payload.get("is_paused", False))
            _nav_state["nav_started"].set()
            if _nav_state["navigating"]:
                _report_navigation_started()
        if nav_type == "NAVIGATION_STATE_SYNC":
            _print_android_progress(nav_type)
        return

    if nav_type == "ROUTE_ERROR":
        _nav_state["route_error"] = instruction or "Android could not calculate the route."
        _nav_state["route_error_event"].set()
        _nav_state["route_ready"].set()
        return

    if nav_type == "NAVIGATION_STARTED":
        _update_android_progress(payload, remaining)
        _nav_state["navigating"] = bool(payload.get("is_navigating", True))
        _nav_state["nav_started"].set()
        _report_navigation_started()
        _print_android_progress(nav_type)
        if instruction:
            _announce_instruction(instruction)
        _print_live_step(_nav_state["step_index"] + 1, instruction or _nav_state["next_location"])

    elif nav_type == "WAYPOINT_REACHED":
        _update_android_progress(payload, remaining)
        _nav_state["waypoint_payload"] = payload
        _nav_state["waypoint_event"].set()
        _print_android_progress(nav_type)
        if instruction:
            _announce_instruction(instruction)
        _print_live_step(_nav_state["step_index"] + 1, instruction or _nav_state["next_location"])

    elif nav_type == "NAVIGATION_COMPLETED":
        _update_android_progress(payload, 0.0)
        _nav_state["navigating"] = False
        _nav_state["remaining_m"] = 0.0
        _nav_state["completed"].set()
        _print_android_progress(nav_type)
        arrival = instruction or f"You have arrived at {_nav_state['destination']}."
        _print_live_step(_nav_state["total_steps"], "Destination reached.")
        _announce_instruction(arrival)
        _nav_state["termination"] = "completed"

    elif nav_type == "DISTANCE_UPDATE":
        _update_android_progress(payload, remaining)
        _print_android_progress(nav_type)

    elif nav_type == "NAVIGATION_INSTRUCTION":
        _update_android_progress(payload, remaining)
        _print_android_progress(nav_type)
        if instruction:
            _nav_state["current_instruction"] = instruction
            print(f"[GUIDANCE] {instruction}")
            _announce_instruction(instruction)

    elif nav_type == "NAVIGATION_PAUSED":
        _update_android_progress(payload, remaining)
        _nav_state["navigating"] = False
        _print_android_progress(nav_type)
        print("[PAUSED] Navigation paused.")
        if instruction:
            _announce_instruction(instruction)

    elif nav_type == "NAVIGATION_RESUMED":
        _update_android_progress(payload, remaining)
        _nav_state["navigating"] = True
        _print_android_progress(nav_type)
        print("[RESUMED] Navigation resumed.")
        if instruction:
            _announce_instruction(instruction)

    elif nav_type == "NAVIGATION_CANCELLED":
        _nav_state["navigating"] = False
        _nav_state["completed"].set()
        _nav_state["cancelled"] = True
        _nav_state["termination"] = "cancelled"
        print("[NAVIGATION] Cancelled.")
        if instruction:
            _announce_instruction(instruction)


def _is_duplicate_instruction(payload: dict, nav_type: str, instruction: str) -> bool:
    sequence = payload.get("instruction_sequence", payload.get("sequence"))
    if sequence is None and nav_type in (
        "NAVIGATION_STARTED",
        "WAYPOINT_REACHED",
        "NAVIGATION_COMPLETED",
    ):
        sequence = payload.get("current_step_index")
    if sequence is None:
        sequence = payload.get("timestamp", payload.get("event_id", instruction))
    session_id = str(
        payload.get("session_id")
        or payload.get("route_id")
        or _nav_state["expected_route_id"]
        or "unknown"
    )
    key = (session_id, str(sequence), nav_type)
    if key in _seen_instruction_keys:
        return True
    if len(_instruction_key_order) >= 4096:
        _seen_instruction_keys.discard(_instruction_key_order.popleft())
    _instruction_key_order.append(key)
    _seen_instruction_keys.add(key)
    return False


def _report_navigation_started():
    if _nav_state["navigation_start_reported"]:
        return
    _nav_state["navigation_start_reported"] = True
    print(
        f"[ANDROID] Navigation started: {_nav_state['start']} -> "
        f"{_nav_state['destination']}"
    )
    if not _nav_state["live_header_printed"]:
        print("\n========== LIVE NAVIGATION ==========\n")
        _nav_state["live_header_printed"] = True


def _print_live_step(step_number: int, instruction: str):
    if instruction:
        print(f"[STEP {step_number}] {instruction}")


def _update_android_progress(payload: dict, remaining: float):
    try:
        step_value = payload.get(
            "current_step_index",
            int(payload["current_step"]) - 1 if payload.get("current_step") is not None
            else _nav_state["step_index"],
        )
        step_index = int(step_value)
        if step_index >= 0:
            _nav_state["step_index"] = step_index
    except (TypeError, ValueError):
        pass
    _nav_state["remaining_m"] = remaining
    travelled = payload.get(
        "travelled_distance",
        payload.get("travelled_distance_meters", _nav_state["total_dist_m"] - remaining),
    )
    try:
        travelled = float(travelled)
        if math.isfinite(travelled) and travelled >= 0:
            _nav_state["travelled_m"] = travelled
    except (TypeError, ValueError):
        pass
    walked = payload.get(
        "distance_walked_on_current_step",
        payload.get("distance_walked_step"),
    )
    if walked is not None:
        try:
            walked = float(walked)
            if math.isfinite(walked) and walked >= 0:
                _nav_state["distance_walked_on_current_step"] = walked
        except (TypeError, ValueError):
            pass
    _nav_state["current_location"] = str(
        payload.get("current_location")
        or payload.get("current_node")
        or _nav_state["current_location"]
    )
    _nav_state["next_location"] = str(
        payload.get("next_location")
        or payload.get("next_node")
        or _nav_state["next_location"]
    )
    if payload.get("instruction"):
        _nav_state["current_instruction"] = str(payload["instruction"])
    elif 0 <= _nav_state["step_index"] < len(_nav_state["steps"]):
        current_step = _nav_state["steps"][_nav_state["step_index"]]
        if isinstance(current_step, dict):
            _nav_state["current_instruction"] = str(
                current_step.get("instruction") or _nav_state["current_instruction"]
            )
    next_step_index = _nav_state["step_index"] + 1
    if next_step_index < len(_nav_state["steps"]):
        next_step = _nav_state["steps"][next_step_index]
        _nav_state["next_instruction"] = (
            str(next_step.get("instruction") or "")
            if isinstance(next_step, dict)
            else ""
        )
    else:
        _nav_state["next_instruction"] = ""


def _print_android_progress(nav_type: str):
    heading = _nav_state["heading_degrees"]
    heading_text = f"{heading:.0f}°" if heading is not None else "unknown"
    phone_steps = _nav_state["phone_step_count"]
    phone_steps_text = str(phone_steps) if phone_steps is not None else "unknown"
    step_count = min(_nav_state["step_index"] + 1, max(_nav_state["total_steps"], 1))
    print(
        f"[PROGRESS] {nav_type}: route step {step_count}/{_nav_state['total_steps']}, "
        f"phone steps {phone_steps_text}, remaining {_nav_state['remaining_m']:.2f} m, "
        f"walked on step {_nav_state['distance_walked_on_current_step']:.2f} m, "
        f"heading {heading_text}, motion {_nav_state['motion_state'] or 'unknown'}, "
        f"next {(_nav_state['next_location'] or _nav_state['destination'])}; "
        f"instruction: {_nav_state['next_instruction'] or _nav_state['current_instruction']}.",
        flush=True,
    )


# ── Location resolution ────────────────────────────────────────────────────────

# Build a flat alias map: all node labels + ALIASES → node_id
_ALL_ALIASES: dict[str, str] = {}
for _nid, _meta in FLOOR_NODES.items():
    _ALL_ALIASES[_meta["label"].lower()] = _nid
    _ALL_ALIASES[_nid.lower()] = _nid
for _alias, _nid in ALIASES.items():
    _ALL_ALIASES[_alias.lower()] = _nid

def _resolve_location(text: str) -> Optional[str]:
    """Resolve spoken text to a node_id using floor map aliases."""
    from indoor_nav import floor_map as fm
    return resolve(fm, text)

# Word-to-digit mapping for spoken numbers
_WORD_DIGITS = {
    "zero": "0", "oh": "0", "o": "0",
    "one": "1",  "two": "2",  "three": "3",
    "four": "4", "five": "5", "six": "6",
    "seven": "7", "eight": "8", "nine": "9",
}

def _words_to_digits(text: str) -> str:
    """Replace spoken digit words with actual digits, e.g. 'two oh four' -> '204'."""
    tokens = text.split()
    result = []
    for tok in tokens:
        result.append(_WORD_DIGITS.get(tok, tok))
    return " ".join(result)


def _extract_location_from_speech(text: str) -> Optional[str]:
    """Resolve spoken text to a node_id with fuzzy matching."""
    from indoor_nav import floor_map as fm
    raw = re.sub(r"[-_]+", " ", text.strip().lower())
    raw = re.sub(r"\s+", " ", raw)
    raw = re.sub(r"^(?:the|a|an)\s+", "", raw)

    # 1. Strip navigation prefixes
    cleaned = re.sub(
        r"^(i (am|'m) (at|in|near)|i want to go to|take me to|"
        r"navigate to|go to|guide me to|i need to go to|"
        r"directions? to|route to|at|in|near)\s+",
        "", raw
    )

    # 2. Convert spoken digit words to actual digits (e.g. "two oh four" -> "two 0 four" -> "204")
    cleaned_digits = _words_to_digits(cleaned)
    raw_digits = _words_to_digits(raw)

    # 3. Exact resolve on cleaned text (original and digit-converted)
    for candidate in (cleaned, cleaned_digits, raw, raw_digits):
        node = resolve(fm, candidate)
        if node and FLOOR_NODES.get(node, {}).get("type") != "junction":
            return node

    # 4. Collapse digit tokens into a number string and try room prefixes
    #    Handles: "204", "6204", "lh 204", "l204", "two oh four", "lh two oh four"
    for source in (cleaned_digits, raw_digits):
        # Remove spaces between consecutive digit characters
        collapsed = re.sub(r'(\d)\s+(\d)', r'\1\2', source)
        collapsed = re.sub(r'(\d)\s+(\d)', r'\1\2', collapsed)  # second pass for 3-digit
        digit_strings = re.findall(r'\d+', collapsed)
        nums = set()
        for ds in digit_strings:
            if len(ds) == 3:
                nums.add(ds)
            elif len(ds) > 3:
                nums.add(ds[-3:])  # last 3 digits: "6204" -> "204"
        for num in nums:
            for prefix in ("lh", "l"):
                node = resolve(fm, f"{prefix}{num}")
                if node and FLOOR_NODES.get(node, {}).get("type") != "junction":
                    return node
            node = resolve(fm, num)
            if node and FLOOR_NODES.get(node, {}).get("type") != "junction":
                return node

    return None


def _extract_location_pair(text: str) -> Optional[tuple[str, str]]:
    """Extract and validate source and destination from one spoken phrase."""
    spoken = re.sub(r"[-_]+", " ", text.strip().lower())
    spoken = re.sub(r"[.!?]+$", "", spoken)
    spoken = re.sub(r"\s+", " ", spoken)
    patterns = (
        r"\bfrom\s+(.+?)\s+to\s+(.+)$",
        r"\b(?:i am|i'm)?\s*(?:currently\s+)?(?:located\s+)?(?:at|in|near)\s+"
        r"(.+?)\s+(?:and\s+)?(?:i (?:want|would like|need) to go to|"
        r"go to|head to|travel to|destination(?: is)?|my destination(?: is)?|to)\s+(.+)$",
        r"\b(?:my )?(?:current )?(?:location|position)(?: is)?\s+(.+?)\s+"
        r"(?:and|,)\s+(?:my )?destination(?: is)?\s+(.+)$",
        r"^(.+?)\s+to\s+(.+)$",
        r"^(.+?)\s+(?:and|then)\s+(.+)$",
        r"^(.+?)\s*,\s*(?:and\s+)?(.+)$",
    )
    for pattern in patterns:
        match = re.search(pattern, spoken)
        if not match:
            continue
        start = _extract_location_from_speech(match.group(1).strip(" ,"))
        destination = _extract_location_from_speech(match.group(2).strip(" ,"))
        if start is not None and destination is not None:
            return start, destination

    return _find_two_locations_in_order(spoken)


def _find_two_locations_in_order(text: str) -> Optional[tuple[str, str]]:
    """Find exactly two known selectable places in a less predictable transcript."""
    normalized = re.sub(r"[-_]+", " ", text.lower())
    normalized = re.sub(r"[^\w\s]", " ", normalized)
    normalized = re.sub(r"\s+", " ", _words_to_digits(normalized)).strip()
    normalized = re.sub(r"(?<=\d)\s+(?=\d)", "", normalized)

    aliases: dict[str, str] = {}
    for alias, node in _ALL_ALIASES.items():
        if FLOOR_NODES.get(node, {}).get("type") == "junction":
            continue
        normalized_alias = re.sub(r"[-_]+", " ", alias.lower())
        normalized_alias = re.sub(r"[^\w\s]", " ", normalized_alias)
        normalized_alias = re.sub(r"\s+", " ", _words_to_digits(normalized_alias)).strip()
        normalized_alias = re.sub(r"(?<=\d)\s+(?=\d)", "", normalized_alias)
        if normalized_alias:
            aliases[normalized_alias] = node

    matches = []
    for alias, node in aliases.items():
        pattern = re.compile(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])")
        matches.extend((match.start(), match.end(), node) for match in pattern.finditer(normalized))

    matches.sort(key=lambda match: (match[0], -(match[1] - match[0])))
    locations = []
    for start, end, node in matches:
        if any(start < known_end and end > known_start for known_start, known_end, _ in locations):
            continue
        locations.append((start, end, node))

    locations.sort(key=lambda match: match[0])
    if len(locations) == 2:
        return locations[0][2], locations[1][2]
    return None


def _ask_for_locations(max_attempts: int = 3) -> Optional[tuple[str, str]]:
    """Ask once for both locations and retry the complete utterance if unclear."""
    prompt = "Where are you currently located, and where would you like to go?"
    for attempt in range(max_attempts):
        if attempt:
            time.sleep(0.5)
        print("[VOICE] Listening...")
        raw = listen(prompt if attempt == 0 else
                     "Please say both locations, for example from Student Lounge to LH 206.")

        if not raw:
            prompt = "I didn't catch that. Please say your current location and destination."
            continue

        print(f"[VOICE INPUT] {raw}")
        locations = _extract_location_pair(raw)
        if locations:
            start_node, destination_node = locations
            print(f"[INPUT] Source: {FLOOR_NODES[start_node]['label']}")
            print(f"[INPUT] Destination: {FLOOR_NODES[destination_node]['label']}")
            return locations

        prompt = (
            "I couldn't identify both locations. Please say your current location "
            "and destination, for example from Student Lounge to LH 206."
        )
    return None

# ── Pi node_id → Android node_id mapping ─────────────────────────────────────
# Android IndoorMapRepository uses display names as IDs (e.g. "LH-201", "Student Lounge")
_PI_TO_ANDROID_ID = {
    "lh201": "LH-201",  "lh202": "LH-202",  "lh203": "LH-203",
    "lh204": "LH-204",  "lh205": "LH-205",  "lh206": "LH-206",  "lh207": "LH-207",
    "l208":  "L-208",   "l209":  "L-209",   "l210":  "L-210",
    "l211":  "L-211",   "l212":  "L-212",   "l213":  "L-213",
    "lounge":      "Student Lounge",
    "library":     "Library",
    "staff_room":  "Staff Room",
    "staff_wc":    "Staff WC",
    "washroom":    "Washroom",
    "stairs_west": "Stairs",
    "stairs_east1":"Stairs",
    "stairs_east2":"Stairs",
    "lift":        "Lift",
    "balcony":     "Balcony",
}

def _to_android_id(pi_node_id: str) -> str:
    return _PI_TO_ANDROID_ID.get(pi_node_id, pi_node_id)

# ── Android communication helpers ─────────────────────────────────────────────

def _send_to_android(msg_type: str, payload: dict = None):
    """Queue an HTTP command until Android explicitly acknowledges it."""
    cmd = {"type": msg_type, "command_id": str(uuid.uuid4())}
    if payload:
        cmd.update(payload)
    with _cmd_lock:
        _cmd_queue.append(cmd)

# ── Camera / YOLO thread ───────────────────────────────────────────────────────

def _camera_thread(running: threading.Event):
    global _last_obs_time, _last_obs_msg
    last_sent = 0.0
    last_msg  = ""

    _show = not HEADLESS and _CV2_OK
    if _show:
        try:
            cv2.namedWindow("Neuro Vision Assist", cv2.WINDOW_AUTOSIZE)
        except Exception:
            _show = False

    while running.is_set():
        ret, frame = read_frame()
        if not ret:
            continue

        submit_frame(frame)
        annotated, detections = get_latest_result()
        if annotated is None:
            annotated = frame

        tilt_alert  = _state.get("tilt_alert", False)
        instruction = generate_instruction(detections, tilt_alert)

        with _lock:
            _state["last_detections"]  = detections
            _state["last_instruction"] = instruction or ""

        # Obstacle alerts during navigation
        now = time.time()
        is_obstacle = (
            instruction
            and "clear"  not in instruction.lower()
            and "adjust" not in instruction.lower()
            and detections
        )
        if is_obstacle and _nav_state.get("navigating"):
            elapsed = now - last_sent
            changed = instruction != last_msg
            if (elapsed >= SEND_INTERVAL and changed) or elapsed >= NAV_REPEAT_INTERVAL:
                # Parse label and direction from instruction for clean output
                label = detections[0].get("label", "Obstacle") if detections else "Obstacle"
                dist  = detections[0].get("distance", 0.0) if detections else 0.0
                side  = "RIGHT" if "right" in instruction.lower() else "LEFT" if "left" in instruction.lower() else "AHEAD"
                move  = "Move left" if side == "RIGHT" else "Move right" if side == "LEFT" else "Stop"
                print(f"[OBSTACLE] {label} | {dist:.1f} m | {side} | {move}")
                _speak(instruction)
                last_msg  = instruction
                last_sent = now

        if instruction:
            cv2.putText(annotated, instruction[:60], (10, 25),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 255), 2)

        if _show:
            try:
                cv2.imshow("Neuro Vision Assist", annotated)
                cv2.waitKey(1)
            except Exception:
                _show = False

    stop_inference_thread()
    if _show and _CV2_OK:
        cv2.destroyAllWindows()

# ── Navigation session ─────────────────────────────────────────────────────────

def _follow_pi_sse(cursor: int, start_timeout: float = 20.0) -> bool:
    """Read Android's posted events from the Pi's local SSE relay."""
    url = f"http://127.0.0.1:{PI_HTTP_PORT}/events"
    start_deadline = time.monotonic() + start_timeout
    last_status = time.monotonic()
    reconnect_reported = True
    while (
        not _nav_state["completed"].is_set()
        and not _shutdown_requested.is_set()
    ):
        try:
            with requests.get(
                url,
                params={"since": cursor},
                stream=True,
                timeout=(5, 10),
            ) as response:
                response.raise_for_status()
                print(
                    f"[SSE] Connected to Pi event relay at {url} "
                    f"(resume cursor {cursor}).",
                    flush=True,
                )
                reconnect_reported = False
                event_id = None
                data_lines = []
                for line in response.iter_lines(chunk_size=1, decode_unicode=True):
                    if _shutdown_requested.is_set():
                        print("[SSE] Shutdown requested; closing event stream.", flush=True)
                        return False
                    if line is None:
                        continue
                    if isinstance(line, bytes):
                        line = line.decode("utf-8", errors="replace")
                    line = line.rstrip("\r")
                    now = time.monotonic()
                    if now - last_status >= 15:
                        print(
                            f"[SSE] Connected; waiting for Android movement events "
                            f"(route step { _nav_state['step_index'] + 1}/"
                            f"{_nav_state['total_steps']}, remaining "
                            f"{_nav_state['remaining_m']:.2f} m).",
                            flush=True,
                        )
                        last_status = now
                    if (
                        not _nav_state["nav_started"].is_set()
                        and now >= start_deadline
                    ):
                        print("[ANDROID] No navigation-start confirmation arrived from the phone.")
                        return False
                    if not line:
                        if not data_lines:
                            event_id = None
                            continue
                        try:
                            payload = json.loads("\n".join(data_lines))
                        except json.JSONDecodeError:
                            print("[ANDROID] Ignored an invalid navigation event.")
                        else:
                            if not isinstance(payload, dict):
                                print("[ANDROID] Ignored a navigation event with a non-object payload.")
                            else:
                                print(
                                    f"[SSE] Event type={payload.get('type', 'UNKNOWN')} "
                                    f"data={json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}",
                                    flush=True,
                                )
                                try:
                                    _on_android_event(payload)
                                except (AttributeError, KeyError, TypeError, ValueError):
                                    print("[ANDROID] Ignored a navigation event with invalid fields.")
                        if event_id and event_id.isdigit():
                            cursor = max(cursor, int(event_id))
                        event_id = None
                        data_lines.clear()
                        if _nav_state["completed"].is_set():
                            return True
                        continue

                    if line.startswith(":"):
                        continue
                    field, separator, value = line.partition(":")
                    if separator and value.startswith(" "):
                        value = value[1:]
                    if field == "id" and "\x00" not in value:
                        event_id = value
                    elif field == "data":
                        data_lines.append(value)
            if (
                not _nav_state["completed"].is_set()
                and not _shutdown_requested.is_set()
                and not reconnect_reported
            ):
                print("[SSE] Event stream closed; reconnecting from the last event.", flush=True)
                reconnect_reported = True
        except KeyboardInterrupt:
            _shutdown_requested.set()
            print("[SSE] Interrupted; closing event stream.", flush=True)
            return False
        except requests.RequestException:
            if (
                not _nav_state["completed"].is_set()
                and not _shutdown_requested.is_set()
                and not reconnect_reported
            ):
                print("[SSE] Event stream interrupted; reconnecting from the last event.", flush=True)
                reconnect_reported = True
        if not _nav_state["nav_started"].is_set() and time.monotonic() >= start_deadline:
            print("[ANDROID] No navigation-start confirmation arrived from the phone.")
            return False
        if not _nav_state["completed"].is_set() and not _shutdown_requested.is_set():
            _shutdown_requested.wait(timeout=1)
    return _nav_state["completed"].is_set()


def _post_android_json(url: str, payload: dict, timeout: float = 30.0):
    """POST JSON and read the complete close-delimited response from Android."""
    parsed_url = urlsplit(url)
    if parsed_url.scheme != "http" or not parsed_url.hostname:
        raise ValueError("Android navigation URL must be an HTTP URL with a host.")

    request_body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request_path = parsed_url.path or "/"
    if parsed_url.query:
        request_path += f"?{parsed_url.query}"
    host_header = parsed_url.hostname
    if ":" in host_header:
        host_header = f"[{host_header}]"
    if parsed_url.port:
        host_header = f"{host_header}:{parsed_url.port}"
    request = (
        f"POST {request_path} HTTP/1.1\r\n"
        f"Host: {host_header}\r\n"
        "Content-Type: application/json\r\n"
        "Accept: application/json\r\n"
        "Accept-Encoding: identity\r\n"
        "Connection: close\r\n"
        f"Content-Length: {len(request_body)}\r\n"
        "\r\n"
    ).encode("ascii") + request_body

    with socket.create_connection(
        (parsed_url.hostname, parsed_url.port or 80),
        timeout=timeout,
    ) as connection:
        connection.settimeout(timeout)
        connection.sendall(request)
        response_chunks = []
        # Android can under-report UTF-8 byte length, so read to its close.
        while True:
            chunk = connection.recv(65536)
            if not chunk:
                break
            response_chunks.append(chunk)

    raw_response = b"".join(response_chunks)
    try:
        raw_headers, response_body = raw_response.split(b"\r\n\r\n", 1)
    except ValueError as error:
        raise ValueError("Android returned an incomplete HTTP response.") from error

    header_lines = raw_headers.split(b"\r\n")
    try:
        status_parts = header_lines[0].decode("iso-8859-1").split(" ", 2)
        if len(status_parts) < 2 or not status_parts[0].startswith("HTTP/"):
            raise ValueError
        status_code = int(status_parts[1])
    except (UnicodeDecodeError, ValueError) as error:
        raise ValueError("Android returned an invalid HTTP status line.") from error
    reason = status_parts[2] if len(status_parts) > 2 else ""

    headers = {}
    for line in header_lines[1:]:
        if not line:
            continue
        name, separator, value = line.partition(b":")
        if not separator:
            raise ValueError("Android returned a malformed HTTP header.")
        headers[name.decode("iso-8859-1").strip().lower()] = (
            value.decode("iso-8859-1").strip()
        )
    return status_code, reason, headers, response_body


class AndroidNavigationResponseError(ValueError):
    pass


def _parse_android_navigation_response(status_code: int, reason: str, body: bytes):
    try:
        result = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        http_status = f"HTTP {status_code} {reason}: " if not 200 <= status_code < 300 else ""
        raise AndroidNavigationResponseError(
            f"{http_status}Android returned invalid JSON: {error}"
        ) from error

    if not 200 <= status_code < 300:
        detail = ""
        if isinstance(result, dict):
            detail = str(result.get("message") or result.get("error") or "")
        if not detail:
            detail = reason or "request failed"
        raise AndroidNavigationResponseError(f"HTTP {status_code}: {detail}")
    if not isinstance(result, dict):
        raise AndroidNavigationResponseError("Android response must be a JSON object.")

    message = str(result.get("message") or "Android could not start navigation.")
    if result.get("status") != "success":
        raise AndroidNavigationResponseError(message)
    if result.get("navigation_started") is not True:
        raise AndroidNavigationResponseError("Android did not confirm navigation startup.")

    route_steps = result.get("steps")
    if (
        not isinstance(route_steps, list)
        or not route_steps
        or not all(
            isinstance(step, dict)
            and isinstance(step.get("instruction"), str)
            and step["instruction"].strip()
            for step in route_steps
        )
    ):
        raise AndroidNavigationResponseError(
            "Android returned a route with missing or malformed steps."
        )

    route_id = result.get("route_id", "")
    if route_id is None:
        route_id = ""
    if not isinstance(route_id, str):
        raise AndroidNavigationResponseError("Android returned an invalid route ID.")

    distance_value = next(
        (
            result[key]
            for key in ("total_distance_meters", "total_distance", "totalDistance")
            if key in result
        ),
        None,
    )
    if isinstance(distance_value, bool):
        raise AndroidNavigationResponseError("Android returned an invalid route distance.")
    try:
        total_distance = float(distance_value)
    except (TypeError, ValueError):
        total_distance = math.nan
    if not math.isfinite(total_distance) or total_distance < 0:
        raise AndroidNavigationResponseError("Android returned an invalid route distance.")

    start = result.get("start") or result.get("source") or ""
    destination = result.get("destination") or ""
    if not isinstance(start, str) or not isinstance(destination, str):
        raise AndroidNavigationResponseError("Android returned invalid route locations.")

    return {
        "route_id": route_id,
        "start": start,
        "destination": destination,
        "total_distance_meters": total_distance,
        "steps": route_steps,
        "response": result,
    }


def _run_navigation_session(phone_ip: str, phone_port: int):
    """Capture both locations, start Android navigation, then relay live events."""
    locations = _ask_for_locations()
    if locations is None:
        speak("I could not identify both locations. Please try again.")
        print("[ERROR] Could not identify source and destination.")
        return

    start_node, destination_node = locations
    source = FLOOR_NODES[start_node]["label"]
    destination = FLOOR_NODES[destination_node]["label"]
    if start_node == destination_node:
        print("[ERROR] Source and destination must be different locations.")
        speak("Please choose a different destination.")
        return

    _nav_state["route_ready"].clear()
    _nav_state["route_error_event"].clear()
    _nav_state["route_error"] = ""
    _nav_state["nav_started"].clear()
    _nav_state["completed"].clear()
    _nav_state["waypoint_event"].clear()
    _nav_state["route"] = None
    _nav_state["route_id"] = ""
    _nav_state["expected_route_id"] = ""
    _nav_state["cancelled"] = False
    _nav_state["termination"] = ""
    _nav_state["live_header_printed"] = False
    _nav_state["navigation_start_reported"] = False
    _nav_state["navigating"] = False
    _nav_state["current_instruction"] = ""
    _nav_state["next_instruction"] = ""
    _nav_state["heading_degrees"] = None
    _nav_state["expected_heading_degrees"] = None
    _nav_state["motion_state"] = ""
    _nav_state["phone_step_count"] = None
    _nav_state["distance_walked_on_current_step"] = 0.0
    cursor = _current_sse_cursor()

    url = f"http://{phone_ip}:{phone_port}/navigate"
    print("[ANDROID] Sending navigation request...")
    try:
        status_code, reason, headers, response_body = _post_android_json(
            url,
            {
                "source": _to_android_id(start_node),
                "destination": _to_android_id(destination_node),
            },
        )
    except OSError as error:
        print(f"[ANDROID] Could not reach the phone app: {error}")
        speak("I could not connect to the Android app.")
        return
    except ValueError as error:
        print(f"[ANDROID] Invalid HTTP response from Android: {error}")
        speak("Android returned an invalid response.")
        return

    print(f"[ANDROID] HTTP status: {status_code} {reason}".rstrip())
    print(f"[ANDROID] Raw response body ({len(response_body)} bytes):")
    try:
        print(response_body.decode("utf-8"))
    except UnicodeDecodeError:
        print(repr(response_body))

    if headers.get("transfer-encoding", "").lower() not in ("", "identity"):
        print(
            "[ANDROID] Navigation request failed: unsupported HTTP transfer encoding "
            f"{headers['transfer-encoding']!r}."
        )
        speak("Android returned an invalid response.")
        return

    content_length = headers.get("content-length")
    if content_length is not None:
        try:
            declared_length = int(content_length)
        except ValueError:
            print(f"[ANDROID] Warning: invalid Content-Length header {content_length!r}.")
        else:
            if declared_length != len(response_body):
                print(
                    "[ANDROID] Warning: Android Content-Length "
                    f"{declared_length} does not match the {len(response_body)} "
                    "response bytes read to connection close."
                )

    try:
        route = _parse_android_navigation_response(status_code, reason, response_body)
    except AndroidNavigationResponseError as error:
        print(f"[ANDROID] Navigation request failed: {error}")
        speak("Android could not start navigation.")
        return

    _nav_state["route"] = route["response"]
    _nav_state["expected_route_id"] = route["route_id"]
    _nav_state["start"] = route["start"] or source
    _nav_state["destination"] = route["destination"] or destination
    _nav_state["total_dist_m"] = route["total_distance_meters"]
    _nav_state["total_steps"] = len(route["steps"])
    _nav_state["steps"] = route["steps"]
    print("[ANDROID] Route generated successfully.")
    print(
        f"[ROUTE] {_nav_state['start']} -> {_nav_state['destination']} "
        f"({_nav_state['total_dist_m']:.1f} m)"
    )
    if not _follow_pi_sse(cursor):
        speak("Android did not confirm that navigation started.")
        return

    _nav_state["navigating"] = False
    if _nav_state["termination"] == "completed":
        print("\n[NAVIGATION] Completed successfully.")
        speak("Navigation complete.")
    elif _nav_state["termination"] == "cancelled":
        print("\n[NAVIGATION] Cancelled.")


# ── Main ───────────────────────────────────────────────────────────────────────

def main(phone_ip: str, phone_port: int = 8080):
    if not phone_ip.strip():
        raise SystemExit("Provide the Android phone IP with --phone-ip.")
    if not 1 <= phone_port <= 65535:
        raise SystemExit("--phone-port must be between 1 and 65535.")

    http_server = None
    flask_thread = None
    camera_running = None
    camera_thread = None
    cam_started = False
    bridge_started = False
    previous_sigint_handler = signal.getsignal(signal.SIGINT)
    _shutdown_requested.clear()
    signal.signal(signal.SIGINT, _request_shutdown)

    print("Neuro Vision Assist — Indoor Navigation")

    try:
        try:
            bridge_started = start_audio_bridge_if_needed()
        except OSError as error:
            raise SystemExit(
                "Cannot start or reuse the audio bridge on port 5006. "
                "Check whether another service owns that port."
            ) from error

        # Bind before starting the thread so a port conflict is reported at startup.
        try:
            http_server = ReadyThreadedWSGIServer(
                "0.0.0.0",
                PI_HTTP_PORT,
                _flask_app,
                handler=QuietRequestHandler,
            )
        except OSError as error:
            raise SystemExit(
                f"Cannot start indoor navigation: port {PI_HTTP_PORT} is already in use. "
                "Stop phone_gps_server.py or the other service using that port."
            ) from error
        flask_thread = threading.Thread(
            target=http_server.serve_forever, daemon=True, name="PiHTTPServer",
        )
        flask_thread.start()
        if not http_server.serve_loop_ready.wait(timeout=2.0):
            raise RuntimeError("Pi HTTP server did not enter its serving loop.")
        _start_instruction_tts_worker()
        print(f"[READY] Pi event stream on {PI_HTTP_PORT}; Android app {phone_ip}:{phone_port}.")

        # Start camera + YOLO.
        if _CAM_OK and _YOLO_OK:
            if not open_camera():
                print("[WARN] Camera not found. Running without obstacle detection.")
            else:
                print(f"[OK] Camera: {FRAME_WIDTH}x{FRAME_HEIGHT}")
                start_inference_thread()
                camera_running = threading.Event()
                camera_running.set()
                camera_thread = threading.Thread(
                    target=_camera_thread, args=(camera_running,), daemon=True,
                    name="Camera",
                )
                camera_thread.start()
                cam_started = True
        else:
            print("[WARN] Camera/YOLO disabled — install ultralytics for obstacle detection.")

        # Wait for laptop audio client.
        print("[READY] Waiting for laptop audio client...")
        for _ in range(30):
            if _shutdown_requested.is_set():
                break
            if is_connected():
                break
            _shutdown_requested.wait(timeout=1)

        if not _shutdown_requested.is_set() and not is_connected():
            raise SystemExit(
                "Laptop audio client did not connect. Start laptop/audio_client.py "
                "with this Raspberry Pi's IP and restart."
            )

        # Run navigation sessions in a loop.
        while not _shutdown_requested.is_set():
            _run_navigation_session(phone_ip, phone_port)
            _shutdown_requested.wait(timeout=2)
    except KeyboardInterrupt:
        _request_shutdown()
        print("\n[OK] System stopped.")
    finally:
        _request_shutdown()
        if camera_running is not None:
            camera_running.clear()
        if cam_started:
            close_camera()
            stop_inference_thread()
        if camera_thread and camera_thread is not threading.current_thread():
            camera_thread.join(timeout=5.0)
            if camera_thread.is_alive():
                print("[WARN] Camera thread did not stop within 5 seconds.")
        if http_server is not None:
            _close_sse_subscribers()
            if (
                flask_thread
                and flask_thread.is_alive()
                and http_server.serve_loop_ready.wait(timeout=1.0)
                and threading.current_thread() is not flask_thread
            ):
                http_server.shutdown()
            http_server.server_close()
            if flask_thread and flask_thread is not threading.current_thread():
                flask_thread.join(timeout=5.0)
                if flask_thread.is_alive():
                    print("[WARN] Pi HTTP server thread did not stop within 5 seconds.")
        if bridge_started:
            stop_bridge()
        signal.signal(signal.SIGINT, previous_sigint_handler)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Neuro Vision Assist indoor navigation")
    configured_phone_ip = os.environ.get("NEURO_VISION_PHONE_IP") or None
    parser.add_argument(
        "--phone-ip",
        default=configured_phone_ip,
        required=configured_phone_ip is None,
        help="Android phone IP shown in the app's Debug/Pi tab",
    )
    parser.add_argument(
        "--phone-port",
        type=int,
        default=8080,
        help="Android app HTTP port (default: 8080)",
    )
    arguments = parser.parse_args()
    main(arguments.phone_ip, arguments.phone_port)
