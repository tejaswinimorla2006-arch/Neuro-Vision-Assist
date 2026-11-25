import json
import socket
import sys
import threading
import types
import unittest
from unittest.mock import patch


def _stub_module(name, functions):
    module = types.ModuleType(name)
    for function_name in functions:
        setattr(module, function_name, lambda *args, **kwargs: None)
    return module


_hardware_stubs = {
    "object_detector": _stub_module(
        "object_detector",
        ("submit_frame", "get_latest_result", "start_inference_thread", "stop_inference_thread"),
    ),
    "camera": _stub_module("camera", ("open_camera", "read_frame", "close_camera")),
}
with patch.dict(sys.modules, _hardware_stubs):
    import run_indoor_nav as nav


class IndoorNavigationCommandFlowTests(unittest.TestCase):
    def test_voice_resolver_rejects_unmatched_phrases(self):
        self.assertEqual(nav._extract_location_from_speech("LH 206"), "lh206")
        self.assertEqual(nav._extract_location_from_speech("student lounge"), "lounge")
        self.assertIsNone(nav._extract_location_from_speech("North-East Junction"))
        self.assertIsNone(
            nav._extract_location_from_speech(
                "to get connected on the same code to transfer messages",
            ),
        )

    def test_combined_voice_utterance_extracts_both_valid_locations(self):
        self.assertEqual(
            nav._extract_location_pair(
                "I am currently at Student Lounge and I want to go to LH 206.",
            ),
            ("lounge", "lh206"),
        )
        self.assertEqual(
            nav._extract_location_pair("from lab 208 to the library"),
            ("l208", "library"),
        )
        self.assertEqual(
            nav._extract_location_pair("L-208 and L-209"),
            ("l208", "l209"),
        )
        self.assertEqual(
            nav._extract_location_pair("l209 to l 208"),
            ("l209", "l208"),
        )
        self.assertEqual(
            nav._extract_location_pair("door L two oh eight to door L two oh nine"),
            ("l208", "l209"),
        )
        self.assertEqual(
            nav._extract_location_pair("Current spot: door L-208. Goal: door L-209."),
            ("l208", "l209"),
        )
        self.assertEqual(
            nav._extract_location_pair(
                "My current location is room 204 and my destination is the library.",
            ),
            ("lh204", "library"),
        )

    def test_combined_voice_utterance_rejects_unknown_locations(self):
        self.assertIsNone(
            nav._extract_location_pair("I am at Entrance A and want to go to Room 999."),
        )

    def test_http_server_shutdown_finishes_serve_loop(self):
        server = nav.ReadyThreadedWSGIServer(
            "127.0.0.1",
            0,
            nav._flask_app,
            handler=nav.QuietRequestHandler,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        try:
            thread.start()
            self.assertTrue(server.serve_loop_ready.wait(timeout=2))
            server.shutdown()
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())
            self.assertFalse(server.serve_loop_ready.is_set())
            server.shutdown()
        finally:
            server.server_close()

    def test_android_response_reader_keeps_body_beyond_short_content_length(self):
        body = b'{"status":"success","navigation_started":true}'
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        response = (
            b"HTTP/1.1 200 OK\r\n"
            + f"Content-Length: {len(body) - 3}\r\n".encode("ascii")
            + b"Content-Type: application/json\r\n"
            + b"Connection: close\r\n\r\n"
            + body
        )

        def respond():
            connection, _ = listener.accept()
            with connection:
                connection.recv(4096)
                connection.sendall(response)
            listener.close()

        thread = threading.Thread(target=respond, daemon=True)
        thread.start()
        try:
            status, reason, headers, received_body = nav._post_android_json(
                f"http://127.0.0.1:{port}/navigate",
                {"source": "L-209", "destination": "L-208"},
                timeout=2,
            )
        finally:
            thread.join(timeout=2)

        self.assertEqual(status, 200)
        self.assertEqual(reason, "OK")
        self.assertEqual(headers["content-length"], str(len(body) - 3))
        self.assertEqual(received_body, body)

    def test_android_navigation_parser_accepts_route_with_optional_fields_missing(self):
        payload = {
            "status": "success",
            "navigation_started": True,
            "total_distance": 11.84,
            "steps": [
                {"step_number": 1, "instruction": "Walk to the junction."},
            ],
        }

        route = nav._parse_android_navigation_response(
            200,
            "OK",
            json.dumps(payload).encode("utf-8"),
        )

        self.assertEqual(route["route_id"], "")
        self.assertEqual(route["start"], "")
        self.assertEqual(route["destination"], "")
        self.assertEqual(route["total_distance_meters"], 11.84)
        self.assertEqual(route["steps"], payload["steps"])

    def test_android_navigation_parser_reports_http_error_message(self):
        body = json.dumps(
            {"status": "error", "message": "Could not calculate route."},
        ).encode("utf-8")

        with self.assertRaisesRegex(
            nav.AndroidNavigationResponseError,
            "HTTP 409: Could not calculate route.",
        ):
            nav._parse_android_navigation_response(409, "Conflict", body)

    def test_android_navigation_parser_rejects_invalid_json_and_response_shapes(self):
        with self.assertRaisesRegex(
            nav.AndroidNavigationResponseError,
            "HTTP 502 Bad Gateway: Android returned invalid JSON",
        ):
            nav._parse_android_navigation_response(502, "Bad Gateway", b"<html>")

        with self.assertRaisesRegex(
            nav.AndroidNavigationResponseError,
            "JSON object",
        ):
            nav._parse_android_navigation_response(200, "OK", b"[]")

        with self.assertRaisesRegex(
            nav.AndroidNavigationResponseError,
            "missing or malformed steps",
        ):
            nav._parse_android_navigation_response(
                200,
                "OK",
                b'{"status":"success","navigation_started":true,"total_distance_meters":1}',
            )


if __name__ == "__main__":
    unittest.main()
