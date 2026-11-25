"""
audio_bridge.py  –  Raspberry Pi Side, Neuro Vision Assist
===========================================================
Manages the TCP connection to the laptop audio client.
Provides speak() and listen() that route through the laptop's
microphone and earbuds.

Protocol: newline-delimited JSON on port 5006.
"""

import json
import os
import socket
import stat
import threading
import time
from typing import Optional

try:
    from config import BRIDGE_PORT
except ImportError:
    BRIDGE_PORT = 5006

LISTEN_TIMEOUT = 60.0   # includes microphone capture and online speech recognition
_IPC_SOCKET_PATH = os.environ.get(
    "NEURO_VISION_AUDIO_BRIDGE_SOCKET",
    os.path.join(
        os.path.expanduser("~"), ".cache", "neuro-vision-assist",
        "audio_bridge.sock",
    ),
)

_conn_lock   = threading.Lock()
_conn: Optional[socket.socket] = None
_connected   = False
_server_lock = threading.Lock()
_server_sock: Optional[socket.socket] = None
_ipc_server_sock: Optional[socket.socket] = None
_ipc_server_thread: Optional[threading.Thread] = None
_stop_event = threading.Event()

_voice_event = threading.Event()
_voice_result: Optional[str] = None
_voice_lock  = threading.Lock()

_server_thread: Optional[threading.Thread] = None


# ── Server (Pi listens; laptop connects) ───────────────────────────────────────

def _accept_loop(server_sock: socket.socket):
    global _conn, _connected
    print(f"[READY] Audio bridge listening on port {BRIDGE_PORT}.")
    while not _stop_event.is_set():
        try:
            conn, _ = server_sock.accept()
            with _conn_lock:
                if _conn:
                    try:
                        _conn.close()
                    except Exception:
                        pass
                _conn = conn
                _connected = True
            print("[READY] Laptop audio client connected.")
            _receive_loop(conn)
        except socket.timeout:
            continue
        except OSError as e:
            if not _stop_event.is_set():
                print(f"[BRIDGE] Accept failed: {e}")
            break
        except Exception as e:
            print(f"[BRIDGE] Accept error: {e}")
    with _conn_lock:
        _connected = False


def _ipc_accept_loop(server_sock: socket.socket):
    while not _stop_event.is_set():
        try:
            conn, _ = server_sock.accept()
        except socket.timeout:
            continue
        except OSError as e:
            if not _stop_event.is_set():
                print(f"[BRIDGE] Local control socket failed: {e}")
            break
        threading.Thread(
            target=_handle_ipc_connection, args=(conn,), daemon=True,
            name="AudioBridgeIPCClient",
        ).start()


def _handle_ipc_connection(conn: socket.socket):
    try:
        with conn:
            request_line = b""
            while not request_line.endswith(b"\n"):
                chunk = conn.recv(4096)
                if not chunk:
                    return
                request_line += chunk
            request = json.loads(request_line.decode("utf-8"))
            command = request.get("cmd")
            if command == "STATUS":
                response = {"running": True}
            elif command == "CONNECTED":
                response = {"connected": _is_connected_local()}
            elif command == "SEND":
                response = {"sent": _send_local(request.get("message", {}))}
            elif command == "LISTEN":
                response = {"text": _listen_local(request.get("prompt", ""))}
            else:
                response = {"error": "Unsupported audio bridge command"}
            conn.sendall((json.dumps(response) + "\n").encode())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, AttributeError) as e:
        print(f"[BRIDGE] Local audio request failed: {e}")


def _receive_loop(conn: socket.socket):
    global _conn, _connected, _voice_result
    buf = ""
    try:
        while True:
            chunk = conn.recv(4096).decode(errors="replace")
            if not chunk:
                break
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
                _handle_msg(msg)
    except Exception:
        pass
    finally:
        with _conn_lock:
            if _conn is conn:
                _connected = False
                _conn = None
        try:
            conn.close()
        except OSError:
            pass
        print("[WARN] Laptop audio client disconnected.")
        # Unblock any pending listen()
        with _voice_lock:
            _voice_result = None
        _voice_event.set()


def _handle_msg(msg: dict):
    global _voice_result
    cmd = msg.get("cmd", "")
    if cmd == "PONG":
        pass
    elif cmd == "VOICE":
        print(f"[VOICE INPUT] Received from laptop: {msg.get('text', '')}")
        with _voice_lock:
            _voice_result = msg.get("text", "")
        _voice_event.set()
    elif cmd == "ERROR":
        print("[VOICE] Laptop did not detect or recognize speech.")
        with _voice_lock:
            _voice_result = ""
        _voice_event.set()


# ── Public API ─────────────────────────────────────────────────────────────────

def start():
    """Start the audio bridge server. Call once at startup."""
    global _server_sock, _server_thread, _ipc_server_sock, _ipc_server_thread
    with _server_lock:
        if _server_thread and _server_thread.is_alive():
            return
        _stop_event.clear()
        server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            ipc_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        except OSError:
            server_sock.close()
            raise
        ipc_bound = False
        try:
            server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server_sock.bind(("0.0.0.0", BRIDGE_PORT))
            server_sock.listen(1)
            server_sock.settimeout(0.5)
            os.makedirs(
                os.path.dirname(_IPC_SOCKET_PATH) or ".",
                mode=0o700,
                exist_ok=True,
            )
            if os.path.lexists(_IPC_SOCKET_PATH):
                if not stat.S_ISSOCK(os.lstat(_IPC_SOCKET_PATH).st_mode):
                    raise OSError(f"Audio bridge IPC path is not a socket: {_IPC_SOCKET_PATH}")
                probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                try:
                    probe.connect(_IPC_SOCKET_PATH)
                except (ConnectionRefusedError, FileNotFoundError):
                    os.unlink(_IPC_SOCKET_PATH)
                else:
                    raise OSError(f"Audio bridge IPC socket is already active: {_IPC_SOCKET_PATH}")
                finally:
                    probe.close()
            ipc_sock.bind(_IPC_SOCKET_PATH)
            ipc_bound = True
            os.chmod(_IPC_SOCKET_PATH, 0o600)
            ipc_sock.listen(8)
            ipc_sock.settimeout(0.5)
        except OSError:
            server_sock.close()
            ipc_sock.close()
            if ipc_bound:
                try:
                    os.unlink(_IPC_SOCKET_PATH)
                except FileNotFoundError:
                    pass
            raise
        _server_sock = server_sock
        _ipc_server_sock = ipc_sock
        _server_thread = threading.Thread(
            target=_accept_loop, args=(server_sock,), daemon=True,
            name="AudioBridge",
        )
        _ipc_server_thread = threading.Thread(
            target=_ipc_accept_loop, args=(ipc_sock,), daemon=True,
            name="AudioBridgeIPC",
        )
        try:
            _server_thread.start()
            _ipc_server_thread.start()
        except RuntimeError:
            _stop_event.set()
            server_sock.close()
            ipc_sock.close()
            try:
                os.unlink(_IPC_SOCKET_PATH)
            except FileNotFoundError:
                pass
            _server_sock = None
            _ipc_server_sock = None
            _server_thread = None
            _ipc_server_thread = None
            raise


def stop():
    """Stop the audio bridge and release its listening and client sockets."""
    global _server_sock, _server_thread, _ipc_server_sock
    global _ipc_server_thread, _conn, _connected, _voice_result
    with _server_lock:
        _stop_event.set()
        with _conn_lock:
            conn = _conn
            _conn = None
            _connected = False
        server_sock = _server_sock
        ipc_server_sock = _ipc_server_sock
        thread = _server_thread
        ipc_thread = _ipc_server_thread
        for sock in (conn, server_sock, ipc_server_sock):
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    sock.close()
                except OSError:
                    pass
        if thread and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        if ipc_thread and ipc_thread is not threading.current_thread():
            ipc_thread.join(timeout=2.0)
        if ipc_server_sock is not None:
            try:
                os.unlink(_IPC_SOCKET_PATH)
            except FileNotFoundError:
                pass
        _server_sock = None
        _server_thread = None
        _ipc_server_sock = None
        _ipc_server_thread = None

        with _voice_lock:
            _voice_result = None
        _voice_event.set()


def _is_connected_local() -> bool:
    with _conn_lock:
        return _connected


def _ipc_request(command: dict) -> Optional[dict]:
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    timeout = LISTEN_TIMEOUT + 5 if command.get("cmd") == "LISTEN" else 3
    client.settimeout(timeout)
    try:
        client.connect(_IPC_SOCKET_PATH)
        client.sendall((json.dumps(command) + "\n").encode())
        response_line = b""
        while not response_line.endswith(b"\n"):
            chunk = client.recv(4096)
            if not chunk:
                return None
            response_line += chunk
        return json.loads(response_line.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    finally:
        client.close()


def is_connected() -> bool:
    if _server_sock is not None:
        return _is_connected_local()
    response = _ipc_request({"cmd": "CONNECTED"})
    return bool(response and response.get("connected"))


def is_running() -> bool:
    if _server_sock is not None:
        return bool(_server_thread and _server_thread.is_alive())
    response = _ipc_request({"cmd": "STATUS"})
    return bool(response and response.get("running"))


def start_if_needed() -> bool:
    """Start the bridge only when no local or cooperating process owns it."""
    if is_running():
        return False
    try:
        start()
    except OSError:
        if is_running():
            return False
        raise
    return True


def _send_local(obj: dict) -> bool:
    with _conn_lock:
        conn = _conn
    if conn is None:
        return False
    try:
        conn.sendall((json.dumps(obj) + "\n").encode())
        return True
    except OSError:
        return False


def _send(obj: dict) -> bool:
    if _server_sock is not None:
        return _send_local(obj)
    response = _ipc_request({"cmd": "SEND", "message": obj})
    return bool(response and response.get("sent"))


def speak(text: str):
    """Send TTS request to laptop earbuds. Non-blocking."""
    if not _send({"cmd": "SPEAK", "text": text}):
        print(f"[TTS] (laptop offline) {text}")


def _listen_local(prompt: str = "") -> str:
    """
    Ask laptop to listen via microphone.
    Blocks until voice input received or timeout.
    Returns recognised text, or '' on failure.
    """
    global _voice_result
    _voice_event.clear()
    with _voice_lock:
        _voice_result = None

    cmd = "SPEAK_AND_LISTEN" if prompt else "LISTEN"
    if not _send({"cmd": cmd, "prompt": prompt}):
        print("[VOICE] Laptop microphone client is not connected.")
        return ""

    got = _voice_event.wait(timeout=LISTEN_TIMEOUT)
    if not got:
        print("[BRIDGE] Voice input timeout.")
        return ""

    with _voice_lock:
        result = _voice_result or ""
    return result


def listen(prompt: str = "") -> str:
    if _server_sock is not None:
        return _listen_local(prompt)
    response = _ipc_request({"cmd": "LISTEN", "prompt": prompt})
    if response is None:
        print("[BRIDGE] Audio bridge is not running — cannot listen.")
        return ""
    return response.get("text", "")


def ping():
    _send({"cmd": "PING"})


if __name__ == "__main__":
    try:
        start()
        print(f"[INFO] Audio bridge owns port {BRIDGE_PORT}; press Ctrl+C to stop.")
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n[INFO] Stopping audio bridge.")
    finally:
        stop()
