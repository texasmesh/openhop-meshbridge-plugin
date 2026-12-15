"""Webhook budgets and retries through the service (B7, B10)."""

from meshbridge._vendor.meshkit import webhook as meshkit_webhook

from grouptext import built, row
from helpers import NOW, add_hook, cmd, connected, deliver, reconfigure

TS = int(NOW)


async def _service(openhop, openhop_http, receiver):
    service = await connected(openhop, openhop_http)
    await add_hook(service, "ops", receiver.url())
    await reconfigure(service, openhop, openhop_http, event_target="ops",
                      relay={"channels": [{"channel": "#bot", "target": "ops"}]})
    return service


async def test_b7_a_relay_flood_never_blocks_events(openhop, openhop_http, receiver):
    service = await _service(openhop, openhop_http, receiver)
    # 7 senders x 5 messages (B8 allows 5 each): 35 relayable, the relay budget is 30.
    openhop_http.packets = [row(built("#bot", "s%d" % (i % 7), "m%d" % i, TS), NOW - 10 + i * 0.2)
                            for i in range(35)]
    await service.poll()
    assert (await cmd(service, "test_webhook", {"name": "ops"}))["ok"]  # events still go
    await deliver(service)
    texts = [p["json"]["text"] for p in receiver.posts]
    assert len([t for t in texts if t.startswith("[#bot]")]) == 30
    assert texts.count("Mesh Bridge test") == 1
    notices = [t for t in texts if "paused" in t]
    assert notices == ["Mesh Bridge: Relay paused for this hour, 1 dropped"]  # once per hour
    hook = service.runtime_payload()["webhooks"][0]
    assert hook["relay"] == {"sent": 30, "dropped": 5}
    assert hook["event"] == {"sent": 1, "dropped": 0}
    assert service.runtime_payload()["relay"]["channels"][0]["relayed"] == 30


async def test_b7_events_have_their_own_cap_of_10(openhop, openhop_http, receiver):
    service = await _service(openhop, openhop_http, receiver)
    results = [await cmd(service, "test_webhook", {"name": "ops"}) for _ in range(12)]
    assert [r["ok"] for r in results] == [True] * 10 + [False] * 2
    assert results[-1]["error"] == "webhook hourly cap"
    await deliver(service)
    assert service.runtime_payload()["webhooks"][0]["event"] == {"sent": 10, "dropped": 2}


async def test_b10_429_is_retried_once_after_retry_after(openhop, openhop_http, receiver,
                                                         monkeypatch):
    waits = []

    async def fake_sleep(delay):
        waits.append(delay)

    monkeypatch.setattr(meshkit_webhook, "_sleep", fake_sleep)
    service = await _service(openhop, openhop_http, receiver)
    receiver.responses = [(429, {"Retry-After": "2"}), (204, {}),          # retried: ok
                          (429, {"Retry-After": "3"}), (429, {"Retry-After": "3"}),  # fails
                          (429, {"Retry-After": "120"})]                    # not retried
    for _ in range(3):
        await cmd(service, "test_webhook", {"name": "ops"})
        await deliver(service)
    assert waits == [2.0, 3.0]
    assert [p["status"] for p in receiver.posts] == [429, 204, 429, 429, 429]
    hook = service.runtime_payload()["webhooks"][0]
    assert hook["event"] == {"sent": 1, "dropped": 2}
    assert hook["last_error"] == "HTTP 429" and hook["last_error_at"] == NOW
