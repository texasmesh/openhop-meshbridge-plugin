"""How Mesh Bridge's posts look on Discord: rich embeds (meshkit 0.3, ``embed=``).

Only the shape is decided here: which text goes in the author, title, description, fields
and footer, and the colours. Every string that comes from the mesh (sender, text, node
names) is still hostile; meshkit cleans it, escapes Discord markdown where Discord renders
it, and never sends a URL, image or icon. Slack and generic webhooks ignore the embed and
get the plain line, so their payloads are unchanged (B3, B4).

A relay embed holds the channel, the sender, the text and the hop count, and nothing else
(B22): never the path, signal, position or key.
"""

from __future__ import annotations

import hashlib
from typing import Any

from .constants import PUBLIC_CHANNEL

SOURCE = "Mesh Bridge"

# Discord-ish colours that read on both the light and the dark theme.
PUBLIC_COLOR = 0x5865F2                  # blurple: the channel everyone shares
CHANNEL_COLORS = (0x1ABC9C, 0x3498DB, 0x9B59B6, 0xE91E63, 0xE67E22, 0x2ECC71, 0xF1C40F,
                  0x00B8D4, 0xFF7043, 0x7E57C2)
EVENT_STYLE = {
    "new_node": ("\U0001F195", "New node heard", "New nodes heard", 0x2ECC71),
    "collision": ("⚠️", "New hop-hash collision", "New hop-hash collisions",
                  0xE67E22),
    "silence": ("\U0001F507", "Repeater gone quiet", "Repeaters gone quiet", 0xE74C3C),
}
TEST_COLOR = 0x57F287


def channel_color(channel: str) -> int:
    """A stable colour per channel, so a busy Discord channel shows at a glance which mesh
    channel each message came from. Public always gets blurple."""
    if channel == PUBLIC_CHANNEL:
        return PUBLIC_COLOR
    digest = hashlib.sha256(channel.encode("utf-8")).digest()
    return CHANNEL_COLORS[digest[0] % len(CHANNEL_COLORS)]


def hops_text(hops: int | None) -> str | None:
    if hops is None:
        return None
    return "direct" if hops == 0 else "1 hop" if hops == 1 else "%d hops" % hops


def relay_embed(channel: str, sender: str, text: str,
                hops: int | None = None) -> dict[str, Any]:
    """The sender as the author line, the message as the body, the channel and how many
    hops it took (when known) in the footer, and the channel as the colour bar."""
    parts = ["\U0001F4E1 " + channel, hops_text(hops), SOURCE]
    return {"author": sender, "description": text, "color": channel_color(channel),
            "footer": " · ".join(p for p in parts if p)}


def event_embed(kind: str, items: list[dict[str, str]], more: int = 0) -> dict[str, Any]:
    """A batch of events (or one silence alert): one field per item, the item's ``name``
    in bold and its ``value`` under it, then "+N more" in the footer. Items are at most
    BATCH_MAX (20), under Discord's 25 fields."""
    icon, one, many, color = EVENT_STYLE[kind]
    total = len(items) + more
    title = "%s %s" % (icon, one if total == 1 else "%s (%d)" % (many, total))
    footer = SOURCE if not more else "%s · +%d more not shown" % (SOURCE, more)
    return {"title": title, "color": color, "footer": footer,
            "fields": [{"name": it["name"], "value": it["value"], "inline": kind == "new_node"}
                       for it in items]}


def test_embed() -> dict[str, Any]:
    return {"title": "✅ Mesh Bridge is connected", "color": TEST_COLOR,
            "description": "This webhook works. Relayed channels and mesh events will "
                           "appear here.", "footer": SOURCE}
