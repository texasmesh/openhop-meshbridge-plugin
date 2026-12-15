"""The channel relay (docs/DESIGN.md, B1, B5, B8, B11, B19-B22): from openHop's group-text
rows to ``[#channel] sender: text`` lines for webhooks.

Pure state and no I/O: the service feeds it the rows of each poll and a ``send`` callback
that queues one line on the channel's webhook. Every decrypted string is attacker-
controlled; only the formatted line and its three fields ever leave this module, and
nothing about a message is kept but its packet hash (B19) and the sender's rate window.
"""

from __future__ import annotations

import collections
import json
import math
from typing import Any, Callable, Iterable

from ._vendor.meshkit.channels import channel_hash_byte, decrypt_group_text, hashtag_secret
from ._vendor.meshkit.sanitize import clean_name, defang_urls, relay_text
from .constants import (
    CLOCK_SKEW_MAX_S, DEDUPE_MAX, DEDUPE_TTL_S, NAME_MAX, PUBLIC_CHANNEL, PUBLIC_SECRET,
    RELAY_TEXT_MAX, SENDER_LIMIT, SENDER_WINDOW_S, SENDERS_TRACKED_MAX,
)

PAYLOAD_HEX_MAX = 2 * 256  # a LoRa frame is at most 255 bytes
PACKET_HASH_MAX = 128
# B19: all that is kept of a row, with "hops" (the length of the path the copy arrived
# with; the path itself is dropped).
ROW_KEYS = ("payload", "packet_hash", "timestamp", "is_duplicate")
FLOOD_ROUTES = (0, 1)  # transport flood, flood: the path is the hops taken so far
HOPS_MAX = 64          # MeshCore's longest path
# openHop writes the path with json.dumps: at most 64 1-byte hashes as '"AB", ' = 384
# characters (2-byte: 32 hops, 3-byte: 21). Anything far longer isn't a real path.
PATH_JSON_MAX = 64 * 9 + 2

# (channel name, target name, text, fields) -> True when it was queued.
Send = Callable[[str, str, str, dict], bool]


def _counters() -> dict[str, Any]:
    return {"relayed": 0, "skipped_optout": 0, "skipped_blocked": 0, "skipped_rate": 0,
            "last_at": None}


def trim_row(row: dict) -> dict:
    """Only what the relay needs (B19): the rest of openHop's row (SNR, path, ...) is
    dropped as soon as it arrives. The path is reduced to its length first."""
    out = {k: row.get(k) for k in ROW_KEYS}
    out["hops"] = hop_count(row)
    return out


def hop_count(row: dict) -> int | None:
    """How many repeaters a flood copy passed through before this one heard it: the length
    of openHop's ``original_path`` (a JSON list of hash strings, or a list). No path is 0:
    heard straight from the sender. None when unknown (not flood-routed, or malformed)."""
    if row.get("route") not in FLOOD_ROUTES or type(row.get("route")) is not int:
        return None
    if "original_path" not in row:
        return None  # an openHop that doesn't send it: unknown, not "direct"
    path = row["original_path"]
    if path is None:
        return 0
    if type(path) is str:
        if len(path) > PATH_JSON_MAX:
            return None
        try:
            path = json.loads(path)
        except ValueError:
            return None
    if type(path) is not list or len(path) > HOPS_MAX or \
            not all(type(h) is str for h in path):
        return None
    return len(path)


class Relay:
    def __init__(self) -> None:
        self._channels: list[dict[str, Any]] = []         # {"channel", "target", "secret", "hash"}
        self._counts: dict[str, dict[str, Any]] = {}      # by channel name
        self._seen: "collections.OrderedDict[str, float]" = collections.OrderedDict()
        self._senders: "collections.OrderedDict[str, collections.deque]" = \
            collections.OrderedDict()
        self.marker = "#nobridge"
        self.blocked: frozenset[str] = frozenset()
        self.relay_links = False

    # ---------------------------------------------------------------- config

    def configure(self, channels: Iterable[dict[str, str]], *, marker: str,
                  blocked: Iterable[str], relay_links: bool) -> None:
        """Opted-in channels, each ``{"channel": "#name" or "Public", "target": "<webhook
        name>"}`` (already validated). A channel kept across a change keeps its counters."""
        self._channels = []
        counts: dict[str, dict[str, Any]] = {}
        for entry in channels:
            name = entry["channel"]
            secret = channel_secret(name)
            self._channels.append({"channel": name, "target": entry["target"],
                                   "secret": secret, "hash": channel_hash_byte(secret)})
            counts[name] = self._counts.get(name) or _counters()
        self._counts = counts
        self.marker = marker.casefold()
        self.blocked = frozenset(_sender_key(b) for b in blocked if _sender_key(b))
        self.relay_links = relay_links

    @property
    def enabled(self) -> bool:
        return bool(self._channels)

    def stats(self) -> list[dict[str, Any]]:
        return [{"channel": c["channel"], "target": c["target"], **self._counts[c["channel"]]}
                for c in self._channels]

    # ---------------------------------------------------------------- processing

    def process(self, rows: Iterable[dict], now: float, send: Send) -> None:
        """Relay what qualifies in ``rows`` (oldest first). See the steps below."""
        self._expire(now)
        for row in rows:
            self._one(row, now, send)

    def _one(self, row: dict, now: float, send: Send) -> None:
        # 1. B11: only what openHop heard first, and each packet once (24 h, <= 10k).
        dup = row.get("is_duplicate")
        if type(dup) not in (int, bool) or dup:
            return
        packet_hash = row.get("packet_hash")
        if (type(packet_hash) is not str or not packet_hash
                or len(packet_hash) > PACKET_HASH_MAX or packet_hash in self._seen):
            return
        received = row.get("timestamp")
        if type(received) not in (int, float) or not math.isfinite(received):
            return
        payload = _payload(row.get("payload"))
        if payload is None:
            return
        # 2-3. The channel hash byte picks candidates; the MAC decides.
        channel, message = None, None
        for candidate in self._channels:
            if payload[0] != candidate["hash"]:
                continue
            message = decrypt_group_text(candidate["secret"], payload)
            if message is not None:
                channel = candidate
                break
        if channel is None or message is None:
            return
        self._remember(packet_hash, now)  # skipped or relayed, it is never looked at again
        # 4. B11: valid UTF-8 (meshkit maps bad bytes to U+FFFD), "name: text" shape.
        if "�" in message.sender or "�" in message.text:
            return
        sender = clean_name(message.sender, NAME_MAX)
        text = relay_text(message.text, RELAY_TEXT_MAX)  # B1
        if not sender or not text:
            return
        # 5. B11: the sender's clock must be within 15 minutes of openHop's receipt.
        if abs(message.timestamp - received) > CLOCK_SKEW_MAX_S:
            return
        counts = self._counts[channel["channel"]]
        # 6. B21: the sender's own opt-out.
        if self.marker and self.marker in message.text.casefold():
            counts["skipped_optout"] += 1
            return
        # 7. B21: the operator's blocklist.
        key = _sender_key(sender)
        if key in self.blocked:
            counts["skipped_blocked"] += 1
            return
        # 8. B8: at most 5 per sender name per 10 minutes, across all channels.
        if not self._allow_sender(key, now):
            counts["skipped_rate"] += 1
            return
        # 9. B5, B22: the line, and nothing but the channel, the sender, the text and the
        # hop count (never the path).
        if not self.relay_links:
            sender, text = defang_urls(sender), defang_urls(text)
        line = "[%s] %s: %s" % (channel["channel"], sender, text)
        hops = row.get("hops")
        fields = {"channel": channel["channel"], "sender": sender, "message": text,
                  "hops": hops if type(hops) is int and 0 <= hops <= HOPS_MAX else None}
        # 10. Queued on the channel's webhook, "relay" budget.
        if send(channel["channel"], channel["target"], line, fields):
            counts["relayed"] += 1
            counts["last_at"] = now

    # ---------------------------------------------------------------- bounded memory

    def _remember(self, packet_hash: str, now: float) -> None:
        self._seen[packet_hash] = now
        self._seen.move_to_end(packet_hash)
        while len(self._seen) > DEDUPE_MAX:
            self._seen.popitem(last=False)

    def _expire(self, now: float) -> None:
        while self._seen:
            first = next(iter(self._seen))
            if now - self._seen[first] < DEDUPE_TTL_S:
                break
            del self._seen[first]

    def _allow_sender(self, key: str, now: float) -> bool:
        times = self._senders.get(key)
        if times is None:
            times = self._senders[key] = collections.deque()
        self._senders.move_to_end(key)
        while times and now - times[0] >= SENDER_WINDOW_S:
            times.popleft()
        if len(times) >= SENDER_LIMIT:
            return False
        times.append(now)
        while len(self._senders) > SENDERS_TRACKED_MAX:
            self._senders.popitem(last=False)  # the least recently active sender
        return True

    @property
    def seen_count(self) -> int:
        return len(self._seen)


def channel_secret(name: str) -> bytes:
    """Public's fixed key, or the key MeshCore derives from a hashtag name (B20)."""
    return PUBLIC_SECRET if name == PUBLIC_CHANNEL else hashtag_secret(name)


def _sender_key(name: Any) -> str:
    """How sender names compare (B8, B21): cleaned, then case-folded."""
    return clean_name(name, NAME_MAX).casefold()


def _payload(value: Any) -> bytes | None:
    if type(value) is not str or not 2 <= len(value) <= PAYLOAD_HEX_MAX:
        return None
    try:
        return bytes.fromhex(value)
    except ValueError:
        return None
