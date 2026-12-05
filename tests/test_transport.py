"""HTTP transport (1.0.27): finite timeouts and connection reuse.

Pure unit tests against a local keep-alive HTTP server on 127.0.0.1: no network,
no credentials (the client is built with an API key, so it never signs in).
"""

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests

from magicfeedback_sdk import Deepdots
from magicfeedback_sdk.utils import request as request_module
from magicfeedback_sdk.utils.request import DEFAULT_TIMEOUT, HttpTransport, make_request


class _Server:
    """Counts TCP connections; answers JSON echoing the path and auth header."""

    def __init__(self):
        server = self
        self.connections = 0
        self.lock = threading.Lock()

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"  # keep-alive

            def setup(self):
                super().setup()
                with server.lock:
                    server.connections += 1

            def _answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                payload = json.dumps({
                    "path": self.path,
                    "auth": self.headers.get("Authorization"),
                    "content_type": self.headers.get("Content-Type"),
                    "body_length": len(body),
                }).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = do_PATCH = _answer

            def log_message(self, *args):
                pass

        class Server(ThreadingHTTPServer):
            request_queue_size = 64  # socketserver's default backlog (5) resets parallel connects

        self.httpd = Server(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server():
    s = _Server()
    yield s
    s.stop()


def _client(server, **kwargs):
    return Deepdots(base_url=server.url, api_key="dd_live_test", **kwargs)


def test_make_request_has_a_finite_default_timeout(monkeypatch):
    # The audit's probe: up to 1.0.26 this sent timeout=None (wait forever).
    seen = []

    class _Response:
        text = "{}"

        def raise_for_status(self):
            pass

        def json(self):
            return {}

    monkeypatch.setattr(request_module.requests, "request", lambda *a, **kw: seen.append(kw["timeout"]) or _Response())
    make_request("GET", "https://api.test/x", {})
    make_request("GET", "https://api.test/x", {}, timeout=None)  # explicit opt-out
    make_request("GET", "https://api.test/x", {}, timeout=(1, 2))
    assert seen == [DEFAULT_TIMEOUT, None, (1, 2)] and DEFAULT_TIMEOUT == (10, 600)


def test_a_client_reuses_one_connection_where_the_old_helper_opened_one_per_call(server):
    for _ in range(50):
        make_request("GET", f"{server.url}/companies", {"Authorization": "Bearer x"})
    assert server.connections == 50  # no transport: one connection per call, as before

    server.connections = 0
    with _client(server) as client:
        for _ in range(50):
            assert client.companies.get()["path"] == "/companies"
        client.metrics.get({"where": {"companyId": "ACME"}})
        client.feedbacks.update("f1", {"name": "x"})
    assert server.connections == 1


def test_concurrent_threads_each_reuse_their_own_connection(server):
    client = _client(server, pool_maxsize=2)
    errors = []

    def work():
        try:
            for _ in range(25):
                client.companies.get()
        except Exception as e:  # pragma: no cover - reported below
            errors.append(e)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    client.close()
    assert errors == [] and server.connections == 8  # one per thread, 200 calls


def test_close_ends_the_client_and_clients_do_not_share_connections(server):
    first, second = _client(server), _client(server)
    first.companies.get()
    second.companies.get()
    assert server.connections == 2 and first.transport is not second.transport
    first.close()
    with pytest.raises(RuntimeError, match="closed"):
        first.companies.get()
    assert second.companies.get()["path"] == "/companies"  # unaffected
    with _client(server) as third:
        third.companies.get()
    assert third.transport.closed


def test_auth_header_and_token_refresh_reach_the_shared_session(server):
    client = _client(server)
    assert client.companies.get()["auth"] == "Bearer dd_live_test"
    client.headers["Authorization"] = "Bearer refreshed"  # what refresh_token() does
    assert client.companies.get()["auth"] == "Bearer refreshed"
    client.close()


def test_uploads_go_through_the_transport(server):
    transport = HttpTransport()
    answer = make_request("POST", f"{server.url}/upload", {}, files={"file": ("a.txt", b"hello world")},
                          data={"kind": "doc"}, transport=transport)
    assert answer["content_type"].startswith("multipart/form-data") and answer["body_length"] > 11
    transport.close()


def test_timeouts_are_configurable_and_crm_keeps_its_own(monkeypatch):
    client = Deepdots(api_key="dd_live_test", timeout=(2, 30))
    assert client.transport.timeout == (2, 30)
    seen = []

    def fake_request(self, method, url, **kw):
        seen.append(kw["timeout"])
        response = requests.Response()
        response.status_code = 200
        response._content = b'{"count": 1, "created": 1, "updated": 0, "failed": []}'
        return response

    monkeypatch.setattr(requests.Session, "request", fake_request)
    client.companies.get()
    client.crm.sync_fck_users([{"roboticket_id": "1"}])
    assert seen == [(2, 30), (10, 300)]  # the client's, then CRM's explicit REQUEST_TIMEOUT
    assert Deepdots(api_key="dd_live_test", timeout=None).transport.timeout is None


def test_a_server_that_never_answers_fails_within_the_timeout():
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)  # accepts the connection, never replies
    url = f"http://127.0.0.1:{listener.getsockname()[1]}/companies"
    start = time.monotonic()
    with pytest.raises(requests.exceptions.ReadTimeout):
        make_request("GET", url, {}, transport=HttpTransport(timeout=(1, 0.5)))
    assert time.monotonic() - start < 3
    listener.close()


def test_the_deepdots_names_export_the_same_transport():
    from deepdots_sdk.utils import request as mirror

    assert mirror.HttpTransport is HttpTransport and mirror.DEFAULT_TIMEOUT is DEFAULT_TIMEOUT
