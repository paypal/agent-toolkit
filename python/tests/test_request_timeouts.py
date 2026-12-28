"""Offline regression tests for request timeouts, with no PayPal API calls."""
import json
import math
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import requests

from paypal_agent_toolkit.shared.configuration import Context
from paypal_agent_toolkit.shared.paypal_client import PayPalClient


class Handler(BaseHTTPRequestHandler):
    def respond(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.calls.append((self.command, self.path))
        data = json.dumps(
            {"access_token": "fake-token"} if self.path == "/v1/oauth2/token"
            else {"status": "OK"}
        ).encode()
        stall = self.path == self.server.stall_path
        if stall and not self.server.stall_body:
            self.server.release.wait(0.5)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if stall and self.server.stall_body:
                self.wfile.write(data[:1])
                self.wfile.flush()
                self.server.release.wait(0.5)
                self.wfile.write(data[1:])
            else:
                self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    do_GET = do_POST = do_PUT = do_DELETE = respond

    def log_message(self, *_):
        pass


class TimeoutTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.calls = []
        self.server.stall_path = None
        self.server.stall_body = False
        self.server.release = threading.Event()
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        self.thread.start()

    def tearDown(self):
        self.server.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def client(self, **kwargs):
        client = PayPalClient("fake-id", "fake-secret", Context(sandbox=True, **kwargs))
        client.base_url = f"http://127.0.0.1:{self.server.server_port}"
        return client

    def test_default_and_custom_timeout(self):
        self.assertEqual(Context().request_timeout, 30.0)
        self.assertEqual(Context(request_timeout=0.125).request_timeout, 0.125)

    def test_invalid_timeout_rejected(self):
        for value in (0, -1, True, False, None, "3", math.nan, math.inf, -math.inf):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    Context(request_timeout=value)

    def test_token_timeout_wraps_original_exception(self):
        self.server.stall_path = "/v1/oauth2/token"
        try:
            with self.assertRaises(RuntimeError) as caught:
                self.client(request_timeout=0.10).get_access_token()
            self.assertIsInstance(caught.exception.__cause__, requests.exceptions.Timeout)
            self.assertEqual(self.server.calls, [("POST", "/v1/oauth2/token")])
        finally:
            self.server.release.set()

    def test_stalled_api_verbs_do_not_replay(self):
        self.server.stall_path = "/resource"
        for method, args in (("get", ()), ("post", ({},)), ("put", ({},)), ("delete", ())):
            with self.subTest(method=method):
                self.server.release.clear()
                self.server.calls.clear()
                try:
                    with self.assertRaises(requests.exceptions.Timeout):
                        getattr(self.client(request_timeout=0.10), method)("/resource", *args)
                    self.assertEqual(self.server.calls, [
                        ("POST", "/v1/oauth2/token"), (method.upper(), "/resource")
                    ])
                finally:
                    self.server.release.set()

    def test_stalled_body_is_not_success(self):
        self.server.stall_path = "/resource"
        self.server.stall_body = True
        try:
            # requests can wrap a read timeout during body consumption as a
            # ConnectionError rather than a ReadTimeout.
            with self.assertRaises(requests.exceptions.RequestException):
                self.client(request_timeout=0.10).post("/resource", {})
            self.assertEqual(self.server.calls, [
                ("POST", "/v1/oauth2/token"), ("POST", "/resource")
            ])
        finally:
            self.server.release.set()

    def test_fast_responses_unchanged(self):
        client = self.client(request_timeout=1)
        self.assertEqual(client.get("/resource"), {"status": "OK"})
        self.assertEqual(client.post("/resource", {}), {"status": "OK"})
        self.assertEqual(client.put("/resource", {}), {"status": "OK"})
        self.assertEqual(client.delete("/resource"), {"status": "OK"})

    def test_default_timeout_forwarded(self):
        # Observe actual requests calls without a real 30-second stall.
        client = self.client()
        with patch("requests.sessions.Session.request") as request:
            request.side_effect = requests.exceptions.ReadTimeout("test timeout")
            with self.assertRaises(RuntimeError):
                client.get_access_token()
            self.assertEqual(request.call_args.kwargs["timeout"], 30.0)
        for method, args in (("get", ()), ("post", ({},)), ("put", ({},)), ("delete", ())):
            with self.subTest(method=method), patch.object(client, "get_access_token", return_value="fake-token"):
                with patch("requests.sessions.Session.request") as request:
                    request.side_effect = requests.exceptions.ReadTimeout("test timeout")
                    with self.assertRaises(requests.exceptions.Timeout):
                        getattr(client, method)("/resource", *args)
                    self.assertEqual(request.call_args.kwargs["timeout"], 30.0)


if __name__ == "__main__":
    unittest.main()
