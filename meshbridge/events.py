"""Mesh events (docs/DESIGN.md, B9): new nodes, silent watchlist repeaters and new hop-hash
collisions, worked out from openHop's adverts. Pure state and no I/O: the service feeds it
each advert fetch, sends what it returns on the "event" budget, and saves ``state()``.

New nodes are those whose openHop ``first_seen`` is later than the newest ``first_seen`` of
the fetch before (a watermark kept across restarts), so a restart neither floods nor misses
what was first heard while the plugin was down. Collision groups are remembered by
``<bytes>:<prefix>``; a group that breaks up and forms again is new again. A watchlist node
alerts once per silence episode, which ends when it is heard again.

Node names are mesh-sourced: they arrive already cleaned (analytics.sanitize_advert) and
are defanged here unless the operator allows links.
"""

from __future__ import annotations

import math
from typing import Any

from . import analytics, look
from ._vendor.meshkit.sanitize import defang_urls
from .constants import BATCH_EVERY_S, BATCH_MAX, PENDING_NEW_MAX, WATCH_HEARD_S

_KINDS = ("new_node", "collision")


def _short(pubkey: str) -> str:
    return pubkey[:8]


def _hours(seconds: float) -> str:
    hours = seconds / 3600.0
    return "%d h" % hours if hours < 48 else "%d days" % (hours // 24)


class Events:
    def __init__(self) -> None:
        self.new_since: float | None = None        # the first_seen watermark
        self.collisions_known: set[str] | None = None  # None until the first fetch
        self.alerted: set[str] = set()             # silent watchlist nodes already alerted
        self.nodes: dict[str, dict] = {}           # the last fetch, by pubkey
        self.fetched_at: float | None = None
        self.silent: list[dict[str, Any]] = []
        # Items {"line" (plain text), "name", "value" (an embed field)}; not saved.
        self._pending: dict[str, list[dict[str, str]]] = {k: [] for k in _KINDS}
        self._overflow: dict[str, int] = {k: 0 for k in _KINDS}
        self._batch_at: dict[str, float | None] = {k: None for k in _KINDS}
        self.changed = False                       # state() differs from what was saved

    # ---------------------------------------------------------------- persisted state

    def load_state(self, obj: Any) -> None:
        """Restore what state() returned; anything malformed is ignored (a fresh start)."""
        if not isinstance(obj, dict):
            return
        since = obj.get("new_since")
        if type(since) in (int, float) and math.isfinite(since) and since >= 0:
            self.new_since = float(since)
        known = obj.get("collisions")
        if isinstance(known, list) and all(type(k) is str and len(k) <= 8 for k in known):
            self.collisions_known = set(known)
        alerted = obj.get("silent")
        if isinstance(alerted, list) and all(type(k) is str and len(k) == 64 for k in alerted):
            self.alerted = set(alerted)

    def state(self) -> dict[str, Any]:
        return {"new_since": self.new_since,
                "collisions": sorted(self.collisions_known or ()),
                "silent": sorted(self.alerted)}

    # ---------------------------------------------------------------- one advert fetch

    def update(self, rows: list[Any], now: float, *, enabled: dict[str, bool],
               watchlist: list[str], silence_hours: int, defang: bool) -> list[dict[str, str]]:
        """Take one fetch of adverts (all contact types). Queues new-node and collision
        items for the next batch and returns the silence alerts to send now, each
        ``{"line", "name", "value"}`` (see _item)."""
        before = self.state()
        self.nodes = analytics.merge_nodes(rows)
        self.fetched_at = now
        self._new_nodes(now, enabled["new_node"], defang)
        self._collisions(now, enabled["collision"], defang)
        alerts = self._silence(now, enabled["silence"], watchlist, silence_hours, defang)
        self.changed = self.changed or self.state() != before
        return alerts

    def _new_nodes(self, now: float, enabled: bool, defang: bool) -> None:
        if not self.nodes:
            if self.new_since is None:
                self.new_since = now  # an empty first fetch: whatever comes next is new
            return
        newest = max(n["first_seen"] for n in self.nodes.values())
        if self.new_since is not None and enabled:
            fresh = sorted((n for n in self.nodes.values() if n["first_seen"] > self.new_since),
                           key=lambda n: (n["first_seen"], n["pubkey"]))
            for node in fresh:
                name, short = _name(node, defang), _short(node["pubkey"])
                self._queue("new_node", _item("%s (%s, %s)" % (name, node["type"], short),
                                              name, "%s \u00B7 %s" % (node["type"], short)))
        self.new_since = newest if self.new_since is None else max(self.new_since, newest)

    def _collisions(self, now: float, enabled: bool, defang: bool) -> None:
        groups = analytics.collisions(list(self.nodes.values()), now)
        current: dict[str, dict] = {}
        for size, items in groups.items():
            for group in items:
                current["%s:%s" % (size, group["prefix"])] = group
        if self.collisions_known is not None and enabled:
            for key in sorted(set(current) - self.collisions_known):
                size, prefix = key.split(":")
                members = ", ".join("%s (%s)" % (_name(m, defang), _short(m["pubkey"]))
                                    for m in current[key]["nodes"][:5])
                more = len(current[key]["nodes"]) - 5
                head = "%s-byte prefix %s" % (size, prefix)
                rest = members + (" +%d more" % more if more > 0 else "")
                self._queue("collision", _item("%s: %s" % (head, rest), head, rest))
        self.collisions_known = set(current)

    def _silence(self, now: float, enabled: bool, watchlist: list[str], silence_hours: int,
                 defang: bool) -> list[dict[str, str]]:
        limit = silence_hours * 3600.0
        alerts, silent = [], []
        self.alerted &= set(watchlist)
        for pubkey in watchlist:
            node = self.nodes.get(pubkey)
            last_seen = node["last_seen"] if node else None
            if last_seen is not None and now - last_seen < limit:
                self.alerted.discard(pubkey)  # heard again: the episode is over
                continue
            name = node["name"] if node else ""
            silent.append({"pubkey": pubkey, "name": name, "last_seen": last_seen})
            if enabled and pubkey not in self.alerted:
                self.alerted.add(pubkey)
                label = _name(node, defang) if node else "(unknown)"
                since = ("not heard for %s" % _hours(now - last_seen) if last_seen is not None
                         else "not heard in 30 days")
                alerts.append(_item("Silent: %s (%s) %s" % (label, _short(pubkey), since),
                                    label, "%s \u00B7 %s" % (_short(pubkey), since)))
        self.silent = silent
        return alerts

    # ---------------------------------------------------------------- batches

    def _queue(self, kind: str, item: dict[str, str]) -> None:
        if len(self._pending[kind]) < PENDING_NEW_MAX:
            self._pending[kind].append(item)
        else:
            self._overflow[kind] += 1

    def pending(self, kind: str) -> int:
        return len(self._pending[kind]) + self._overflow[kind]

    def clear_pending(self) -> None:
        for kind in _KINDS:
            self._pending[kind], self._overflow[kind] = [], 0

    @property
    def last_batch_at(self) -> float | None:
        times = [t for t in self._batch_at.values() if t is not None]
        return max(times) if times else None

    def due_batches(self, now: float) -> list[tuple[str, str, dict[str, Any]]]:
        """``(kind, text, embed)`` for each kind with something pending and no batch in the
        last BATCH_EVERY_S: at most BATCH_MAX items, then "+N more". ``text`` is the plain
        version (Slack, generic); ``embed`` is the Discord one (look.event_embed)."""
        out = []
        for kind in _KINDS:
            total = self.pending(kind)
            last = self._batch_at[kind]
            if not total or (last is not None and now - last < BATCH_EVERY_S):
                continue
            items = self._pending[kind][:BATCH_MAX]
            lines = [it["line"] for it in items]
            title = ("New nodes heard (%d)" if kind == "new_node"
                     else "New hop-hash collisions (%d)") % total
            text = "\n".join([title + ":"] + ["- " + line for line in lines])
            if total > len(lines):
                text += "\n+%d more" % (total - len(lines))
            out.append((kind, text, look.event_embed(kind, items, total - len(items))))
            self._pending[kind], self._overflow[kind] = [], 0
            self._batch_at[kind] = now
        return out

    # ---------------------------------------------------------------- watch sensors

    def watch_states(self, watchlist: list[str], now: float) -> list[dict[str, Any]]:
        """For MQTT: per watchlist node, its name and whether it was heard in the last hour
        (None before the first fetch)."""
        out = []
        for pubkey in watchlist:
            node = self.nodes.get(pubkey)
            if self.fetched_at is None:
                heard = None
            else:
                heard = bool(node and now - node["last_seen"] < WATCH_HEARD_S)
            out.append({"pubkey": pubkey, "name": node["name"] if node else "",
                        "heard": heard})
        return out


def _item(line: str, name: str, value: str) -> dict[str, str]:
    """One event: the plain ``line``, and the same as an embed field (``name`` in bold,
    ``value`` under it)."""
    return {"line": line, "name": name, "value": value}


def _name(node: dict, defang: bool) -> str:
    name = node.get("name") or "(no name)"
    return defang_urls(name) if defang else name
