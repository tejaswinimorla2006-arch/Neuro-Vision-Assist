"""
audio_client.py  –  Laptop Audio Client, Neuro Vision Assist
=============================================================
Runs on the LAPTOP.  Provides:
  • Microphone STT  (Google Speech Recognition via SpeechRecognition)
  • Earbud TTS      (pyttsx3 → connected audio output)
  • Bidirectional TCP link to Raspberry Pi

Protocol (newline-delimited JSON over TCP port 5006):
  Pi  → Laptop:  {"cmd": "SPEAK",   "text": "..."}
                 {"cmd": "LISTEN",  "prompt": "..."}
                 {"cmd": "PING"}
  Laptop → Pi:   {"cmd": "VOICE",   "text": "..."}
                 {"cmd": "PONG"}
                 {"cmd": "ERROR",   "reason": "..."}

Run:
    python3 laptop/audio_client.py
"""

from array import array
import json
import math
import os
from queue import Queue
import socket
import sys
import threading
import time

import pyttsx3
import speech_recognition as sr

# ── Configuration ──────────────────────────────────────────────────────────────
import argparse
_parser = argparse.ArgumentParser(description="Neuro Vision Assist — Laptop Audio Client")
_parser.add_argument("--pi-host", default="127.0.0.1", help="Raspberry Pi IP address")
_parser.add_argument("--pi-port", type=int, default=5006, help="Audio bridge port")
_parser.add_argument(
    "--language",
    default=os.environ.get("NEURO_VISION_STT_LANGUAGE", "en-IN"),
    help="Speech recognition locale (default: en-IN)",
)
_parser.add_argument("--mic-index", type=int, help="Microphone device index")
_parser.add_argument(
    "--sample-rate",
    type=int,
    help="Microphone sample rate in Hz (default: selected device's native rate)",
)
_parser.add_argument("--list-mics", action="store_true", help="List microphones and exit")
_parser.add_argument("--mic-test", action="store_true", help="Capture and recognize one test phrase, then exit")
_args, _ = _parser.parse_known_args()

PI_HOST = _args.pi_host
PI_PORT = _args.pi_port
STT_LANGUAGE = _args.language
STT_FALLBACK_LANGUAGE = "en-US" if STT_LANGUAGE != "en-US" else "en-IN"
MIC_INDEX = _args.mic_index
MIC_SAMPLE_RATE = _args.sample_rate
RECONNECT_DELAY = 3.0

# ── TTS engine ─────────────────────────────────────────────────────────────────
_tts_lock   = threading.Lock()
_tts_engine = None
_speech_queue: Queue[str] = Queue()

def _init_tts():
    global _tts_engine
    try:
        _tts_engine = pyttsx3.init()
        _tts_engine.setProperty("rate", 150)
        _tts_engine.setProperty("volume", 1.0)
        print("[OK] Earbuds audio output initialized.")
        return True
    except Exception as e:
        print(f"[ERROR] TTS init failed: {e}")
        return False

def _speak(text: str):
    if _tts_engine is None:
        return
    with _tts_lock:
        try:
            _tts_engine.say(text)
            _tts_engine.runAndWait()
        except Exception as e:
            print(f"[TTS ERROR] {e}")


def _speech_worker():
    while True:
        text = _speech_queue.get()
        try:
            _speak(text)
        finally:
            _speech_queue.task_done()


# ── STT ────────────────────────────────────────────────────────────────────────
_recognizer = sr.Recognizer()
_recognizer.pause_threshold = 1.5       # wait 1.5s of silence before stopping
_recognizer.non_speaking_duration = 0.8
_recognizer.dynamic_energy_threshold = True
_recognizer.energy_threshold = 300
_recognizer.dynamic_energy_adjustment_damping = 0.15
_recognizer.operation_timeout = 12

def _input_devices():
    pyaudio = sr.Microphone.get_pyaudio()
    audio = pyaudio.PyAudio()
    try:
        devices = []
        for index in range(audio.get_device_count()):
            info = audio.get_device_info_by_index(index)
            if info.get("maxInputChannels", 0) > 0:
                devices.append((index, info))
        return devices, audio.get_default_input_device_info()
    finally:
        audio.terminate()


def _sample_metrics(frame_data: bytes, sample_width: int) -> tuple[float, int]:
    if sample_width != 2 or len(frame_data) < 2:
        return 0.0, 0
    usable_data = frame_data[:len(frame_data) - (len(frame_data) % 2)]
    samples = array("h")
    samples.frombytes(usable_data)
    if sys.byteorder != "little":
        samples.byteswap()
    if not samples:
        return 0.0, 0
    rms = math.sqrt(sum(sample * sample for sample in samples) / len(samples))
    peak = max(abs(sample) for sample in samples)
    return rms, peak


def _list_microphones():
    try:
        devices, default_device = _input_devices()
    except Exception as error:
        print(f"[MIC ERROR] Could not enumerate audio inputs: {error}")
        return
    default_index = int(default_device["index"])
    listed_default = False
    for index, info in devices:
        marker = " (system default)" if index == default_index else ""
        listed_default = listed_default or index == default_index
        print(
            f"{index}: {info['name']} | input channels={int(info['maxInputChannels'])} "
            f"| native rate={int(info['defaultSampleRate'])} Hz{marker}"
        )
    if not listed_default:
        print(
            f"System default: {default_device['name']} (reported index {default_index}); "
            "use the default without --mic-index."
        )


def _init_stt() -> bool:
    global MIC_SAMPLE_RATE
    try:
        devices, default_device = _input_devices()
        if MIC_INDEX is None:
            info = default_device
            device_label = f"system default ({info['name']})"
        else:
            info = next((device for index, device in devices if index == MIC_INDEX), None)
            if info is None:
                raise OSError(f"Microphone device {MIC_INDEX} is not an available audio input.")
            device_label = f"{MIC_INDEX}: {info['name']}"
        if info.get("maxInputChannels", 0) <= 0:
            raise OSError(f"Selected device has no input channels: {device_label}.")
        if MIC_SAMPLE_RATE is None:
            MIC_SAMPLE_RATE = int(info["defaultSampleRate"])
        if MIC_SAMPLE_RATE <= 0:
            raise ValueError("Microphone sample rate must be positive.")

        with sr.Microphone(
            device_index=MIC_INDEX,
            sample_rate=MIC_SAMPLE_RATE,
            chunk_size=1024,
        ) as src:
            _recognizer.adjust_for_ambient_noise(src, duration=1.5)
            check_chunks = max(1, int(0.5 * MIC_SAMPLE_RATE / src.CHUNK))
            check_audio = b"".join(
                src.stream.read(src.CHUNK)
                for _ in range(check_chunks)
            )
        rms, peak = _sample_metrics(check_audio, 2)
        print(
            f"[MIC] Input {device_label} | {MIC_SAMPLE_RATE} Hz mono, "
            f"16-bit | ambient RMS={rms:.1f}, peak={peak} | "
            f"speech threshold={_recognizer.energy_threshold:.1f}"
        )
        if peak == 0:
            print("[MIC ERROR] The selected input returned silent samples; choose the active microphone.")
            return False
        else:
            print("[OK] Microphone capture verified with non-zero samples.")
        print("[OK] Speech recognition ready.")
        return True
    except Exception as e:
        print(f"[ERROR] Microphone init failed: {e}")
        return False

def _listen(prompt: str = "") -> str:
    """Speak prompt then listen. Returns recognised text or '' on failure."""
    if prompt:
        _speak(prompt)
        time.sleep(0.3)
    try:
        print("[MIC] Listening for speech (10 s start timeout)...")
        with sr.Microphone(
            device_index=MIC_INDEX,
            sample_rate=MIC_SAMPLE_RATE,
            chunk_size=1024,
        ) as src:
            audio = _recognizer.listen(src, timeout=10, phrase_time_limit=12)
        rms, peak = _sample_metrics(audio.frame_data, audio.sample_width)
        duration = len(audio.frame_data) / (audio.sample_width * audio.sample_rate)
        print(f"[MIC] Speech captured: {duration:.2f} s | RMS={rms:.1f} | peak={peak}")
        if peak == 0:
            print("[MIC ERROR] Captured phrase contains only silent samples.")
            return ""
        for language in (STT_LANGUAGE, STT_FALLBACK_LANGUAGE):
            try:
                text = _recognizer.recognize_google(audio, language=language)
                if text.strip():
                    print(f"[STT] Recognized ({language}): {text.strip()}")
                    return text.strip()
            except sr.UnknownValueError:
                continue
        print("[STT] Speech was captured but could not be understood in either configured locale.")
        return ""
    except sr.WaitTimeoutError:
        print("[MIC] No speech detected before the 10-second timeout.")
        return ""
    except sr.UnknownValueError:
        return ""
    except sr.RequestError as e:
        print(f"[VOICE] STT service error: {e}")
        return ""
    except Exception as e:
        print(f"[VOICE] Error: {e}")
        return ""

# ── TCP connection to Pi ───────────────────────────────────────────────────────

def _send(sock: socket.socket, obj: dict) -> bool:
    try:
        sock.sendall((json.dumps(obj) + "\n").encode())
        return True
    except OSError:
        print(f"[NET ERROR] Could not send {obj.get('cmd', 'message')} to the Pi.")
        return False


def _send_recognized_text(sock: socket.socket, text: str):
    if _send(sock, {"cmd": "VOICE", "text": text}):
        print("[NET] Recognized text sent to the Pi over port 5006.")

def _run_client():
    connection_failed = False
    while True:
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(10.0)
            sock.connect((PI_HOST, PI_PORT))
            sock.settimeout(None)
            print("[NET] Connected to Pi.")
            connection_failed = False
            _handle_connection(sock)
        except (ConnectionRefusedError, OSError) as e:
            if not connection_failed:
                print(f"[NET] Waiting for Pi audio bridge at {PI_HOST}:{PI_PORT}.")
            connection_failed = True
        except KeyboardInterrupt:
            print("\n[OK] Audio client stopped.")
            sys.exit(0)
        finally:
            if sock is not None:
                sock.close()
        time.sleep(RECONNECT_DELAY)

def _handle_connection(sock: socket.socket):
    buf = ""
    try:
        while True:
            chunk = sock.recv(4096).decode(errors="replace")
            if not chunk:
                print("[NET] Pi disconnected.")
                return
            buf += chunk
            while "\n" in buf:
                line, buf = buf.split("\n", 1)
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                _dispatch(sock, msg)
    except OSError:
        print("[NET] Pi connection interrupted.")

def _dispatch(sock: socket.socket, msg: dict):
    cmd = msg.get("cmd", "")

    if cmd == "PING":
        _send(sock, {"cmd": "PONG"})

    elif cmd == "SPEAK":
        text = msg.get("text", "")
        if text:
            _speech_queue.put(text)

    elif cmd == "LISTEN":
        prompt = msg.get("prompt", "")
        # Run in thread so we don't block the receive loop
        def _do_listen():
            text = _listen(prompt)
            if text:
                _send_recognized_text(sock, text)
            else:
                _send(sock, {"cmd": "ERROR", "reason": "no_speech"})
        threading.Thread(target=_do_listen, daemon=True).start()

    elif cmd == "SPEAK_AND_LISTEN":
        prompt = msg.get("prompt", "")
        def _do_speak_listen():
            text = _listen(prompt)
            if text:
                _send_recognized_text(sock, text)
            else:
                _send(sock, {"cmd": "ERROR", "reason": "no_speech"})
        threading.Thread(target=_do_speak_listen, daemon=True).start()

# ── Entry point ────────────────────────────────────────────────────────────────

def main():
    if _args.list_mics:
        _list_microphones()
        return

    stt_ok = _init_stt()
    if _args.mic_test:
        if stt_ok:
            text = _listen()
            print(f"[MIC TEST] Recognized text: {text or '<none>'}")
            return
        sys.exit(1)

    tts_ok = _init_tts()

    if not tts_ok:
        print("[WARN] TTS unavailable — text output only.")
    if not stt_ok:
        print("[ERROR] Microphone unavailable. Cannot continue.")
        sys.exit(1)

    threading.Thread(target=_speech_worker, daemon=True, name="SpeechQueue").start()
    print("[READY] Laptop audio client.")
    _run_client()

if __name__ == "__main__":
    main()
