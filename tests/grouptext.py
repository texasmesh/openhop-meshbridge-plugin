"""Real GRP_TXT payloads for the tests, made with openhop_core's own encrypt path as
meshkit's tests/vectors/make_group_text.py does."""

from __future__ import annotations

import hashlib

from openhop_core.protocol.crypto import CryptoUtils
from openhop_core.protocol.identity import LocalIdentity
from openhop_core.protocol.packet_builder import PacketBuilder


PUBLIC = bytes.fromhex("8b3387e9c5cdea6ac9e5edbaa115cd72")  # MeshCore's published key


def hashtag(name: str) -> bytes:
    """The channel's key: Public's fixed one, else sha256 of the hashtag name."""
    if name == "Public":
        return PUBLIC
    return hashlib.sha256(name.encode("ascii")).digest()[:16]


def hash_byte(secret: bytes) -> int:
    material = secret[:16] if len(secret) >= 32 and secret[16:32] == bytes(16) else secret
    return hashlib.sha256(material).digest()[0]


_IDENTITY = None


def built(channel: str, sender: str, message: str, ts: int) -> bytes:
    """Through openhop_core's PacketBuilder, as a node sending to the channel would."""
    global _IDENTITY
    if _IDENTITY is None:
        _IDENTITY = LocalIdentity()
    channels = [{"name": "c", "secret": hashtag(channel)}]
    packet = PacketBuilder.create_group_datagram("c", _IDENTITY, message, sender, channels,
                                                 timestamp=ts)
    return bytes(packet.get_payload())


def raw(channel: str, body: bytes, ts: int, flags: int = 0) -> bytes:
    """Any plaintext body, encrypted as openhop_core and the firmware do."""
    secret = hashtag(channel)
    key = secret.ljust(32, b"\x00")
    plain = ts.to_bytes(4, "little") + bytes([flags]) + body
    return bytes([hash_byte(secret)]) + CryptoUtils.encrypt_then_mac(key[:16], key, plain)


_N = [0]


_DEFAULT = object()


def row(payload: bytes, timestamp: float, *, is_duplicate: int = 0,
        packet_hash: str | None = None, route: int = 1, original_path=_DEFAULT) -> dict:
    """An openHop packets row (as /api/filtered_packets returns it), with path and radio
    fields the relay must never pass on."""
    _N[0] += 1
    if original_path is _DEFAULT:
        original_path = '["AA", "BB"]'  # openHop's API sends the JSON text, not a list
    return {"id": _N[0], "timestamp": timestamp, "type": 5, "route": route,
            "length": len(payload), "rssi": -97, "snr": 6.25, "score": 0.9,
            "transmitted": 1, "is_duplicate": is_duplicate, "drop_reason": None,
            "src_hash": "ab", "dst_hash": None, "path_hash": "cd",
            "payload": payload.hex(), "payload_length": len(payload),
            "packet_hash": packet_hash or hashlib.sha256(payload + bytes([_N[0] % 256])
                                                         ).hexdigest()[:16].upper(),
            "original_path": original_path, "forwarded_path": None}
