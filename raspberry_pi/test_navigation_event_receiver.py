import io
import sys
import threading
import time
import types
import unittest
import uuid
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import requests


def _stub_module(name, functions):
    module = types.ModuleType(name)
    for function_name in functions:
        setattr(module, function_name, lambda *args, **kwargs: None)
    return module


sys.path.insert(0, str(Path(__file__).parent))
with patch.dict(
    sys.modules,
    {
        "object_detector": _stub_module(
            "object_detector",
            ("submit_frame", "get_latest_result", "start_inference_thread", "stop_inference_thread"),
        ),
        "camera": _stub_module("camera", ("open_camera", "read_frame", "close_camera")),
    },
):
    import run_indoor_nav as nav


class NavigationEventReceiverTests(unittest.TestCase):
    def setUp(self):
        nav._shutdown_requested.clear()
        self.server = nav.ReadyThreadedWSGIServer(
            "127.0.0.1",
            0,
            nav._flask_app,
            handler=nav.QuietRequestHandler,
        )
        self.port = self.server.server_address[1]
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()
        self.assertTrue(self.server.serve_loop_ready.wait(timeout=2))
        self.port_patch = patch.object(nav, "PI_HTTP_PORT", self.port)
        self.port_patch.start()
        nav._nav_state["completed"].clear()
        nav._nav_state["nav_started"].clear()
        nav._nav_state["expected_route_id"] = f"receiver-test-{uuid.uuid4()}"
        nav._nav_state["start"] = "L-209"
        nav._nav_state["destination"] = "L-208"
        nav._nav_state["total_steps"] = 3
        nav._nav_state["step_index"] = 0
        self.original_tts_queue = nav._instruction_tts_queue
        nav._instruction_tts_queue = nav.Queue()

    def tearDown(self):
        nav._shutdown_requested.set()
        nav._nav_state["completed"].set()
        nav._instruction_tts_queue = self.original_tts_queue
        self.port_patch.stop()
        if self.server.serve_loop_ready.is_set() and self.server_thread.is_alive():
            self.server.shutdown()
        self.server_thread.join(timeout=2)
        self.server.server_close()
        nav._shutdown_requested.clear()

    def test_receives_running_android_route_start_event_shape(self):
        nav._nav_state["steps"] = [
            {"instruction": "Exit L-209.", "distance_meters": 1.5},
            {"instruction": "Turn left at the junction.", "distance_meters": 8.84},
            {"instruction": "Continue to L-208.", "distance_meters": 1.5},
            {"instruction": "Arrived at L-208.", "distance_meters": 0.0},
        ]
        nav._nav_state["total_steps"] = 4
        route_ready = {
            "type": "ROUTE_READY",
            "instruction": "Exit L-209.",
            "distance_remaining": 11.84,
            "distance_walked_step": 0,
            "current_step": 1,
            "total_steps": 4,
            "current_node": "L-209",
            "next_node": "Junction at L-209/L-212",
            "heading": 0,
            "expected_heading": 0,
        }
        started = {
            **route_ready,
            "type": "NAVIGATION_STARTED",
            "instruction": "Navigation started: L-209 to L-208",
        }

        nav._on_android_event(route_ready)
        nav._on_android_event(started)

        self.assertFalse(nav._nav_state["route_error_event"].is_set())
        self.assertTrue(nav._nav_state["nav_started"].is_set())
        self.assertEqual(nav._nav_state["step_index"], 0)
        self.assertEqual(nav._nav_state["remaining_m"], 11.84)
        self.assertEqual(nav._nav_state["current_location"], "L-209")
        self.assertEqual(nav._nav_state["next_location"], "Junction at L-209/L-212")
        self.assertEqual(nav._nav_state["heading_degrees"], 0.0)
        self.assertEqual(
            nav._nav_state["next_instruction"],
            "Turn left at the junction.",
        )

    def test_sse_stream_closes_on_shutdown_request(self):
        output = io.StringIO()
        result = {}

        with redirect_stdout(output):
            listener = threading.Thread(
                target=lambda: result.setdefault(
                    "completed",
                    nav._follow_pi_sse(nav._current_sse_cursor(), start_timeout=4),
                ),
                daemon=True,
            )
            listener.start()
            time.sleep(0.1)
            nav._shutdown_requested.set()
            listener.join(timeout=4)

        self.assertFalse(listener.is_alive())
        self.assertFalse(result["completed"])
        self.assertIn("Shutdown requested", output.getvalue())

    def test_receives_ordered_live_events_and_deduplicates_step_sequence(self):
        route_id = nav._nav_state["expected_route_id"]
        cursor = nav._current_sse_cursor()
        output = io.StringIO()
        result = {}

        with redirect_stdout(output):
            listener = threading.Thread(
                target=lambda: result.setdefault(
                    "completed",
                    nav._follow_pi_sse(cursor, start_timeout=4),
                ),
                daemon=True,
            )
            listener.start()
            time.sleep(0.05)

            events = (
                {
                    "type": "NAVIGATION_STARTED",
                    "route_id": route_id,
                    "current_step_index": 0,
                    "instruction": "Walk straight for 3 metres.",
                },
                {
                    "type": "WAYPOINT_REACHED",
                    "route_id": route_id,
                    "current_step_index": 1,
                    "instruction_sequence": 1,
                    "instruction": "Turn left.",
                },
                {
                    "type": "WAYPOINT_REACHED",
                    "route_id": route_id,
                    "current_step_index": 1,
                    "instruction_sequence": 1,
                    "instruction": "Turn left.",
                },
                {
                    "type": "NAVIGATION_INSTRUCTION",
                    "instruction": "Continue to L-208.",
                    "timestamp": 2,
                },
                {
                    "type": "NAVIGATION_COMPLETED",
                    "route_id": route_id,
                    "current_step_index": 2,
                    "instruction": "Destination reached.",
                },
            )
            for event in events:
                event["event_id"] = str(uuid.uuid4())
                response = requests.post(
                    f"http://127.0.0.1:{self.port}/nav",
                    json=event,
                    timeout=2,
                )
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.json()["accepted"])

            listener.join(timeout=4)

        self.assertFalse(listener.is_alive())
        self.assertTrue(result["completed"])
        rendered = output.getvalue()
        self.assertLess(rendered.index("Walk straight for 3 metres."), rendered.index("Turn left."))
        self.assertLess(rendered.index("Turn left."), rendered.index("Continue to L-208."))
        self.assertIn("[STEP 3] Destination reached.", rendered)
        self.assertEqual(
            list(nav._instruction_tts_queue.queue),
            [
                "Walk straight for 3 metres.",
                "Turn left.",
                "Continue to L-208.",
                "Destination reached.",
            ],
        )


if __name__ == "__main__":
    unittest.main()
