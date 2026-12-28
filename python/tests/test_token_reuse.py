"""Exercise token reuse with the real Requests client and a loopback endpoint."""
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import requests

from paypal_agent_toolkit.shared.configuration import Context
from paypal_agent_toolkit.shared.paypal_client import PayPalClient


class Handler(BaseHTTPRequestHandler):
    def respond(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        with self.server.lock:
            if self.path == "/v1/oauth2/token":
                self.server.token_calls += 1
                payload = {"access_token": f"token-{self.server.token_calls}"}
                if self.server.expiry is not None:
                    payload["expires_in"] = self.server.expiry
                status = self.server.token_status
            else:
                self.server.api_calls.append((self.command, self.headers["Authorization"]))
                status = self.server.api_status
                payload = {"status": "OK" if status == 200 else "UNAUTHORIZED"}
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_DELETE = respond

    def log_message(self, *_):
        pass


class TokenReuseTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.lock = threading.Lock()
        self.server.token_calls = 0
        self.server.api_calls = []
        self.server.api_status = 200
        self.server.expiry = 3600
        self.server.token_status = 200
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.client = self.new_client()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def new_client(self):
        client = PayPalClient("test-client", "test-secret", Context(sandbox=True))
        client.base_url = f"http://127.0.0.1:{self.server.server_port}"
        return client

    def test_all_verbs_reuse_token(self):
        for _ in range(25):
            self.client.get("/resource")
            self.client.post("/resource", {})
            self.client.put("/resource", {})
            self.client.delete("/resource")
        self.assertEqual(len(self.server.api_calls), 100)
        self.assertEqual(self.server.token_calls, 1)
        self.assertEqual({token for _, token in self.server.api_calls}, {"Bearer token-1"})

    def test_concurrent_calls_share_token(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: self.client.get("/resource"), range(32)))
        self.assertEqual(results, [{"status": "OK"}] * 32)
        self.assertEqual(self.server.token_calls, 1)

    def test_expiry_and_missing_lifetime(self):
        with patch("paypal_agent_toolkit.shared.paypal_client._monotonic", return_value=100, create=True) as clock:
            self.assertEqual(self.client.get_access_token(), "token-1")
            clock.return_value = 200
            self.assertEqual(self.client.get_access_token(), "token-1")
            clock.return_value = 3670
            self.assertEqual(self.client.get_access_token(), "token-2")

        for expiry in (None, 0, -1, "invalid", True, 15):
            with self.subTest(expiry=expiry):
                self.server.expiry = expiry
                client = self.new_client()
                self.assertNotEqual(client.get_access_token(), client.get_access_token())

    def test_unauthorized_invalidates_without_replaying_post(self):
        self.client.get("/resource")
        self.server.api_status = 401
        with self.assertRaises(requests.HTTPError):
            self.client.post("/resource", {})
        self.assertEqual(self.server.api_calls, [("GET", "Bearer token-1"), ("POST", "Bearer token-1")])
        self.server.api_status = 200
        self.client.get("/resource")
        self.assertEqual(self.server.api_calls[-1], ("GET", "Bearer token-2"))
        self.assertEqual(self.server.token_calls, 2)

    def test_failed_oauth_request_not_cached(self):
        self.server.token_status = 503
        with self.assertRaises(RuntimeError):
            self.client.get("/resource")
        self.assertEqual(self.server.api_calls, [])
        self.server.token_status = 200
        self.client.get("/resource")
        self.client.get("/resource")
        self.assertEqual(self.server.token_calls, 2)

    def test_non_401_failure_does_not_invalidate(self):
        self.client.get("/resource")
        self.server.api_status = 503
        with self.assertRaises(requests.HTTPError):
            self.client.get("/resource")
        self.server.api_status = 200
        self.client.get("/resource")
        self.assertEqual(self.server.token_calls, 1)

    def test_late_unauthorized_does_not_invalidate_new_token(self):
        self.client.get("/resource")
        self.server.api_status = 401
        with self.assertRaises(requests.HTTPError) as denied:
            self.client.get("/resource")
        self.server.api_status = 200
        self.client.get("/resource")
        self.client.log_request_exception(denied.exception)
        self.client.get("/resource")
        self.assertEqual(self.server.token_calls, 2)

    def test_credentials_and_instances_isolated(self):
        self.client.get("/resource")
        other = self.new_client()
        other.get("/resource")
        self.client.secret = "changed-secret"
        self.client.get("/resource")
        self.assertEqual(self.server.token_calls, 3)
        self.assertEqual([token for _, token in self.server.api_calls],
                         ["Bearer token-1", "Bearer token-2", "Bearer token-3"])


if __name__ == "__main__":
    unittest.main()
