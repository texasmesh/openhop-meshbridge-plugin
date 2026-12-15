"""Mesh events (B9): new nodes, silence, collisions, through the service and the fakes."""

import json

from meshbridge import constants as C
from meshbridge import look
from meshbridge.events import Events

from helpers import NOW, Clock, add_hook, advert, connected, deliver, pk, reconfigure

HOUR = 3600.0


async def events_service(openhop, openhop_http, receiver, *, events=None, watchlist=(),
                         clock=None, mono=None, fmt="generic", **config):
    clock, mono = clock or Clock(NOW), mono or Clock(1000.0)
    service = await connected(openhop, openhop_http, clock=clock, mono=mono)
    await add_hook(service, "ops", receiver.url(), fmt)
    await reconfigure(service, openhop, openhop_http, event_target="ops",
                      events={"new_node": True, "silence": True, "collision": True,
                              **(events or {})},
                      watchlist=list(watchlist), **config)
    assert service.problems == []
    return service, clock, mono


async def tick(service, clock, mono, seconds):
    clock.t += seconds
    mono.t += seconds
    await service.poll()
    await deliver(service)


def posted(receiver):
    return [p["json"]["text"] for p in receiver.posts]


async def test_new_nodes_are_batched_20_then_more(openhop, openhop_http, receiver):
    openhop_http.adverts = {"Repeater": [advert(pk("aa", "1"), first_ago=5 * 86400)]}
    service, clock, mono = await events_service(openhop, openhop_http, receiver)
    await service.poll()
    await deliver(service)
    assert receiver.posts == []  # the first fetch is the baseline
    openhop_http.adverts["Chat Node"] = [
        advert("%064x" % (i + 1), "Chat Node", name="n%02d" % i, ago=10, first_ago=60 - i,
               now=clock.t + C.ADVERTS_EVERY_S) for i in range(25)]
    await tick(service, clock, mono, C.ADVERTS_EVERY_S)
    (text,) = posted(receiver)
    lines = text.split("\n")
    assert lines[0] == "New nodes heard (25):"
    assert lines[1] == "- n00 (Chat Node, 00000000)"
    assert len(lines) == 1 + C.BATCH_MAX + 1 and lines[-1] == "+5 more"
    # another node within 5 minutes waits for the next batch
    openhop_http.adverts["Sensor"] = [advert(pk("cc", "3"), "Sensor", name="late", ago=5,
                                             first_ago=5, now=clock.t + C.ADVERTS_EVERY_S)]
    await tick(service, clock, mono, C.ADVERTS_EVERY_S)
    assert len(receiver.posts) == 1
    assert service.runtime_payload()["events"]["pending_new"] == 1
    await tick(service, clock, mono, C.BATCH_EVERY_S)
    assert posted(receiver)[-1] == "New nodes heard (1):\n- late (Sensor, cc333333)"
    assert service.runtime_payload()["events"]["last_batch_at"] == clock.t


async def test_node_names_are_cleaned_and_defanged(openhop, openhop_http, receiver):
    service, clock, mono = await events_service(openhop, openhop_http, receiver)
    await service.poll()
    openhop_http.adverts = {"Repeater": [advert(pk("ab", "1"), name="evil‮\nhttps://x.io",
                                                ago=1, first_ago=1, now=clock.t + 200)]}
    await tick(service, clock, mono, 200)
    assert posted(receiver) == ["New nodes heard (1):\n- evilhttps[:]//x.io (Repeater, ab111111)"]


async def test_silence_only_for_the_watchlist_once_per_episode(openhop, openhop_http, receiver):
    watched, other = pk("ab", "1"), pk("cd", "2")
    openhop_http.adverts = {"Repeater": [advert(watched, name="hill", ago=7 * HOUR),
                                         advert(other, name="valley", ago=30 * HOUR)]}
    service, clock, mono = await events_service(openhop, openhop_http, receiver,
                                                watchlist=[watched], silence_hours=6)
    await service.poll()
    await deliver(service)
    assert posted(receiver) == ["Silent: hill (ab111111) not heard for 7 h"]
    assert service.runtime_payload()["events"]["silent"] == [
        {"pubkey": watched, "name": "hill", "last_seen": NOW - 7 * HOUR}]
    await tick(service, clock, mono, C.ADVERTS_EVERY_S)
    assert len(receiver.posts) == 1  # still the same episode
    openhop_http.adverts = {"Repeater": [advert(watched, name="hill", ago=0, first_ago=9 * HOUR,
                                                now=clock.t + 200)]}
    await tick(service, clock, mono, 200)
    assert service.runtime_payload()["events"]["silent"] == []
    clock.t += 7 * HOUR
    await tick(service, clock, mono, 200)  # silent again: a new episode
    assert posted(receiver)[-1].startswith("Silent: hill (ab111111) not heard for 7 h")
    assert len(receiver.posts) == 2


async def test_a_watched_node_never_heard_is_silent(openhop, openhop_http, receiver):
    watched = pk("ef", "9")
    service, clock, mono = await events_service(openhop, openhop_http, receiver,
                                                watchlist=[watched])
    await service.poll()
    await deliver(service)
    assert posted(receiver) == ["Silent: (unknown) (ef999999) not heard in 30 days"]


async def test_new_collision_groups_are_batched(openhop, openhop_http, receiver):
    openhop_http.adverts = {"Repeater": [advert(pk("ab", "1"), name="one"),
                                         advert(pk("cd", "1"), name="two")]}
    service, clock, mono = await events_service(openhop, openhop_http, receiver,
                                                events={"new_node": False})
    await service.poll()
    openhop_http.adverts["Repeater"].append(advert(pk("ab12", "3"), name="three",
                                                   now=clock.t + 200))
    openhop_http.adverts["Chat Node"] = [advert(pk("cd", "7"), "Chat Node")]  # not a repeater
    await tick(service, clock, mono, 200)
    assert posted(receiver) == [
        "New hop-hash collisions (1):\n- 1-byte prefix ab: three (ab123333), one (ab111111)"]
    assert service.runtime_payload()["events"]["collisions_known"] == 1
    await tick(service, clock, mono, C.BATCH_EVERY_S)
    assert len(receiver.posts) == 1  # known now


async def test_event_state_survives_a_restart(openhop, openhop_http, receiver):
    watched = pk("ab", "1")
    openhop_http.adverts = {"Repeater": [advert(watched, ago=7 * HOUR), advert(pk("ab", "2"))]}
    service, clock, mono = await events_service(openhop, openhop_http, receiver,
                                                watchlist=[watched])
    await service.poll()
    await deliver(service)
    assert len(receiver.posts) == 1
    saved = json.loads((openhop.data / C.EVENTS_STATE_FILE).read_text())
    assert saved["silent"] == [watched] and saved["collisions"] == ["1:ab"]
    assert set(saved) == {"new_since", "collisions", "silent"}  # pubkeys and times only

    # A restart: nothing is announced again, and a node first heard while down is.
    openhop_http.adverts["Chat Node"] = [advert(pk("ee", "5"), "Chat Node", name="newbie",
                                                ago=60, first_ago=60)]
    again, clock2, mono2 = await events_service(openhop, openhop_http, receiver,
                                                watchlist=[watched])
    await again.poll()
    await deliver(again)
    assert posted(receiver)[1:] == ["New nodes heard (1):\n- newbie (Chat Node, ee555555)"]


async def test_events_without_a_target_are_a_problem_and_fetch_nothing(openhop, openhop_http):
    service = await connected(openhop, openhop_http)
    await reconfigure(service, openhop, openhop_http, events={"new_node": True})
    assert any("event_target is not set" in p for p in service.problems)
    await service.poll()
    assert C.ADVERTS_PATH not in openhop_http.paths()


async def test_adverts_are_fetched_every_two_minutes_not_every_poll(openhop, openhop_http,
                                                                    receiver):
    service, clock, mono = await events_service(openhop, openhop_http, receiver)
    await service.poll()
    first = openhop_http.paths().count(C.ADVERTS_PATH)
    assert first == len(C.CONTACT_TYPES)
    await tick(service, clock, mono, 15)
    assert openhop_http.paths().count(C.ADVERTS_PATH) == first
    await tick(service, clock, mono, C.ADVERTS_EVERY_S)
    assert openhop_http.paths().count(C.ADVERTS_PATH) == 2 * first
    queries = [r["query"] for r in openhop_http.requests if r["path"] == C.ADVERTS_PATH]
    assert all(q["hours"] == [str(C.ADVERTS_HOURS)] for q in queries)


def test_malformed_state_is_ignored():
    events = Events()
    for bad in (None, [], {"new_since": "x", "collisions": [1], "silent": ["short"]},
                {"new_since": float("nan")}):
        events.load_state(bad)
    assert events.state() == {"new_since": None, "collisions": [], "silent": []}


# ---------------------------------------------------------------------- on Discord


async def test_new_nodes_on_discord_are_an_embed_with_a_field_each(openhop, openhop_http,
                                                                   receiver):
    service, clock, mono = await events_service(openhop, openhop_http, receiver, fmt="discord")
    await service.poll()
    openhop_http.adverts = {"Chat Node": [
        advert("%064x" % (i + 1), "Chat Node", name="n_%02d" % i, ago=10, first_ago=60 - i,
               now=clock.t + 200) for i in range(22)]}
    await tick(service, clock, mono, 200)
    body = receiver.posts[0]["json"]
    assert "content" not in body and body["allowed_mentions"] == {"parse": []}
    (embed,) = body["embeds"]
    assert embed["title"] == "\U0001F195 New nodes heard \\(22\\)"  # shown as "(22)"
    assert embed["color"] == look.EVENT_STYLE["new_node"][3]
    assert len(embed["fields"]) == C.BATCH_MAX
    assert embed["fields"][0] == {"name": "n\\_00", "value": "Chat Node \u00B7 00000000",
                                  "inline": True}
    assert embed["footer"] == {"text": "Mesh Bridge \u00B7 +2 more not shown"}


async def test_silence_and_collisions_on_discord(openhop, openhop_http, receiver):
    watched = pk("ab", "1")
    openhop_http.adverts = {"Repeater": [advert(watched, name="hill", ago=7 * HOUR),
                                         advert(pk("cd", "1"), name="two")]}
    service, clock, mono = await events_service(openhop, openhop_http, receiver, fmt="discord",
                                                watchlist=[watched], silence_hours=6,
                                                events={"new_node": False})
    await service.poll()
    await deliver(service)
    (silence,) = receiver.posts[0]["json"]["embeds"]
    assert silence == {"title": "\U0001F507 Repeater gone quiet",
                       "color": look.EVENT_STYLE["silence"][3],
                       "footer": {"text": "Mesh Bridge"},
                       "fields": [{"name": "hill", "value": "ab111111 \u00B7 not heard for 7 h",
                                   "inline": False}]}
    openhop_http.adverts["Repeater"].append(advert(pk("cd12", "3"), name="three",
                                                   now=clock.t + 200))
    await tick(service, clock, mono, 200)
    (collision,) = receiver.posts[-1]["json"]["embeds"]
    assert collision["title"] == "\u26A0\uFE0F New hop\\-hash collision"
    assert collision["fields"] == [{"name": "1\\-byte prefix cd",
                                    "value": "three \\(cd123333\\), two \\(cd111111\\)",
                                    "inline": False}]
