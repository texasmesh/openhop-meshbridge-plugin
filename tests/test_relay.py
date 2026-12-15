"""The channel relay end to end: real encrypted GRP_TXT payloads served by a fake openHop,
relayed by the service, received by a fake webhook."""

import json

import pytest

from meshbridge import constants as C
from meshbridge import look
from meshbridge.relay import Relay, channel_secret

from grouptext import built, raw, row
from helpers import NOW, Clock, add_hook, connected, deliver, reconfigure

TS = int(NOW)


async def relay_service(openhop, openhop_http, receiver, *, fmt="generic", channels=("#bot",),
                        relay=None, clock=None, mono=None):
    service = await connected(openhop, openhop_http, clock=clock, mono=mono)
    await add_hook(service, "ops", receiver.url(), fmt)
    await reconfigure(service, openhop, openhop_http, relay={
        "channels": [{"channel": c, "target": "ops"} for c in channels], **(relay or {})})
    assert service.problems == []
    return service


def texts(receiver, key="text"):
    return [p["json"][key] for p in receiver.posts]


async def poll_and_deliver(service):
    await service.poll()
    await deliver(service)


# ---------------------------------------------------------------------- the pipeline


async def test_a_message_is_relayed_as_channel_sender_text(openhop, openhop_http, receiver):
    service = await relay_service(openhop, openhop_http, receiver)
    openhop_http.packets = [row(built("#bot", "alice", "hello mesh", TS - 3), NOW - 2)]
    await poll_and_deliver(service)
    # B4, B22: the line, the raw fields, and nothing else (no SNR, path or pubkey).
    assert [p["json"] for p in receiver.posts] == [{
        "text": "[#bot] alice: hello mesh", "event": "relay", "source": "Mesh Bridge",
        "channel": "#bot", "sender": "alice", "message": "hello mesh", "hops": 2}]
    stats = service.runtime_payload()["relay"]["channels"]
    assert stats == [{"channel": "#bot", "target": "ops", "relayed": 1, "skipped_optout": 0,
                      "skipped_blocked": 0, "skipped_rate": 0, "last_at": NOW}]
    assert service.runtime_payload()["webhooks"][0]["relay"] == {"sent": 1, "dropped": 0}


async def test_public_is_relayed_when_opted_in_by_name(openhop, openhop_http, receiver):
    """B20: "Public" uses MeshCore's fixed key; #public is a different (hashtag) channel."""
    service = await relay_service(openhop, openhop_http, receiver, channels=("Public",))
    openhop_http.packets = [
        row(built("#public", "bob", "hashtag", TS), NOW - 3),
        row(built("Public", "alice", "hello public", TS), NOW - 2),
    ]
    await poll_and_deliver(service)
    assert [p["json"] for p in receiver.posts] == [{
        "text": "[Public] alice: hello public", "event": "relay", "source": "Mesh Bridge",
        "channel": "Public", "sender": "alice", "message": "hello public", "hops": 2}]


def test_public_key_is_meshcores():
    """Pinned independently of the constant: MeshCore's Public channel hash byte is 0x11."""
    from meshbridge._vendor.meshkit.channels import channel_hash_byte
    secret = channel_secret("Public")
    assert secret.hex() == "8b3387e9c5cdea6ac9e5edbaa115cd72"
    assert channel_hash_byte(secret) == 0x11
    assert channel_secret("#public") != secret


async def test_public_is_not_relayed_unless_opted_in(openhop, openhop_http, receiver):
    service = await relay_service(openhop, openhop_http, receiver, channels=("#bot",))
    openhop_http.packets = [row(built("Public", "alice", "hello public", TS), NOW - 2)]
    await poll_and_deliver(service)
    assert receiver.posts == []


async def test_polling_asks_for_type_5_limit_200_and_float_timestamps(openhop, openhop_http,
                                                                      receiver):
    """B19."""
    service = await relay_service(openhop, openhop_http, receiver)
    openhop_http.packets = [row(built("#bot", "alice", "hi", TS - 3), NOW - 2.5)]
    await service.poll()
    queries = [r["query"] for r in openhop_http.requests if r["path"] == C.FILTERED_PACKETS_PATH]
    assert queries[0]["type"] == ["5"] and queries[0]["limit"] == ["200"]
    assert queries[0]["start_timestamp"] == [repr(NOW - 15.0)]
    await service.poll()
    queries = [r["query"] for r in openhop_http.requests if r["path"] == C.FILTERED_PACKETS_PATH]
    assert queries[-1]["start_timestamp"] == [repr(NOW - 3.5)]  # newest - 1 s


async def test_relay_is_off_by_default_and_fetches_no_packets(openhop, openhop_http, receiver):
    """B20: no channel opted in, no packets fetched (and never DMs: type is always 5)."""
    service = await connected(openhop, openhop_http)
    await add_hook(service, "ops", receiver.url())
    openhop_http.packets = [row(built("#bot", "alice", "hi", TS), NOW)]
    await service.poll()
    assert C.FILTERED_PACKETS_PATH not in openhop_http.paths()


async def test_only_opted_in_channels_are_relayed(openhop, openhop_http, receiver):
    service = await relay_service(openhop, openhop_http, receiver, channels=("#bot", "#Mesh-2"))
    openhop_http.packets = [
        row(built("#test", "bob", "not opted in", TS), NOW - 4),
        row(built("#bot", "alice", "one", TS), NOW - 3),
        row(built("#mesh-2", "carol", "wrong case is another channel", TS), NOW - 2),
        row(built("#Mesh-2", "carol", "two", TS), NOW - 1),
    ]
    await poll_and_deliver(service)
    assert texts(receiver) == ["[#bot] alice: one", "[#Mesh-2] carol: two"]


async def test_b11_duplicates_and_repeats_are_dropped(openhop, openhop_http, receiver):
    service = await relay_service(openhop, openhop_http, receiver)
    payload = built("#bot", "alice", "once", TS)
    openhop_http.packets = [
        row(payload, NOW - 3, packet_hash="H1"),
        row(payload, NOW - 2, is_duplicate=1, packet_hash="H1"),
        row(built("#bot", "bob", "dup flag", TS), NOW - 2, is_duplicate=1),
        row(built("#bot", "eve", "no hash", TS), NOW - 1, packet_hash=""),
    ]
    openhop_http.packets[-1]["packet_hash"] = None
    await poll_and_deliver(service)
    await poll_and_deliver(service)  # the 1 s overlap re-reads the newest rows
    openhop_http.packets.append(row(payload, NOW, packet_hash="H1"))  # heard again later
    await poll_and_deliver(service)
    assert texts(receiver) == ["[#bot] alice: once"]


async def test_b11_the_message_clock_must_be_within_15_minutes(openhop, openhop_http,
                                                               receiver):
    service = await relay_service(openhop, openhop_http, receiver)
    openhop_http.packets = [
        row(built("#bot", "a", "early", TS - 3 - 901), NOW - 3),
        row(built("#bot", "b", "late", TS - 2 + 901), NOW - 2),
        row(built("#bot", "c", "edge", TS - 1 - 900), NOW - 1),
    ]
    await poll_and_deliver(service)
    assert texts(receiver) == ["[#bot] c: edge"]


async def test_b11_text_must_be_valid_plain_name_colon_text(openhop, openhop_http, receiver):
    service = await relay_service(openhop, openhop_http, receiver)
    openhop_http.packets = [
        row(raw("#bot", b"eve: bad \xff\xfe bytes", TS), NOW - 6),
        row(raw("#bot", b"no sender here", TS), NOW - 5),
        row(raw("#bot", b": empty sender", TS), NOW - 4),
        row(raw("#bot", b"alice: signed", TS, flags=1 << 2), NOW - 3),
        row(raw("#bot", b"alice:   ", TS), NOW - 2),
        row(raw("#bot", b"ok: fine\x00junk", TS), NOW - 1),
    ]
    openhop_http.packets.append(dict(row(b"", NOW), payload="zz"))
    await poll_and_deliver(service)
    assert texts(receiver) == ["[#bot] ok: fine"]


async def test_b1_and_b5_text_is_one_line_capped_and_defanged(openhop, openhop_http, receiver,
                                                              monkeypatch):
    # A LoRa frame cannot carry 400 characters, so the cap is lowered to show it is applied
    # after the whitespace is collapsed.
    from meshbridge import relay as relay_module
    monkeypatch.setattr(relay_module, "RELAY_TEXT_MAX", 20)
    service = await relay_service(openhop, openhop_http, receiver)
    long = "word    \n" * 30
    openhop_http.packets = [
        row(built("#bot", "al‮ice\n", "a\nb\tc   d e https://x.io/y", TS), NOW - 2),
        row(built("#bot", "bob", long, TS), NOW - 1),
    ]
    await poll_and_deliver(service)
    first, second = receiver.posts
    # cut at 20 ("a b c d e https://x."), then defanged
    assert first["json"]["text"] == "[#bot] alice: a b c d e https[:]//x."
    assert first["json"]["message"] == "a b c d e https[:]//x."
    assert second["json"]["message"] == "word word word word"  # 20, then trimmed


async def test_b5_relay_links_keeps_urls(openhop, openhop_http, receiver):
    service = await relay_service(openhop, openhop_http, receiver, relay={"relay_links": True})
    openhop_http.packets = [row(built("#bot", "al", "see https://x.io", TS), NOW - 1)]
    await poll_and_deliver(service)
    assert texts(receiver) == ["[#bot] al: see https://x.io"]


async def test_b2_discord_payload(openhop, openhop_http, receiver):
    service = await relay_service(openhop, openhop_http, receiver, fmt="discord")
    text = "@everyone **bold** [x](https://evil) # h > q `c` ||s|| -"
    openhop_http.packets = [row(built("#bot", "_m_", text, TS), NOW - 1)]
    await poll_and_deliver(service)
    body = receiver.posts[0]["json"]
    # B2 with meshkit 0.3 embeds: no content (nothing for Discord to unfurl), no mentions,
    # markdown escaped where Discord renders it; author and footer are plain text there.
    assert body == {
        "embeds": [{
            "author": {"name": "_m_"},
            "description": r"@everyone \*\*bold\*\* \[x\]\(https\[:\]//evil\) \# h "
                           r"\> q \`c\` \|\|s\|\| \-",
            "color": look.channel_color("#bot"),
            "footer": {"text": "\U0001F4E1 #bot \u00B7 2 hops \u00B7 Mesh Bridge"}}],
        "allowed_mentions": {"parse": []}, "username": "Mesh Bridge"}


async def test_public_has_its_own_colour_on_discord(openhop, openhop_http, receiver):
    service = await relay_service(openhop, openhop_http, receiver, fmt="discord",
                                  channels=("Public",))
    openhop_http.packets = [row(built("Public", "alice", "hi", TS), NOW - 1)]
    await poll_and_deliver(service)
    (embed,) = receiver.posts[0]["json"]["embeds"]
    assert embed["color"] == look.PUBLIC_COLOR
    assert embed["footer"] == {"text": "\U0001F4E1 Public \u00B7 2 hops \u00B7 Mesh Bridge"}


async def test_b3_slack_payload(openhop, openhop_http, receiver):
    service = await relay_service(openhop, openhop_http, receiver, fmt="slack")
    openhop_http.packets = [row(built("#bot", "al", "<!channel> & <https://x|y>", TS), NOW - 1)]
    await poll_and_deliver(service)
    assert receiver.posts[0]["json"] == {
        "text": "[#bot] al: &lt;!channel&gt; &amp; &lt;https[:]//x|y&gt;",
        "unfurl_links": False, "unfurl_media": False}


async def test_b4_generic_defuses_mentions(openhop, openhop_http, receiver):
    service = await relay_service(openhop, openhop_http, receiver)
    openhop_http.packets = [row(built("#bot", "al", "@room @everyone", TS), NOW - 1)]
    await poll_and_deliver(service)
    body = receiver.posts[0]["json"]
    assert body["text"] == "[#bot] al: @‍room @‍everyone"
    assert body["message"] == "@room @everyone"  # the raw field, as B4 asks


async def test_b21_nobridge_and_blocked_senders(openhop, openhop_http, receiver):
    service = await relay_service(openhop, openhop_http, receiver, relay={
        "nobridge_marker": "#NoBridge", "blocked_senders": ["Spammer", " Troll "]})
    openhop_http.packets = [
        row(built("#bot", "alice", "private chat #nobridge", TS), NOW - 5),
        row(built("#bot", "SPAMMER", "buy now", TS), NOW - 4),
        row(built("#bot", "troll", "hi", TS), NOW - 3),
        row(built("#bot", "bob", "public", TS), NOW - 2),
    ]
    await poll_and_deliver(service)
    assert texts(receiver) == ["[#bot] bob: public"]
    stats = service.runtime_payload()["relay"]["channels"][0]
    assert (stats["skipped_optout"], stats["skipped_blocked"], stats["relayed"]) == (1, 2, 1)


async def test_b8_five_per_sender_per_ten_minutes(openhop, openhop_http, receiver):
    clock = Clock(NOW)
    service = await relay_service(openhop, openhop_http, receiver, clock=clock)
    openhop_http.packets = [row(built("#bot", "Alice" if i % 2 else "alice", "m%d" % i, TS),
                                NOW - 10 + i) for i in range(7)]
    openhop_http.packets.append(row(built("#bot", "bob", "other", TS), NOW - 1))
    await poll_and_deliver(service)
    assert len(receiver.posts) == 6  # 5 from alice/Alice, 1 from bob
    assert service.runtime_payload()["relay"]["channels"][0]["skipped_rate"] == 2
    clock.t += C.SENDER_WINDOW_S
    openhop_http.packets = [row(built("#bot", "alice", "later", int(clock.t)), clock.t - 1)]
    await poll_and_deliver(service)
    assert texts(receiver)[-1] == "[#bot] alice: later"


async def test_b19_too_many_pages_is_a_gap_and_a_problem(openhop, openhop_http, receiver):
    service = await relay_service(openhop, openhop_http, receiver)
    openhop_http.packets = [row(built("#bot", "a", "m%d" % i, TS), NOW - 10 + i * 0.001)
                            for i in range(C.PACKETS_LIMIT * C.PACKETS_MAX_PAGES + 1)]
    await service.poll()
    rt = service.runtime_payload()
    assert rt["relay"]["gap"] is True
    assert any("not relayed" in p for p in rt["problems"])
    assert rt["connection"]["state"] == "connected"
    assert service.webhooks._queue.qsize() == 0  # nothing half-processed
    assert service._cursor == NOW - 1.0          # moved on, so the next poll is not stuck


async def test_b19_rows_are_cut_to_what_the_relay_uses(openhop, openhop_http, receiver,
                                                       monkeypatch):
    seen = []
    original = Relay.process

    def spy(self, rows, now, send):
        seen.extend(rows)
        return original(self, rows, now, send)

    monkeypatch.setattr(Relay, "process", spy)
    service = await relay_service(openhop, openhop_http, receiver)
    openhop_http.packets = [row(built("#bot", "a", "hi", TS), NOW - 1)]
    await service.poll()
    assert seen and all(set(r) == {"payload", "packet_hash", "timestamp", "is_duplicate", "hops"}
                        for r in seen)
    assert seen[0]["hops"] == 2  # the path's length; the path itself is gone


async def test_a_channel_without_its_webhook_is_a_problem(openhop, openhop_http):
    service = await connected(openhop, openhop_http)
    await reconfigure(service, openhop, openhop_http,
                      relay={"channels": [{"channel": "#bot", "target": "missing"}]})
    assert any(p.startswith("relay #bot: webhook missing") for p in service.problems)
    assert not service.relay.enabled


# ---------------------------------------------------------------------- the Relay unit


def test_dedupe_is_bounded_and_expires():
    relay = Relay()
    relay.configure([{"channel": "#bot", "target": "t"}], marker="#nobridge", blocked=[],
                    relay_links=False)
    payload = built("#bot", "a", "x", TS).hex()
    sent = []

    def send(*args):
        sent.append(args)
        return True

    rows = [{"payload": payload, "packet_hash": "h%d" % i, "timestamp": NOW,
             "is_duplicate": 0} for i in range(C.DEDUPE_MAX + 5)]
    relay._allow_sender = lambda key, now: True
    relay.process(rows, NOW, send)
    assert relay.seen_count == C.DEDUPE_MAX
    relay.process([], NOW + C.DEDUPE_TTL_S, send)
    assert relay.seen_count == 0


def test_sender_tracking_is_bounded():
    relay = Relay()
    for i in range(C.SENDERS_TRACKED_MAX + 10):
        assert relay._allow_sender("s%d" % i, NOW)
    assert len(relay._senders) == C.SENDERS_TRACKED_MAX


@pytest.mark.parametrize("dup", [1, True, None, "0", 0.0])
def test_only_is_duplicate_zero_or_false_is_relayed(dup):
    relay = Relay()
    relay.configure([{"channel": "#bot", "target": "t"}], marker="#nobridge", blocked=[],
                    relay_links=False)
    sent = []
    relay.process([{"payload": built("#bot", "a", "x", TS).hex(), "packet_hash": "h",
                    "timestamp": NOW, "is_duplicate": dup}], NOW,
                  lambda *a: sent.append(a) or True)
    assert sent == []
    relay.process([{"payload": built("#bot", "a", "x", TS).hex(), "packet_hash": "h2",
                    "timestamp": NOW, "is_duplicate": False}], NOW,
                  lambda *a: sent.append(a) or True)
    assert len(sent) == 1


async def test_relayed_text_is_never_logged_or_kept(openhop, openhop_http, receiver, caplog):
    import logging
    caplog.set_level(logging.DEBUG)
    service = await relay_service(openhop, openhop_http, receiver)
    secret_words = "unicorn-xylophone"
    openhop_http.packets = [row(built("#bot", "zed", secret_words, TS), NOW - 1)]
    await poll_and_deliver(service)
    assert secret_words in json.dumps(receiver.posts)
    assert secret_words not in caplog.text
    assert secret_words not in json.dumps(service.runtime_payload())
    assert secret_words not in repr(vars(service.relay))


async def test_a_relay_switched_on_starts_from_now(openhop, openhop_http, receiver):
    mono = Clock(1000.0)
    clock = Clock(NOW)
    service = await relay_service(openhop, openhop_http, receiver, clock=clock, mono=mono)
    await service.poll()
    await reconfigure(service, openhop, openhop_http, relay={"channels": []})
    clock.t += 3600
    await reconfigure(service, openhop, openhop_http,
                      relay={"channels": [{"channel": "#bot", "target": "ops"}]})
    openhop_http.packets = [row(built("#bot", "a", "old", TS + 100), NOW + 100)]
    await poll_and_deliver(service)
    assert receiver.posts == []




# ---------------------------------------------------------------------- hop count


@pytest.mark.parametrize("route, path, hops", [
    (1, '["AA", "BB", "CC"]', 3),
    (0, '["30AB"]', 1),                 # transport flood, 2-byte hashes
    (1, None, 0),                       # heard straight from the sender
    (1, "[]", 0),
    (1, ["AA", "BB"], 2),               # a list is accepted too
    (2, '["AA"]', None),                # direct-routed: the path isn't the hops taken
    (1, "not json", None),
    (1, '{"a": 1}', None),
    (1, "[1, 2]", None),
    (1, '["AA"]' * 200, None),          # too long to be a path
    (1, '[' + ", ".join(['"AA"'] * 65) + ']', None),
    (True, '["AA"]', None),             # a bool is not a route
    (1.0, '["AA"]', None),
    ([1], '["AA"]', None),
    (1, "NaN", None),
    (1, '[["AA"]]', None),
    (1, "[" * 578, None),               # deep nesting, within the length cap
    (1, b'["AA"]', None),
])
def test_hop_count(route, path, hops):
    from meshbridge.relay import hop_count
    assert hop_count({"route": route, "original_path": path}) == hops


def test_hop_count_without_the_path_key_is_unknown():
    from meshbridge.relay import hop_count
    assert hop_count({"route": 1}) is None


async def test_hops_on_discord_footer_and_generic_field(openhop, openhop_http, receiver):
    service = await relay_service(openhop, openhop_http, receiver, fmt="discord",
                                  channels=("#bot",))
    openhop_http.packets = [
        row(built("#bot", "a", "one", TS), NOW - 3, original_path=None),
        row(built("#bot", "b", "two", TS), NOW - 2, original_path='["AA"]'),
        row(built("#bot", "c", "three", TS), NOW - 1, route=2),
    ]
    await poll_and_deliver(service)
    footers = [p["json"]["embeds"][0]["footer"]["text"] for p in receiver.posts]
    assert footers == ["\U0001F4E1 #bot \u00B7 direct \u00B7 Mesh Bridge",
                       "\U0001F4E1 #bot \u00B7 1 hop \u00B7 Mesh Bridge",
                       "\U0001F4E1 #bot \u00B7 Mesh Bridge"]


async def test_generic_gets_hops_and_the_line_is_unchanged(openhop, openhop_http, receiver):
    service = await relay_service(openhop, openhop_http, receiver)
    openhop_http.packets = [row(built("#bot", "a", "x", TS), NOW - 2, route=2),
                            row(built("#bot", "b", "y", TS), NOW - 1,
                                original_path='["AA", "BB", "CC", "DD"]')]
    await poll_and_deliver(service)
    assert [(p["json"]["text"], p["json"]["hops"]) for p in receiver.posts] == [
        ("[#bot] a: x", None), ("[#bot] b: y", 4)]
