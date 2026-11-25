import importlib.util
import json
import socket
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from raspberry_pi import audio_bridge


class AudioBridgeLifecycleTests(unittest.TestCase):
    @staticmethod
    def _load_client_module():
        module_path = Path(audio_bridge.__file__)
        spec = importlib.util.spec_from_file_location(
            "audio_bridge_client", module_path,
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    @staticmethod
    def _receive_json_line(sock):
        data = bytearray()
        while b"\n" not in data:
            data.extend(sock.recv(4096))
        return json.loads(bytes(data).split(b"\n", 1)[0].decode())

    def tearDown(self):
        audio_bridge.stop()

    def test_start_is_idempotent_and_stop_releases_listener(self):
        with patch.object(audio_bridge, "BRIDGE_PORT", 0):
            audio_bridge.start()
            listener = audio_bridge._server_sock
            self.assertIsNotNone(listener)
            port = listener.getsockname()[1]

            audio_bridge.start()
            self.assertIs(audio_bridge._server_sock, listener)

            audio_bridge.stop()
            self.assertIsNone(audio_bridge._server_sock)
            self.assertFalse(Path(audio_bridge._IPC_SOCKET_PATH).exists())

            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.bind(("0.0.0.0", port))

    def test_start_if_needed_reuses_the_existing_bridge(self):
        with patch.object(audio_bridge, "BRIDGE_PORT", 0):
            self.assertTrue(audio_bridge.start_if_needed())
            listener = audio_bridge._server_sock

            self.assertTrue(audio_bridge.is_running())
            self.assertFalse(audio_bridge.start_if_needed())
            self.assertIs(audio_bridge._server_sock, listener)

    def test_separate_client_process_reuses_bridge_for_voice_and_tts(self):
        with patch.object(audio_bridge, "BRIDGE_PORT", 0):
            audio_bridge.start()
            port = audio_bridge._server_sock.getsockname()[1]
            client = self._load_client_module()

            with socket.create_connection(("127.0.0.1", port)) as laptop:
                deadline = time.monotonic() + 2
                while not audio_bridge.is_connected() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(client.is_connected())

                result = {}
                listen_thread = threading.Thread(
                    target=lambda: result.setdefault(
                        "text", client.listen("Where to?"),
                    ),
                )
                listen_thread.start()
                request = self._receive_json_line(laptop)
                self.assertEqual(request["cmd"], "SPEAK_AND_LISTEN")
                self.assertEqual(request["prompt"], "Where to?")
                laptop.sendall(b'{"cmd":"VOICE","text":"LH 206"}\n')
                listen_thread.join(timeout=3)
                self.assertFalse(listen_thread.is_alive())
                self.assertEqual(result["text"], "LH 206")

                client.speak("Turn left")
                self.assertEqual(
                    self._receive_json_line(laptop),
                    {"cmd": "SPEAK", "text": "Turn left"},
                )


if __name__ == "__main__":
    unittest.main()
