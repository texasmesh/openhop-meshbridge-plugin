"""A minimal MQTT 3.1.1 broker for the tests, so the real paho client is exercised end to
end: CONNECT/CONNACK (optionally refusing), SUBSCRIBE/SUBACK, PUBLISH at QoS 0 and 1
(PUBACK), PINGREQ, DISCONNECT. It records CONNECTs and PUBLISHes, keeps retained messages,
and can send a message to subscribers (Home Assistant's birth). Plain TCP on 127.0.0.1."""

from __future__ import annotations

import socket
import struct
import threading


def _read_exact(sock: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("closed")
        buf += chunk
    return buf


def _remaining_length(sock: socket.socket) -> int:
    value, shift = 0, 0
    while True:
        byte = _read_exact(sock, 1)[0]
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value
        shift += 7


def _encode_length(n: int) -> bytes:
    out = bytearray()
    while True:
        byte, n = n % 128, n // 128
        out.append(byte | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _string(data: bytes, pos: int) -> tuple[bytes, int]:
    (n,) = struct.unpack_from("!H", data, pos)
    return data[pos + 2:pos + 2 + n], pos + 2 + n


def _publish_packet(topic: str, payload: bytes) -> bytes:
    body = struct.pack("!H", len(topic)) + topic.encode() + payload
    return bytes([0x30]) + _encode_length(len(body)) + body


class MiniBroker:
    def __init__(self, connack_code: int = 0):
        self.connack_code = connack_code
        self.connects: list[dict] = []
        self.publishes: list[tuple[str, bytes, bool]] = []
        self.subscriptions: list[str] = []
        self.retained: dict[str, bytes] = {}
        self._clients: list[socket.socket] = []
        self._lock = threading.Lock()
        self._server = socket.socket()
        self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server.bind(("127.0.0.1", 0))
        self._server.listen(8)
        self.port = self._server.getsockname()[1]
        self._stopped = False
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self) -> None:
        self._stopped = True
        self._server.close()
        with self._lock:
            for sock in self._clients:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                sock.close()

    def send(self, topic: str, payload: bytes) -> None:
        """Publish to every connected client that subscribed to ``topic``."""
        with self._lock:
            if topic not in self.subscriptions:
                return
            for sock in self._clients:
                try:
                    sock.sendall(_publish_packet(topic, payload))
                except OSError:
                    pass

    def _accept(self) -> None:
        while not self._stopped:
            try:
                sock, _ = self._server.accept()
            except OSError:
                return
            with self._lock:
                self._clients.append(sock)
            threading.Thread(target=self._serve, args=(sock,), daemon=True).start()

    def _serve(self, sock: socket.socket) -> None:
        try:
            while True:
                header = _read_exact(sock, 1)[0]
                data = _read_exact(sock, _remaining_length(sock))
                kind = header >> 4
                if kind == 1:
                    self._connect(sock, data)
                    if self.connack_code:
                        return
                elif kind == 3:
                    self._publish(sock, header, data)
                elif kind == 8:
                    pid = data[:2]
                    pos, granted, topics = 2, b"", []
                    while pos < len(data):
                        topic, pos = _string(data, pos)
                        granted += bytes([min(data[pos], 1)])
                        pos += 1
                        topics.append(topic.decode())
                    with self._lock:
                        self.subscriptions.extend(topics)
                    sock.sendall(bytes([0x90, 2 + len(granted)]) + pid + granted)
                elif kind == 12:
                    sock.sendall(b"\xd0\x00")
                elif kind == 14:
                    return
        except (ConnectionError, OSError, IndexError, struct.error):
            return  # gone, or not MQTT (a TLS handshake, say)
        finally:
            with self._lock:
                if sock in self._clients:
                    self._clients.remove(sock)
            sock.close()

    def _connect(self, sock: socket.socket, data: bytes) -> None:
        _, pos = _string(data, 0)
        flags = data[pos + 1]
        pos += 4
        client_id, pos = _string(data, pos)
        info = {"client_id": client_id.decode(), "will": None, "username": None,
                "password": None}
        if flags & 0x04:
            topic, pos = _string(data, pos)
            message, pos = _string(data, pos)
            info["will"] = (topic.decode(), message, bool(flags & 0x20))
        if flags & 0x80:
            username, pos = _string(data, pos)
            info["username"] = username.decode()
        if flags & 0x40:
            password, pos = _string(data, pos)
            info["password"] = password.decode()
        with self._lock:
            self.connects.append(info)
        sock.sendall(bytes([0x20, 2, 0, self.connack_code]))

    def _publish(self, sock: socket.socket, header: int, data: bytes) -> None:
        qos, retain = (header >> 1) & 3, bool(header & 1)
        topic, pos = _string(data, 0)
        if qos:
            pid = data[pos:pos + 2]
            pos += 2
            sock.sendall(b"\x40\x02" + pid)
        payload = data[pos:]
        with self._lock:
            self.publishes.append((topic.decode(), payload, retain))
            if retain:
                if payload:
                    self.retained[topic.decode()] = payload
                else:
                    self.retained.pop(topic.decode(), None)
