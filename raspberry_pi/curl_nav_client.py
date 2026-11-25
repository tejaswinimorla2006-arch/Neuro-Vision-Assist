"""
curl_nav_client.py  –  Neuro Vision Assist Raspberry Pi
========================================================
Raspberry Pi side of the voice-command navigation pipeline.

Role
----
1. Listen to the user's voice (via laptop microphone + audio_bridge).
2. Resolve destination and start location from speech.
3. Send a single `curl` POST to the Android phone to trigger navigation.
4. Open a persistent `curl -N` Server-Sent Events (SSE) stream and display
   every real-time navigation instruction / waypoint in the terminal and
   speak it aloud through the earbuds.

The phone app does ALL calculation. The Pi only:
  • sends voice command → phone via curl POST /navigate
  • receives navigation events ← phone via curl GET  /events  (SSE)
  • speaks / displays the instruction

Run
---
    cd raspberry_pi
    python3 curl_nav_client.py --phone-ip <PHONE_IP> --phone-port 8080

Arguments
---------
  --phone-ip    IP address of the Android phone (required)
  --phone-port  Port of the phone HTTP server   (default: 8080)

Dependencies
------------
  • Python 3.8+
  • requests  (pip install requests)
  • audio_bridge (already in raspberry_pi/)
"""

import argparse
import json
import sys
import threading
import time
from typing import Optional

try:
    import requests
except ImportError:
    print("[ERROR] 'requests' package not found. Install with: pip install requests")
    sys.exit(1)

# ---------------------------------------------------------------------------
# Audio bridge (TTS / microphone via laptop)
# ---------------------------------------------------------------------------
sys.path.insert(0, __file__.rsplit("/", 1)[0])

try:
    from audio_bridge import speak, listen, is_connected
    _AUDIO_OK = True
except ImportError as _e:
    print(f"[WARN] audio_bridge unavailable ({_e}). Using print-only mode.")
    _AUDIO_OK = False
    def speak(text): print(f"[TTS] {text}")
    def listen(prompt=""): return input(f"[INPUT] {prompt} > ")
    def is_connected(): return True

# ---------------------------------------------------------------------------
# Location aliases – map spoken words → Android node IDs
# ---------------------------------------------------------------------------
_LOCATION_ALIASES = {
    # LH lecture halls
    "lh201": "LH-201",  "lh 201": "LH-201",  "l h 2 0 1": "LH-201",
    "lh202": "LH-202",  "lh 202": "LH-202",  "l h 2 0 2": "LH-202",
    "lh203": "LH-203",  "lh 203": "LH-203",  "l h 2 0 3": "LH-203",
    "lh204": "LH-204",  "lh 204": "LH-204",  "l h 2 0 4": "LH-204",
    "lh205": "LH-205",  "lh 205": "LH-205",  "l h 2 0 5": "LH-205",
    "lh206": "LH-206",  "lh 206": "LH-206",  "l h 2 0 6": "LH-206",
    "lh207": "LH-207",  "lh 207": "LH-207",  "l h 2 0 7": "LH-207",
    # Labs
    "l208": "L-208",  "l 208": "L-208",  "lab 208": "L-208",
    "l209": "L-209",  "l 209": "L-209",  "lab 209": "L-209",
    "l210": "L-210",  "l 210": "L-210",  "lab 210": "L-210",
    "l211": "L-211",  "l 211": "L-211",  "lab 211": "L-211",
    "l212": "L-212",  "l 212": "L-212",  "lab 212": "L-212",
    "l213": "L-213",  "l 213": "L-213",  "lab 213": "L-213",
    # Common areas
    "student lounge": "Student Lounge",  "lounge": "Student Lounge",
    "library": "Library",  "department library": "Library",
    "washroom": "Washroom",  "toilet": "Washroom",  "restroom": "Washroom",
    "staff room": "Staff Room",  "staff": "Staff Room",
    "staff wc": "Staff WC",  "staff washroom": "Staff WC",
    "lift": "Lift",  "elevator": "Lift",
    "stairs": "Stairs (West)",  "staircase": "Stairs (West)",
    "stairs west": "Stairs (West)",
    "stairs east": "Stairs (East)",
    "balcony": "Balcony",
}

_WORD_DIGITS = {
    "zero": "0", "oh": "0", "o": "0",
    "one": "1", "two": "2", "three": "3",
    "four": "4", "five": "5", "six": "6",
    "seven": "7", "eight": "8", "nine": "9",
}


def _words_to_digits(text: str) -> str:
    return " ".join(_WORD_DIGITS.get(w, w) for w in text.split())


def resolve_location(text: str) -> Optional[str]:
    """Resolve spoken text to an Android node ID."""
    import re
    raw = text.strip().lower()

    # 1. Direct alias lookup
    if raw in _LOCATION_ALIASES:
        return _LOCATION_ALIASES[raw]

    # 2. Strip navigation prefixes
    cleaned = re.sub(
        r"^(i am at|i'm at|i want to go to|take me to|navigate to|go to|"
        r"guide me to|directions to|route to|start from|from|at|in|near)\s+",
        "", raw,
    ).strip()

    if cleaned in _LOCATION_ALIASES:
        return _LOCATION_ALIASES[cleaned]

    # 3. Convert spoken digit words
    cleaned_d = _words_to_digits(cleaned)
    raw_d     = _words_to_digits(raw)

    for candidate in (cleaned, cleaned_d, raw, raw_d):
        if candidate in _LOCATION_ALIASES:
            return _LOCATION_ALIASES[candidate]

    # 4. Collapse digit sequences and try room prefixes
    for source in (cleaned_d, raw_d):
        collapsed = re.sub(r"(\d)\s+(\d)", r"\1\2", source)
        collapsed = re.sub(r"(\d)\s+(\d)", r"\1\2", collapsed)
        for m in re.finditer(r"\d+", collapsed):
            ds = m.group()
            num = ds[-3:] if len(ds) > 3 else ds
            if len(num) == 3:
                try:
                    n = int(num)
                    if 201 <= n <= 207:
                        return f"LH-{n}"
                    if 208 <= n <= 213:
                        return f"L-{n}"
                except ValueError:
                    pass

    # 5. Partial substring match
    for alias, node_id in _LOCATION_ALIASES.items():
        if len(alias) >= 3 and alias in cleaned_d:
            return node_id

    return None


# ---------------------------------------------------------------------------
# Voice helpers
# ---------------------------------------------------------------------------

def _ask_location(prompt: str, max_attempts: int = 3) -> Optional[str]:
    for attempt in range(max_attempts):
        if attempt == 0:
            raw = listen(prompt)
        else:
            time.sleep(0.5)
            raw = listen("Please say the room name or number clearly.")

        if not raw:
            if attempt < max_attempts - 1:
                speak("I didn't catch that. Please try again.")
                time.sleep(3.0)
            continue

        print(f"[VOICE] {raw}")
        node = resolve_location(raw)
        if node:
            print(f"[INFO] Resolved '{raw}' → {node}")
            return node

        speak("I don't recognise that location. Please say a room name such as LH-206 or Student Lounge.")
        time.sleep(4.0)
    return None


# ---------------------------------------------------------------------------
# Phone HTTP calls via requests (internally uses libcurl on most platforms)
# ---------------------------------------------------------------------------

def phone_url(ip: str, port: int, path: str) -> str:
    return f"http://{ip}:{port}{path}"


def navigate(phone_ip: str, phone_port: int, start: str, destination: str) -> dict:
    """POST /navigate and return the JSON response."""
    url = phone_url(phone_ip, phone_port, "/navigate")
    payload = {"start": start, "destination": destination}
    print(f"\n[→ Phone] POST {url}")
    print(f"[→ Phone] {{\"start\": \"{start}\", \"destination\": \"{destination}\"}}")
    try:
        resp = requests.post(url, json=payload, timeout=15)
        data = resp.json()
        print(f"[← Phone] {resp.status_code} {data}")
        return data
    except Exception as e:
        print(f"[ERROR] curl POST /navigate failed: {e}")
        return {"status": "error", "message": str(e)}


def get_status(phone_ip: str, phone_port: int) -> dict:
    """GET /status – current navigation state snapshot."""
    url = phone_url(phone_ip, phone_port, "/status")
    try:
        resp = requests.get(url, timeout=5)
        return resp.json()
    except Exception as e:
        print(f"[ERROR] curl GET /status failed: {e}")
        return {}


def ping(phone_ip: str, phone_port: int) -> bool:
    """GET /ping – check phone server is reachable."""
    url = phone_url(phone_ip, phone_port, "/ping")
    try:
        resp = requests.get(url, timeout=5)
        data = resp.json()
        print(f"[PING] {data}")
        return resp.status_code == 200
    except Exception as e:
        print(f"[PING FAILED] {e}")
        return False


# ---------------------------------------------------------------------------
# SSE event stream thread
# ---------------------------------------------------------------------------

_last_instruction = ""
_nav_completed    = threading.Event()
_sse_response_lock = threading.Lock()
_sse_response: Optional[requests.Response] = None


def _stream_events(
    phone_ip: str, phone_port: int, stop_event: threading.Event,
):
    """
    Open a curl-style GET /events (Server-Sent Events) stream.
    Runs in a background thread; prints and speaks every navigation event.
    """
    global _last_instruction, _sse_response
    url = phone_url(phone_ip, phone_port, "/events")
    print(f"\n[SSE] Connecting to {url} ...")

    while not stop_event.is_set():
        try:
            with requests.get(url, stream=True, timeout=None) as resp:
                with _sse_response_lock:
                    _sse_response = resp
                    should_stop = stop_event.is_set()
                if should_stop:
                    resp.close()
                    return
                print(f"[SSE] Connected — listening for navigation commands ...")
                for raw_line in resp.iter_lines(decode_unicode=True):
                    if stop_event.is_set():
                        break
                    if not raw_line:
                        continue
                    if not raw_line.startswith("data:"):
                        continue
                    json_str = raw_line[5:].strip()
                    if not json_str:
                        continue

                    try:
                        event = json.loads(json_str)
                    except json.JSONDecodeError:
                        continue

                    _handle_event(event)

        except requests.RequestException as e:
            if stop_event.is_set():
                break
            print(f"\n[SSE] Stream disconnected ({e}). Reconnecting in 3 s ...")
            stop_event.wait(3)
        except Exception as e:
            if stop_event.is_set():
                break
            print(f"\n[SSE] Stream disconnected ({e}). Reconnecting in 3 s ...")
            stop_event.wait(3)
        finally:
            with _sse_response_lock:
                _sse_response = None


def _stop_event_stream(stop_event: Optional[threading.Event]):
    if stop_event is None:
        return
    stop_event.set()
    with _sse_response_lock:
        response = _sse_response
    if response is not None:
        response.close()


def _handle_event(event: dict):
    """Process a single navigation event from the phone."""
    global _last_instruction
    ev_type     = event.get("type", "")
    instruction = event.get("instruction", "")
    remaining   = event.get("distance_remaining_meters", 0.0)
    current_loc = event.get("current_location", "")
    next_loc    = event.get("next_location", "")
    step_idx    = event.get("current_step_index", "")
    is_nav      = event.get("is_navigating", False)

    # ── Display in terminal ─────────────────────────────────────────────────
    print()
    print(f"╔══════════════════════════════════════════════════════")
    print(f"║ EVENT        : {ev_type}")
    if instruction:
        print(f"║ INSTRUCTION  : {instruction}")
    if remaining:
        print(f"║ REMAINING    : {remaining:.1f} m")
    if current_loc:
        print(f"║ CURRENT      : {current_loc}")
    if next_loc:
        print(f"║ NEXT         : {next_loc}")
    if step_idx != "":
        print(f"║ STEP         : {step_idx}")
    print(f"╚══════════════════════════════════════════════════════")

    # ── Speak the instruction ───────────────────────────────────────────────
    if instruction and instruction != _last_instruction:
        _last_instruction = instruction
        speak(instruction)

    # ── Flag completion ─────────────────────────────────────────────────────
    if ev_type in ("NAVIGATION_COMPLETED", "NAVIGATION_CANCELLED"):
        _nav_completed.set()

    # ── Obstacle / off-route announcements ──────────────────────────────────
    if ev_type == "NAVIGATION_INSTRUCTION" and instruction:
        speak(instruction)


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

def run(phone_ip: str, phone_port: int):
    print("=" * 56)
    print("  Neuro Vision Assist — Raspberry Pi curl Client")
    print("=" * 56)
    print(f"  Phone IP   : {phone_ip}")
    print(f"  Phone Port : {phone_port}")
    print("=" * 56)

    # Reuse the audio bridge owned by run_indoor_nav.py or audio_bridge.py.
    if _AUDIO_OK:
        print("[INFO] Waiting for the existing audio bridge and laptop audio client...")
        print("[INFO] For curl mode, start `python3 audio_bridge.py` in another Pi terminal.")
        for _ in range(20):
            if is_connected():
                print("[OK] Laptop audio connected.")
                break
            time.sleep(1)
        else:
            print("[WARN] Laptop audio not connected. Continuing anyway.")

    # 2. Ping phone server
    print(f"\n[INFO] Pinging phone server at {phone_ip}:{phone_port} ...")
    if not ping(phone_ip, phone_port):
        print("[WARN] Phone server unreachable. Make sure the app is open and on the same Wi-Fi.")

    # 3. Main navigation loop
    stream_thread = None
    stream_stop = None
    try:
        while True:
            # Reset
            global _last_instruction
            _last_instruction = ""
            _nav_completed.clear()

            # Ask destination via voice
            speak("Welcome to Neuro Vision Assist. Where would you like to go?")
            destination = _ask_location("")
            if destination is None:
                speak("I could not understand your destination. Please try again.")
                time.sleep(2)
                continue

            # Ask start location
            start = _ask_location("Where are you currently located?")
            if start is None:
                speak("I could not understand your start location. Please try again.")
                time.sleep(2)
                continue

            if start == destination:
                speak(f"You are already at {destination}.")
                time.sleep(2)
                continue

            speak(f"Calculating route from {start} to {destination}. Please wait.")

            # 4. Send curl POST /navigate to phone
            result = navigate(phone_ip, phone_port, start, destination)

            if result.get("status") != "success":
                err = result.get("message", "Unknown error")
                speak(f"Navigation error: {err}")
                print(f"[ERROR] {err}")
                time.sleep(2)
                continue

            total_dist = result.get("total_distance_meters", 0.0)
            first_inst = result.get("first_instruction", "")
            speak(f"Route ready. Total distance {total_dist:.1f} metres. {first_inst}")

            # 5. Start SSE stream thread to receive real-time instructions
            stream_stop = threading.Event()
            stream_thread = threading.Thread(
                target=_stream_events,
                args=(phone_ip, phone_port, stream_stop),
                daemon=True,
                name="SSE-Stream",
            )
            stream_thread.start()

            # 6. Wait for navigation to complete
            print("[INFO] Navigation started. Waiting for completion ...")
            while not _nav_completed.wait(timeout=1.0):
                # Optionally poll status
                pass

            _stop_event_stream(stream_stop)
            stream_thread.join(timeout=5.0)
            stream_thread = None
            stream_stop = None
            speak("Navigation complete. Have a great day!")
            print("\n[INFO] Navigation complete.")
            time.sleep(3)

    except KeyboardInterrupt:
        print("\n[OK] Stopped.")
    finally:
        _stop_event_stream(stream_stop)
        if stream_thread and stream_thread is not threading.current_thread():
            stream_thread.join(timeout=5.0)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def _parse_args():
    p = argparse.ArgumentParser(description="Neuro Vision Assist — Pi curl Client")
    p.add_argument(
        "--phone-ip", required=True,
        help="IP address of the Android phone (shown in Debug/Pi tab)",
    )
    p.add_argument(
        "--phone-port", type=int, default=8080,
        help="Port of the phone HTTP server (default: 8080)",
    )
    return p.parse_args()


if __name__ == "__main__":
    args = _parse_args()
    run(args.phone_ip, args.phone_port)
