"""Pure analytics over advert rows (no I/O). Copied from Mesh Lens (meshlens/analytics.py),
trimmed to what the events need, with meshkit's clean_name for names."""

from __future__ import annotations

import math
from typing import Any

from ._vendor.meshkit.sanitize import clean_name
from .constants import (
    COLLISION_ACTIVE_DAYS, COLLISION_GROUPS_MAX, COLLISION_WINDOW_DAYS, CONTACT_TYPES,
    NAME_MAX, PUBKEY_RE,
)

DAY_S = 86400.0
OTHER_TYPE = "Other"


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    v = float(v)
    return v if math.isfinite(v) else None


def sanitize_advert(row: Any) -> dict | None:
    """A clean node dict (pubkey, name, type, first_seen, last_seen), or None if the row must
    be dropped. The name is mesh-sourced: controls and bidi characters removed, capped."""
    if not isinstance(row, dict):
        return None
    pk = row.get("pubkey")
    if not isinstance(pk, str):
        return None
    pk = pk.strip().lower()
    if not PUBKEY_RE.fullmatch(pk):
        return None
    ctype = row.get("contact_type")
    if ctype not in CONTACT_TYPES:
        ctype = OTHER_TYPE
    first, last = _num(row.get("first_seen")), _num(row.get("last_seen"))
    first = first if first is not None and first >= 0 else None
    last = last if last is not None and last >= 0 else None
    if first is None:
        first = last if last is not None else 0.0
    if last is None:
        last = first
    return {"pubkey": pk, "name": clean_name(row.get("node_name"), NAME_MAX), "type": ctype,
            "first_seen": first, "last_seen": last}


def merge_nodes(rows: list[Any]) -> dict[str, dict]:
    """Sanitized nodes by pubkey; a pubkey listed twice keeps its latest last_seen and its
    earliest first_seen."""
    nodes: dict[str, dict] = {}
    for row in rows:
        node = sanitize_advert(row)
        if node is None:
            continue
        old = nodes.get(node["pubkey"])
        if old is not None:
            if old["last_seen"] > node["last_seen"]:
                node = {**old, "first_seen": min(old["first_seen"], node["first_seen"])}
            else:
                node["first_seen"] = min(old["first_seen"], node["first_seen"])
        nodes[node["pubkey"]] = node
    return nodes


def collisions(nodes, now: float) -> dict:
    """Repeaters heard in the window sharing the first N bytes of their pubkey."""
    cutoff = now - COLLISION_WINDOW_DAYS * DAY_S
    active_cutoff = now - COLLISION_ACTIVE_DAYS * DAY_S
    reps = [n for n in nodes if n.get("type") == "Repeater" and n["last_seen"] >= cutoff]
    out = {}
    for size in (1, 2, 3):
        buckets: dict[str, list] = {}
        for n in reps:
            buckets.setdefault(n["pubkey"][:2 * size], []).append(n)
        groups = []
        for prefix, members in buckets.items():
            if len(members) < 2:
                continue
            members.sort(key=lambda m: (-m["last_seen"], m["pubkey"]))
            groups.append({"prefix": prefix, "nodes": [
                {"pubkey": m["pubkey"], "name": m["name"], "last_seen": m["last_seen"],
                 "active": m["last_seen"] >= active_cutoff} for m in members]})
        groups.sort(key=lambda g: (-len(g["nodes"]), g["prefix"]))
        out[str(size)] = groups[:COLLISION_GROUPS_MAX]
    return out
