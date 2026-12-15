"""A fake paho 2.x client: the subset of its API Mesh Bridge's MQTT bridge uses. Each
instance records what it was asked to do; ``FakeBroker`` holds every client made, the
retained messages they published, and knobs for connect failures and CONNACK codes."""

from __future__ import annotations

import threading
import types


class FakeBroker:
    def __init__(self):
        self.clients: list[FakeClient] = []
        self.retained: dict[str, str] = {}
        self.connect_error: BaseException | None = None
        self.connack = 0               # reason code the CONNACK carries
        self.connect_hang = threading.Event()  # set = connect() returns at once
        self.connect_hang.set()
        self.lock = threading.Lock()

    def factory(self, client_id: str) -> "FakeClient":
        client = FakeClient(self, client_id)
        with self.lock:
            self.clients.append(client)
        return client

    def published(self) -> list[tuple[str, str, bool]]:
        with self.lock:
            return [p for c in self.clients for p in c.published]

    def birth(self, payload: bytes = b"online") -> None:
        """Home Assistant restarted: deliver its status message to every live client."""
        for client in list(self.clients):
            if client.connected:
                client.inbox.append(("homeassistant/status", payload))


class FakeClient:
    def __init__(self, broker: FakeBroker, client_id: str):
        self.broker, self.client_id = broker, client_id
        self.on_connect = self.on_message = None
        self.published: list[tuple[str, str, bool]] = []
        self.subscribed: list[str] = []
        self.username = self.password = None
        self.will = None
        self.tls_context = None
        self.connect_args = None
        self.connected = False
        self._connack_due = False
        self.inbox: list[tuple[str, bytes]] = []
        self.connect_timeout = None

    def username_pw_set(self, username, password=None):
        self.username, self.password = username, password

    def will_set(self, topic, payload, qos=0, retain=False):
        self.will = (topic, payload, retain)

    def tls_set_context(self, context):
        self.tls_context = context

    def connect(self, host, port, keepalive=60):
        self.broker.connect_hang.wait()
        if self.broker.connect_error is not None:
            raise self.broker.connect_error
        self.connect_args = (host, port, keepalive)
        self._connack_due = True
        return 0

    def loop(self, timeout=1.0):
        if self._connack_due:
            self._connack_due = False
            code = self.broker.connack
            self.connected = code == 0
            self.on_connect(self, None, {}, code, None)
            if not self.connected:
                return 7  # paho: MQTT_ERR_CONN_LOST after a refusal
        while self.inbox:
            topic, payload = self.inbox.pop(0)
            if self.on_message and topic in self.subscribed:
                self.on_message(self, None, types.SimpleNamespace(topic=topic,
                                                                  payload=payload))
        threading.Event().wait(min(timeout, 0.01))
        return 0

    def subscribe(self, topic, qos=0):
        self.subscribed.append(topic)
        return (0, 1)

    def publish(self, topic, payload, qos=0, retain=False):
        payload = payload if isinstance(payload, str) else payload.decode()
        with self.broker.lock:
            self.published.append((topic, payload, retain))
            if retain:
                if payload:
                    self.broker.retained[topic] = payload
                else:
                    self.broker.retained.pop(topic, None)

    def disconnect(self):
        self.connected = False
