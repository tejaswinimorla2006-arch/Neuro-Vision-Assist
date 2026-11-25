"""
tts_manager.py
Text-to-Speech through espeak-ng and the configured PulseAudio Bluetooth sink.
"""

import os
import shutil
import subprocess
import tempfile
import threading

_lock = threading.Lock()
_BLUETOOTH_SINK = "bluez_sink.18_95_52_A7_28_7D.a2dp_sink"


def _bluetooth_sink_available():
    pactl = shutil.which("pactl")
    if pactl is None:
        print("[TTS] pactl is unavailable; cannot verify the Bluetooth audio sink.")
        return False

    try:
        result = subprocess.run(
            [pactl, "list", "short", "sinks"],
            capture_output=True,
            text=True,
            timeout=3,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as error:
        print(f"[TTS] Could not query PulseAudio sinks: {error}")
        return False

    if any(
        len(fields := line.split()) >= 2 and fields[1] == _BLUETOOTH_SINK
        for line in result.stdout.splitlines()
    ):
        return True

    print(f"[TTS] Bluetooth sink {_BLUETOOTH_SINK} is unavailable; speech was not played.")
    return False


def _speak(text: str):
    with _lock:
        wav_file = None
        try:
            espeak = shutil.which("espeak-ng")
            paplay = shutil.which("paplay")
            if espeak is None:
                print("[TTS] espeak-ng is unavailable; cannot generate speech.")
                return
            if paplay is None:
                print("[TTS] paplay is unavailable; cannot play speech through PulseAudio.")
                return
            if not _bluetooth_sink_available():
                return

            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
                wav_file = f.name

            subprocess.run(
                [espeak, "-s", "150", "-w", wav_file, text],
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )

            subprocess.run(
                [paplay, f"--device={_BLUETOOTH_SINK}", wav_file],
                capture_output=True,
                text=True,
                timeout=60,
                check=True,
            )

        except subprocess.CalledProcessError as error:
            message = " ".join((error.stderr or str(error)).split())[:200]
            command = os.path.basename(error.cmd[0])
            print(f"[TTS] {command} failed: {message}")
        except (OSError, subprocess.SubprocessError) as error:
            print(f"[TTS] PulseAudio speech playback failed: {error}")

        finally:
            if wav_file and os.path.exists(wav_file):
                try:
                    os.remove(wav_file)
                except OSError as error:
                    print(f"[TTS] Could not remove temporary audio file: {error}")


def speak(text: str, blocking: bool = False):
    print(f"[SPEAK] {text}")

    if blocking:
        _speak(text)
    else:
        threading.Thread(
            target=_speak,
            args=(text,),
            daemon=True
        ).start()
