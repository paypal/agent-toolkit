"""Exercise the real requests transport and shared client against a local HTTP stub."""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests

from paypal_agent_toolkit.shared.api import PayPalAPI
from paypal_agent_toolkit.shared.configuration import Context
from paypal_agent_toolkit.shared.paypal_client import PayPalClient


class StubHandler(BaseHTTPRequestHandler):
    def respond(self):
        self.rfile.read(int(self.headers.get('Content-Length', 0)))
        if self.path == '/v1/oauth2/token':
            status, body = 200, b'{"access_token":"test-token"}'
        else:
            status, body = self.server.result
            self.server.calls.append(self.command)
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    do_GET = do_POST = do_PUT = do_DELETE = respond

    def log_message(self, *_):
        pass


class ResponseDecodingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), StubHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f'http://127.0.0.1:{cls.server.server_port}'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        self.client = PayPalClient('test-client', 'test-secret', Context(sandbox=True))
        self.client.base_url = self.base_url
        self.server.calls = []

    def methods(self):
        return {
            'GET': lambda: self.client.get('/resource'),
            'POST': lambda: self.client.post('/resource', {}),
            'PUT': lambda: self.client.put('/resource', {}),
            'DELETE': lambda: self.client.delete('/resource'),
        }

    def test_malformed_nonempty_success_is_not_empty_result(self):
        for method, call in self.methods().items():
            for status, body in [(200, b'{"status":'), (201, b'<html>proxy error</html>'), (202, b' ')]:
                with self.subTest(method=method, status=status):
                    self.server.result = (status, body)
                    with self.assertRaises(requests.exceptions.JSONDecodeError):
                        call()
        self.assertEqual(len(self.server.calls), 12)

    def test_empty_success_and_no_content_preserved(self):
        for method, call in self.methods().items():
            for status in (200, 201, 202, 204):
                with self.subTest(method=method, status=status):
                    self.server.result = (status, b'')
                    self.assertEqual(call(), {})

    def test_valid_json_preserved(self):
        for method, call in self.methods().items():
            for value in ({'status': 'COMPLETED'}, {}, [1, 2], None):
                with self.subTest(method=method, value=value):
                    self.server.result = (200, json.dumps(value).encode())
                    self.assertEqual(call(), value)

    def test_http_error_precedes_json_decoding(self):
        for method, call in self.methods().items():
            with self.subTest(method=method):
                self.server.result = (502, b'<html>bad gateway</html>')
                with self.assertRaises(requests.exceptions.HTTPError) as cm:
                    call()
                self.assertEqual(cm.exception.response.status_code, 502)

    def test_capture_surfaces_decode_failure_instead_of_success(self):
        api = PayPalAPI('test-client', 'test-secret', Context(sandbox=True))
        api._paypal_client.base_url = self.base_url
        self.server.result = (201, b'{"status":')
        with self.assertRaises(requests.exceptions.JSONDecodeError):
            api.run('pay_order', {'order_id': '12345678901234567'})
        self.assertEqual(self.server.calls, ['POST'])

    def test_valid_capture_response_preserved(self):
        api = PayPalAPI('test-client', 'test-secret', Context(sandbox=True))
        api._paypal_client.base_url = self.base_url
        payload = {'status': 'COMPLETED', 'purchase_units': [{'payments': {'captures': [{'amount': {'value': '12.34', 'currency_code': 'USD'}}]}}]}
        self.server.result = (201, json.dumps(payload).encode())
        result = json.loads(api.run('pay_order', {'order_id': '12345678901234567'}))
        self.assertEqual(result['status'], 'COMPLETED')
        self.assertEqual(result['amount'], 'USD 12.34')
        self.assertEqual(result['raw'], payload)


if __name__ == '__main__':
    unittest.main()
