import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from meshbridge.constants import PLUGIN_ID

from openhop_fake import FakeOpenHop


@pytest.fixture
def openhop(tmp_path):
    """A fake plugin manager with this plugin registered; ``openhop.data`` is its data dir."""
    with FakeOpenHop(tmp_path / "state") as fake:
        fake.data = fake.add_plugin(PLUGIN_ID)
        yield fake


# ---------------------------------------------------------------------- openHop's HTTP API


class _OpenHopHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        server = self.server
        parts = urlsplit(self.path)
        query = parse_qs(parts.query)
        server.requests.append({"path": parts.path, "query": query,
                                "headers": {k.lower(): v for k, v in self.headers.items()}})
        hang = server.hang.get(parts.path)
        if hang:
            server.release.wait(hang)
        if server.status != 200:
            return self._send(server.status, {"error": "Unauthorized"})
        if parts.path == "/api/stats":  # openHop 1.1.5: no envelope
            return self._send(200, server.stats)
        if parts.path == "/api/adverts_by_contact_type":
            ctype = query.get("contact_type", [""])[0]
            rows = server.adverts.get(ctype, [])
            return self._send(200, {"success": True, "data": rows, "count": len(rows)})
        if parts.path == "/api/filtered_packets":
            return self._packets(query)
        self._send(404, {"success": False, "error": "not found"})

    def _packets(self, query):
        """As openHop's sqlite_handler.get_filtered_packets: type, start/end inclusive,
        ORDER BY timestamp DESC LIMIT n."""
        rows = list(self.server.packets)
        if "type" in query:
            rows = [r for r in rows if r.get("type", 5) == int(query["type"][0])]
        if "start_timestamp" in query:
            start = float(query["start_timestamp"][0])
            rows = [r for r in rows if r["timestamp"] >= start]
        if "end_timestamp" in query:
            end = float(query["end_timestamp"][0])
            rows = [r for r in rows if r["timestamp"] <= end]
        rows.sort(key=lambda r: r["timestamp"], reverse=True)
        rows = rows[:int(query.get("limit", ["1000"])[0])]
        self._send(200, {"success": True, "data": rows, "count": len(rows)})

    def _send(self, status, obj):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class FakeOpenHopHTTP(ThreadingHTTPServer):
    """openHop's HTTP API on 127.0.0.1, as far as Mesh Bridge uses it. Test hooks:
    ``adverts`` (contact type -> rows), ``packets`` (packets rows, full openHop shape),
    ``stats``, ``status`` (answer everything with it), ``hang`` (path -> seconds, until
    ``release``), ``requests``."""

    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _OpenHopHandler)
        self.requests: list[dict] = []
        self.adverts: dict[str, list[dict]] = {}
        self.packets: list[dict] = []
        self.stats = {"version": "1.1.5", "uptime_seconds": 42, "rx_count": 10,
                      "forwarded_count": 4, "noise_floor_dbm": -112.5,
                      "neighbors": {"a": {}, "b": {}}}
        self.status = 200
        self.hang: dict[str, float] = {}
        self.release = threading.Event()
        self.thread = threading.Thread(target=self.serve_forever,
                                       kwargs={"poll_interval": 0.05}, daemon=True)

    def handle_error(self, request, client_address):
        pass

    @property
    def url(self) -> str:
        return "http://127.0.0.1:%d" % self.server_address[1]

    def paths(self) -> list[str]:
        return [r["path"] for r in self.requests]


@pytest.fixture
def openhop_http():
    server = FakeOpenHopHTTP()
    server.thread.start()
    try:
        yield server
    finally:
        server.release.set()
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------- a webhook receiver


class _HookHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_POST(self):
        server = self.server
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        with server.lock:
            status, headers = (server.responses.pop(0) if server.responses else (204, {}))
            server.posts.append({"path": self.path, "json": json.loads(body),
                                 "status": status})
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", "0")
        self.end_headers()


class WebhookReceiver(ThreadingHTTPServer):
    """Records every POST (``posts``: path, json, status). ``responses`` is a queue of
    (status, headers) to answer with; 204 when empty."""

    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _HookHandler)
        self.posts: list[dict] = []
        self.responses: list[tuple[int, dict]] = []
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self.serve_forever,
                                       kwargs={"poll_interval": 0.05}, daemon=True)

    def handle_error(self, request, client_address):
        pass

    def url(self, path: str = "/hook/secret-token-abcd") -> str:
        return "http://127.0.0.1:%d%s" % (self.server_address[1], path)


@pytest.fixture
def receiver():
    server = WebhookReceiver()
    server.thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
