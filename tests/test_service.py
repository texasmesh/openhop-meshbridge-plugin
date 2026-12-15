import asyncio
import json
import logging
import os
import stat
import time

import pytest

from meshbridge import constants as C
from meshbridge.manager import PluginManager, manager_socket
from meshbridge.service import Service, default_config, parse_config
from meshbridge._vendor.meshkit.token import TokenStore

from fake_paho import FakeBroker
from helpers import (
    NOW, PASSWORD, TOKEN, TOKEN_ID, Clock, add_hook, closed_port_url, cmd, cmd_id,
    connected, make, run_cmd, runtime, write_config,
)


# ---------------------------------------------------------------------- config


async def test_defaults_without_config(openhop):
    service = make(openhop)
    await service.reload_config()
    assert service.problems == []
    for key, value in default_config().items():
        assert service.cfg[key] == value
    rt = runtime(openhop)
    assert set(rt) == {"version", "updated_at", "problems", "manager", "connection",
                       "webhooks", "relay", "events", "mqtt", "mailbox"}
    assert rt["connection"] == {"state": "disconnected", "token_id": None, "error": None,
                                "last_poll": None, "next_poll": None,
                                "token_in_config": False, "secret_in_config": False}
    assert rt["relay"] == {"channels": [], "gap": False}
    assert rt["events"] == {"pending_new": 0, "last_batch_at": None, "silent": [],
                            "collisions_known": 0}
    assert rt["mqtt"] == {"state": "off", "error": None, "last_publish": None}


def test_config_default_json_and_manifest_match_the_contract():
    from pathlib import Path
    root = Path(__file__).parents[1]
    on_disk = json.loads((root / "config.default.json").read_text())
    manifest = json.loads((root / "openhop-plugin.json").read_text())
    assert on_disk == default_config() == manifest["config"]["defaults"]
    assert parse_config(json.dumps(on_disk))[1] == []


@pytest.mark.parametrize("config, problem", [
    ({"openhop_url": "http://10.0.0.1:8000"}, "openhop_url"),
    ({"poll_seconds": 9}, "poll_seconds"),
    ({"poll_seconds": 121}, "poll_seconds"),
    ({"poll_seconds": True}, "poll_seconds"),
    ({"silence_hours": 0}, "silence_hours"),
    ({"silence_hours": 169}, "silence_hours"),
    ({"event_target": "bad/name"}, "event_target"),
    ({"events": {"new_node": "yes"}}, "events.new_node"),
    ({"watchlist": ["zz" * 32]}, "watchlist"),
    ({"watchlist": ["ab" * 32 if i == 0 else "%064x" % i for i in range(51)]}, "watchlist"),
    ({"relay": {"channels": [{"channel": "public", "target": "x"}]}}, "relay.channels"),
    ({"relay": {"channels": [{"channel": "#Public!", "target": "x"}]}}, "relay.channels"),
    ({"relay": {"channels": [{"channel": "#ok", "target": "x", "key": "00" * 16}]}},
     "relay.channels"),
    ({"relay": {"channels": [{"channel": "#c%d" % i, "target": "x"} for i in range(21)]}},
     "relay.channels"),
    ({"relay": {"blocked_senders": ["x" * 33]}}, "relay.blocked_senders"),
    ({"relay": {"blocked_senders": ["b%d" % i for i in range(201)]}}, "relay.blocked_senders"),
    ({"relay": {"relay_links": 1}}, "relay.relay_links"),
    ({"relay": {"nobridge_marker": ""}}, "relay.nobridge_marker"),
    ({"mqtt": {"port": 0}}, "mqtt.port"),
    ({"mqtt": {"port": 65536}}, "mqtt.port"),
    ({"mqtt": {"host": "http://broker"}}, "mqtt.host"),
    ({"mqtt": {"ca_file": "relative.pem"}}, "mqtt.ca_file"),
    ({"mqtt": {"base_topic": "a/+/b"}}, "mqtt.base_topic"),
    ({"mqtt": {"discovery_prefix": "#"}}, "mqtt.discovery_prefix"),
    ({"mqtt": {"sensors_every_s": 5}}, "mqtt.sensors_every_s"),
    ({"mqtt": {"enabled": True, "host": "broker.example.com", "tls": False}}, "mqtt: plain"),
    ({"mqtt": {"enabled": True}}, "mqtt is enabled but has no host"),
])
def test_bad_config_values_fall_back_with_a_problem(config, problem):
    cfg, problems, _, _ = parse_config(json.dumps(config))
    assert [p for p in problems if p.startswith(problem)], problems
    assert cfg["mqtt_settings"] is None


def test_bad_values_are_never_echoed():
    secret = "https://discord.com/api/webhooks/1/SECRETSECRET"
    _, problems, _, secret_in = parse_config(json.dumps({
        "openhop_url": secret, "event_target": secret, "watchlist": [secret],
        "relay": {"channels": [{"channel": secret, "target": "x"}]},
        "mqtt": {"host": secret, "username": secret + "\n"}}))
    assert problems and secret_in
    assert not any("SECRET" in p for p in problems)


@pytest.mark.parametrize("host, ok", [
    ("127.0.0.1", True), ("::1", True), ("10.1.2.3", True), ("172.20.0.5", True),
    ("192.168.1.10", True), ("fd12:3456::1", True), ("broker.local", True),
    ("localhost", True), ("8.8.8.8", False), ("172.32.0.1", False),
    ("broker.example.com", False), ("100.64.0.1", False), ("169.254.1.1", False),
])
def test_plain_mqtt_only_to_private_hosts(host, ok):
    cfg, problems, _, _ = parse_config(json.dumps(
        {"mqtt": {"enabled": True, "host": host, "tls": False, "port": 1883}}))
    assert (cfg["mqtt_settings"] is not None) is ok, problems


def test_tls_mqtt_goes_anywhere_and_is_the_default():
    cfg, problems, _, _ = parse_config(json.dumps(
        {"mqtt": {"enabled": True, "host": "broker.example.com"}}))
    assert problems == []
    assert cfg["mqtt_settings"]["tls"] is True and cfg["mqtt_settings"]["port"] == 8883


async def test_invalid_json_is_a_problem(openhop):
    (openhop.data / "config.json").write_text("{nope https://hooks.slack.com/services/X")
    service = make(openhop)
    await service.reload_config()
    assert any("not valid JSON" in p for p in service.problems)
    assert runtime(openhop)["connection"]["secret_in_config"] is True


@pytest.mark.parametrize("config, flagged", [
    ({"note": "https://hooks.slack.com/services/T0/B0/xyz"}, True),
    ({"x": {"y": ["see https://discord.com/api/webhooks/1/abc"]}}, True),
    ({"x": "https://DISCORDAPP.com/api/webhooks/1/abc"}, True),
    ({"mqtt": {"password": "hunter2"}}, True),
    ({"mqtt_passwd": "x"}, True),
    ({"client_secret": "x"}, True),
    ({"mqtt": {"password": ""}}, False),
    ({"note": "https://example.com/hook"}, False),
    ({"mqtt": {"username": "pass"}}, False),
])
async def test_secret_in_config_is_flagged(openhop, config, flagged):
    write_config(openhop, **config)
    service = make(openhop)
    await service.reload_config()
    assert runtime(openhop)["connection"]["secret_in_config"] is flagged


async def test_token_in_config_is_reported(openhop):
    write_config(openhop, note=TOKEN)
    service = make(openhop)
    await service.reload_config()
    assert runtime(openhop)["connection"]["token_in_config"] is True


# ---------------------------------------------------------------------- mailbox


async def test_ping_through_the_config_file(openhop):
    cid = cmd_id()
    write_config(openhop, _cmd={"id": cid, "action": "ping", "args": {}})
    service = make(openhop)
    await service.reload_config()
    assert runtime(openhop)["mailbox"]["results"][cid] == {
        "ok": True, "result": {"pong": True, "pings": 1}}


async def test_cmd_without_a_valid_id_is_a_problem(openhop):
    write_config(openhop, _cmd={"id": "nope", "action": "ping"})
    service = make(openhop)
    await service.reload_config()
    assert any(p.startswith("_cmd ignored") for p in service.problems)
    assert service.results == {}


async def test_each_id_runs_once_and_survives_a_restart(openhop):
    command = {"id": cmd_id(), "action": "ping"}
    first = make(openhop)
    assert (await first.handle_command(command))["ok"] is True
    assert await first.handle_command(command) is None
    second = make(openhop)
    assert await second.handle_command(command) is None
    assert second.pings == 0


async def test_expired_and_future_ids_are_recorded_as_expired(openhop):
    service = make(openhop)
    for offset in (-C.CMD_MAX_AGE_S - 1, C.CMD_MAX_FUTURE_S + 1):
        command = {"id": cmd_id(offset), "action": "ping"}
        assert await service.handle_command(command) == {"ok": False, "error": "expired"}
    assert service.pings == 0


@pytest.mark.parametrize("extra, error", [
    ({"args": {"loud": True}}, "unknown args: loud"),
    ({"args": [1]}, "args must be an object"),
    ({"colour": "red"}, "unknown keys: colour"),
    ({"action": "reboot"}, "unknown action"),
    ({"action": "set_webhook", "args": {"name": "a", "url": "x", "format": "generic",
                                        "username": "evil"}}, "unknown args: username"),
])
async def test_strict_command_schema(openhop, extra, error):
    service = make(openhop)
    command = {"id": cmd_id(), "action": "ping", **extra}
    assert await service.handle_command(command) == {"ok": False, "error": error}


async def test_mailbox_results_are_trimmed_by_size_and_age(tmp_path):
    now = Clock(1_800_000_000.0)
    svc = Service(tmp_path, clock=now)
    big = {"ok": True, "result": {"blob": "x" * 200_000}}
    for i in range(5):
        cid = "c-%d-big%d" % (int(now.t * 1000), i)
        svc.results[cid] = big
        svc._result_at[cid] = now.t
    svc._trim_results(now.t)
    assert len(json.dumps(svc.results)) <= C.MAILBOX_RESULTS_MAX_BYTES
    assert len(svc.results) == 2
    now.t += C.MAILBOX_RESULT_TTL_S + 1
    svc._trim_results(now.t)
    assert svc.results == {}


async def test_mailbox_keeps_the_last_200_ids_and_50_results(openhop):
    service = make(openhop)
    for n in range(C.MAILBOX_PROCESSED_KEPT + 5):
        await service.handle_command({"id": cmd_id(suffix="x%d" % n), "action": "ping"})
    saved = json.loads((openhop.data / "mailbox.json").read_text())
    assert len(saved["processed"]) == C.MAILBOX_PROCESSED_KEPT
    assert len(saved["results"]) == C.MAILBOX_RESULTS_KEPT


# ---------------------------------------------------------------------- token lifecycle


async def test_connect_tests_the_token_then_stores_it(openhop, openhop_http):
    write_config(openhop, openhop_url=openhop_http.url)
    service = make(openhop)
    await service.reload_config()
    result = await run_cmd(service, "connect", {"token": TOKEN, "token_id": TOKEN_ID})
    assert result == {"ok": True, "result": {"connected": True, "token_id": TOKEN_ID}}
    assert openhop_http.paths() == ["/api/stats"]
    headers = openhop_http.requests[0]["headers"]
    assert headers["x-api-key"] == TOKEN and "authorization" not in headers
    record = TokenStore(openhop.data).load()
    assert (record["token"], record["token_id"]) == (TOKEN, TOKEN_ID)
    assert stat.S_IMODE(os.stat(openhop.data / "openhop_token").st_mode) == 0o600
    assert runtime(openhop)["connection"]["state"] == "connected"
    assert service._poll_requested


@pytest.mark.parametrize("args, error", [
    ({"token": "short", "token_id": 1}, "token must be"),
    ({"token": TOKEN + "!", "token_id": 1}, "token must be"),
    ({"token_id": 1}, "token must be"),
    ({"token": TOKEN, "token_id": 0}, "token_id must be"),
    ({"token": TOKEN, "token_id": True}, "token_id must be"),
])
async def test_connect_rejects_bad_args_without_calling_openhop(openhop, openhop_http, args,
                                                                error):
    write_config(openhop, openhop_url=openhop_http.url)
    service = make(openhop)
    await service.reload_config()
    result = await run_cmd(service, "connect", args)
    assert result["ok"] is False and result["error"].startswith(error)
    assert openhop_http.requests == []


async def test_connect_failing_stores_nothing(openhop, openhop_http):
    write_config(openhop, openhop_url=openhop_http.url)
    service = make(openhop)
    await service.reload_config()
    openhop_http.status = 401
    result = await run_cmd(service, "connect", {"token": TOKEN, "token_id": 1}, suffix="a")
    assert result == {"ok": False, "error": "openHop rejected the token (HTTP 401)"}
    write_config(openhop, openhop_url=closed_port_url())
    await service.reload_config()
    result = await run_cmd(service, "connect", {"token": TOKEN, "token_id": 1}, suffix="b")
    assert result == {"ok": False, "error": "could not reach openHop: connection failed"}
    assert not (openhop.data / "openhop_token").exists()
    assert runtime(openhop)["connection"]["state"] == "disconnected"


async def test_disconnect_deletes_the_token_and_stops_polling(openhop, openhop_http):
    service = await connected(openhop, openhop_http)
    await service.poll()
    assert runtime(openhop)["connection"]["state"] == "connected"
    assert (await cmd(service, "disconnect")) == {"ok": True, "result": {"disconnected": True}}
    assert not (openhop.data / "openhop_token").exists()
    before = len(openhop_http.requests)
    await service.poll()
    assert len(openhop_http.requests) == before
    assert service._next_due is None


async def test_a_poll_in_flight_does_not_undo_a_disconnect(openhop, openhop_http):
    service = await connected(openhop, openhop_http)
    openhop_http.hang["/api/stats"] = 10
    openhop_http.status = 401
    task = asyncio.create_task(service.poll())
    while not openhop_http.requests:
        await asyncio.sleep(0.01)
    assert (await cmd(service, "disconnect"))["ok"]
    openhop_http.release.set()
    await asyncio.wait_for(task, 5)
    assert service.connection["state"] == "disconnected"


async def test_a_stored_token_is_picked_up_at_start(openhop):
    TokenStore(openhop.data).save(TOKEN, TOKEN_ID)
    service = make(openhop)
    assert service.connection["state"] == "connected"
    assert service._poll_requested


async def test_an_unsafe_token_file_is_a_problem_and_not_used(openhop):
    TokenStore(openhop.data).save(TOKEN, TOKEN_ID)
    os.chmod(openhop.data / "openhop_token", 0o644)
    service = make(openhop)
    assert service.connection["state"] == "disconnected"
    assert any("wider than 0600" in p for p in service.problems)


async def test_a_401_sets_rejected_and_an_outage_unreachable(openhop, openhop_http):
    mono = Clock(1000.0)
    service = await connected(openhop, openhop_http, mono=mono)
    await service.poll()
    assert service.connection["state"] == "connected"
    openhop_http.status = 401
    await service.poll()  # nothing to fetch: the token is checked every ADVERTS_EVERY_S
    assert service.connection["state"] == "connected"
    mono.t += C.ADVERTS_EVERY_S
    await service.poll()
    conn = runtime(openhop)["connection"]
    assert (conn["state"], conn["error"]) == ("rejected", "openHop rejected the token (HTTP 401)")
    assert (openhop.data / "openhop_token").exists()  # kept: Reconnect replaces it
    service.cfg["openhop_url"] = closed_port_url()
    mono.t += C.ADVERTS_EVERY_S
    await service.poll()
    assert service.connection["state"] == "unreachable"
    assert service._next_due - mono.t == C.UNREACHABLE_BACKOFF_S
    mono.t += C.ADVERTS_EVERY_S
    await service.poll()
    assert service._next_due - mono.t == 2 * C.UNREACHABLE_BACKOFF_S


async def test_refresh_is_rate_limited(openhop, openhop_http):
    mono = Clock(1000.0)
    service = await connected(openhop, openhop_http, mono=mono)
    await service.poll()
    assert (await cmd(service, "refresh"))["result"] == {"polled": False, "reason": "too soon"}
    mono.t += C.REFRESH_MIN_S
    assert (await cmd(service, "refresh"))["result"] == {"polled": True}


async def test_only_allowlisted_paths_are_ever_requested(openhop, openhop_http):
    """B19: the token's allowlist is exactly stats, adverts and filtered_packets."""
    from meshbridge.service import _client
    assert C.ALLOWED_GET_PATHS == ("/api/stats", "/api/adverts_by_contact_type",
                                   "/api/filtered_packets")
    client = _client(openhop_http.url, TOKEN)
    assert client.allowed_paths == frozenset(C.ALLOWED_GET_PATHS)
    from meshbridge._vendor.meshkit.openhop import OpenHopError
    with pytest.raises(OpenHopError):
        client.get("/api/auth/tokens")
    with pytest.raises(OpenHopError):
        client.get("/api/packets")


# ---------------------------------------------------------------------- manager, heartbeat


async def test_manager_state_is_lowercased(openhop):
    service = make(openhop)
    await service._check_manager()
    info = service.runtime_payload()["manager"]
    assert (info["reachable"], info["state"]) == (True, "running")
    assert openhop.requests[-1]["plugin_id"] == C.PLUGIN_ID


def test_manager_socket_follows_openhops_layout(openhop, monkeypatch):
    monkeypatch.delenv("OPENHOP_PLUGIN_SOCKET", raising=False)
    assert manager_socket(openhop.data) == openhop.socket_path


async def _heartbeats(openhop, n=4, timeout=3.0) -> set:
    rt_path = openhop.data / "runtime.json"
    seen = set()
    deadline = time.monotonic() + timeout
    while len(seen) < n and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
        if rt_path.exists():
            seen.add(json.loads(rt_path.read_text())["updated_at"])
    return seen


async def test_heartbeat_continues_while_openhop_hangs(openhop, openhop_http, monkeypatch):
    monkeypatch.setattr(C, "RUNTIME_HEARTBEAT_S", 0.05)
    openhop_http.hang["/api/stats"] = 30
    write_config(openhop, openhop_url=openhop_http.url)
    TokenStore(openhop.data).save(TOKEN, TOKEN_ID)
    service = Service(openhop.data, manager=PluginManager(openhop.socket_path))
    task = asyncio.create_task(service.run())
    assert len(await _heartbeats(openhop)) >= 4, "runtime.json stopped being rewritten"
    assert "/api/stats" in openhop_http.paths()
    started = time.monotonic()
    service.stop()
    await asyncio.wait_for(task, 2)
    assert time.monotonic() - started < 1
    openhop_http.release.set()


async def test_heartbeat_continues_while_the_manager_hangs(openhop, monkeypatch):
    monkeypatch.setattr(C, "RUNTIME_HEARTBEAT_S", 0.05)
    openhop.delay["status"] = 30
    service = Service(openhop.data, manager=PluginManager(openhop.socket_path))
    task = asyncio.create_task(service.run())
    assert len(await _heartbeats(openhop)) >= 4
    service.stop()
    await asyncio.wait_for(task, 2)
    openhop.stop()


async def test_heartbeat_continues_while_the_broker_hangs(openhop, monkeypatch):
    """The MQTT client lives in its own thread: a connect that never returns blocks
    nothing, and neither do test_mqtt's probes (they run in a worker thread)."""
    monkeypatch.setattr(C, "RUNTIME_HEARTBEAT_S", 0.05)
    broker = FakeBroker()
    broker.connect_hang.clear()  # connect() blocks until the test ends
    write_config(openhop, mqtt={"enabled": True, "host": "broker.example.com"})
    service = Service(openhop.data, manager=PluginManager(openhop.socket_path),
                      mqtt_factory=broker.factory)
    task = asyncio.create_task(service.run())
    assert len(await _heartbeats(openhop)) >= 4
    assert runtime(openhop)["mqtt"]["state"] == "connecting"
    started = time.monotonic()
    service.stop()
    await asyncio.wait_for(task, 2)
    assert time.monotonic() - started < 1
    broker.connect_hang.set()


# ---------------------------------------------------------------------- secrets via _cmd


async def test_set_webhook_stores_it_in_secrets_only(openhop, receiver):
    service = make(openhop)
    await service.reload_config()
    url = receiver.url()
    result = await cmd(service, "set_webhook", {"name": "Ops room", "url": url,
                                                "format": "generic"})
    assert result == {"ok": True, "result": {"name": "Ops room", "host": "127.0.0.1",
                                             "last4": url[-4:]}}
    path = openhop.data / C.SECRETS_FILE
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(openhop.data).st_mode) == 0o700
    assert json.loads(path.read_text()) == {
        "webhooks": {"Ops room": {"url": url, "format": "generic"}}, "mqtt_password": None}
    hooks = runtime(openhop)["webhooks"]
    assert hooks == [{"name": "Ops room", "host": "127.0.0.1", "format": "generic",
                      "last4": url[-4:], "relay": {"sent": 0, "dropped": 0},
                      "event": {"sent": 0, "dropped": 0}, "last_ok": None,
                      "last_error": None, "last_error_at": None}]
    # A fresh service (a restart) reads it back.
    assert make(openhop).secrets["webhooks"]["Ops room"]["url"] == url


@pytest.mark.parametrize("args, error", [
    ({"name": "", "url": "https://example.com/x", "format": "generic"}, "name must be"),
    ({"name": "a/b", "url": "https://example.com/x", "format": "generic"}, "name must be"),
    ({"name": "x" * 33, "url": "https://example.com/x", "format": "generic"}, "name must be"),
    ({"name": "a", "url": "https://example.com/x", "format": "teams"}, "format must be"),
    ({"name": "a", "url": "http://example.com/x", "format": "generic"}, "url must be"),
    ({"name": "a", "url": "https://u:p@example.com/x", "format": "generic"}, "url must be"),
    # B6: the format must match its host
    ({"name": "a", "url": "https://example.com/api/webhooks/1/x", "format": "discord"},
     "url must be https://discord.com"),
    ({"name": "a", "url": "https://discord.com/other/1/x", "format": "discord"},
     "url must be https://discord.com"),
    ({"name": "a", "url": "https://discord.com.evil.io/api/webhooks/1/x", "format": "discord"},
     "url must be https://discord.com"),
    ({"name": "a", "url": "https://hooks.slack.com.evil.io/services/x", "format": "slack"},
     "url must be https://hooks.slack.com"),
    ({"name": "a", "url": "https://discord.com/api/webhooks/1/x", "format": "slack"},
     "url must be https://hooks.slack.com"),
])
async def test_set_webhook_validates_b6(openhop, args, error):
    service = make(openhop, allow_http_webhooks=False)
    result = await cmd(service, "set_webhook", args)
    assert result["ok"] is False and result["error"].startswith(error), result
    assert args["url"] not in result["error"]
    assert not (openhop.data / C.SECRETS_FILE).exists()


async def test_set_webhook_accepts_real_discord_and_slack_hosts(openhop):
    service = make(openhop, allow_http_webhooks=False)
    for name, url, fmt in [
            ("d", "https://discord.com/api/webhooks/123/tok-en_XYZ", "discord"),
            ("d2", "https://discordapp.com/api/webhooks/123/abc", "discord"),
            ("s", "https://hooks.slack.com/services/T0/B0/xyz", "slack"),
            ("g", "https://matrix.example.org/hookshot/abc", "generic")]:
        result = await cmd(service, "set_webhook", {"name": name, "url": url, "format": fmt})
        assert result["ok"], result
    assert result["result"]["last4"] == "/abc"
    assert service.problems == []
    dup = await cmd(service, "set_webhook", {"name": "again", "format": "slack",
                                             "url": "https://hooks.slack.com/services/T0/B0/xyz"})
    assert dup == {"ok": False, "error": "that address is already saved as s"}


async def test_delete_webhook_is_refused_while_in_use(openhop, receiver):
    service = make(openhop)
    await add_hook(service, "ops", receiver.url())
    write_config(openhop, event_target="ops",
                 relay={"channels": [{"channel": "#bot", "target": "ops"}]})
    await service.reload_config()
    result = await cmd(service, "delete_webhook", {"name": "ops"})
    assert result == {"ok": False, "error": "in use by #bot, events; change those first"}
    write_config(openhop)
    await service.reload_config()
    assert await cmd(service, "delete_webhook", {"name": "ops"}) == {
        "ok": True, "result": {"deleted": True}}
    assert await cmd(service, "delete_webhook", {"name": "ops"}) == {
        "ok": False, "error": "no such webhook"}
    assert runtime(openhop)["webhooks"] == []


async def test_test_webhook_posts_on_the_event_budget(openhop, receiver):
    from helpers import deliver
    service = make(openhop)
    await add_hook(service, "ops", receiver.url())
    assert await cmd(service, "test_webhook", {"name": "ops"}) == {
        "ok": True, "result": {"queued": True}}
    await deliver(service)
    assert receiver.posts[0]["json"] == {"text": "Mesh Bridge test", "event": "test",
                                         "source": "Mesh Bridge"}
    hook = service.runtime_payload()["webhooks"][0]
    assert hook["event"] == {"sent": 1, "dropped": 0} and hook["last_ok"] == NOW
    assert (await cmd(service, "test_webhook", {"name": "nope"}))["ok"] is False


async def test_test_webhook_on_discord_is_an_embed(openhop, receiver):
    from helpers import deliver
    from meshbridge import look
    service = make(openhop)
    await add_hook(service, "ops", receiver.url(), "discord")
    assert (await cmd(service, "test_webhook", {"name": "ops"}))["ok"]
    await deliver(service)
    (embed,) = receiver.posts[0]["json"]["embeds"]
    assert embed["title"] == "\u2705 Mesh Bridge is connected"
    assert embed["color"] == look.TEST_COLOR and embed["footer"] == {"text": "Mesh Bridge"}


async def test_mqtt_password_set_and_clear(openhop):
    service = make(openhop)
    for bad in ("", "x" * 201, "line\nbreak", 5):
        result = await cmd(service, "set_mqtt_password", {"password": bad})
        assert result["ok"] is False and result["error"].startswith("password must be")
    assert await cmd(service, "set_mqtt_password", {"password": PASSWORD}) == {
        "ok": True, "result": {"set": True}}
    assert make(openhop).secrets["mqtt_password"] == PASSWORD
    assert await cmd(service, "clear_mqtt_password") == {"ok": True, "result": {"cleared": True}}
    assert make(openhop).secrets["mqtt_password"] is None


async def test_unsafe_secrets_file_is_refused(openhop, receiver):
    service = make(openhop)
    await add_hook(service, "ops", receiver.url())
    path = openhop.data / C.SECRETS_FILE
    os.chmod(path, 0o644)
    again = make(openhop)
    assert again.secrets["webhooks"] == {}
    assert any("wider than 0600" in p for p in again.problems)
    os.chmod(path, 0o600)
    real = openhop.data / "elsewhere.json"
    path.rename(real)
    path.symlink_to(real)
    again = make(openhop)
    assert again.secrets["webhooks"] == {}
    assert any("symlink" in p for p in again.problems)


# ---------------------------------------------------------------------- B14: no leaks


async def test_secrets_never_reach_runtime_results_or_logs(openhop, openhop_http, receiver,
                                                           caplog):
    """The token, webhook URLs (beyond the last 4), the MQTT password and mesh text never
    reach runtime.json, mailbox.json, results, problems or the log."""
    from grouptext import built, row
    from helpers import deliver, reconfigure
    caplog.set_level(logging.DEBUG)
    mesh_text = "zebra-unique-mesh-words"
    url = receiver.url("/hook/SUPERSECRETPATHTOKEN")
    bad_url = "https://discord.com/api/webhooks/1/ANOTHERSECRETTOKEN"
    broker = FakeBroker()
    service = await connected(openhop, openhop_http, mqtt_factory=broker.factory)
    await add_hook(service, "ops", url)
    await cmd(service, "set_webhook", {"name": "bad", "url": bad_url, "format": "slack"})
    await cmd(service, "set_mqtt_password", {"password": PASSWORD})
    receiver.responses = [(500, {})]
    await reconfigure(service, openhop, openhop_http, event_target="ops",
                      relay={"channels": [{"channel": "#bot", "target": "ops"}]},
                      mqtt={"enabled": True, "host": "broker.local", "tls": False,
                            "port": 1883, "username": "ha"})
    openhop_http.packets = [row(built("#bot", "alice", mesh_text, int(NOW) - 5), NOW - 5)]
    await service.poll()
    await deliver(service)
    await cmd(service, "test_webhook", {"name": "ops"})
    await deliver(service)
    await cmd(service, "test_mqtt")
    openhop_http.status = 401
    await service.poll()
    await cmd(service, "connect", {"token": TOKEN, "token_id": 9})
    await cmd(service, "disconnect")
    service.mqtt.stop()
    service.write_runtime()
    assert any(mesh_text in json.dumps(p["json"]) for p in receiver.posts)  # it was relayed

    secrets = [TOKEN, "SUPERSECRETPATHTOKEN", "ANOTHERSECRETTOKEN", PASSWORD, mesh_text]
    for name in os.listdir(openhop.data):
        if name in ("openhop_token", C.SECRETS_FILE, "config.json"):
            continue
        data = (openhop.data / name).read_bytes()
        for secret in secrets:
            assert secret.encode() not in data, (name, secret)
    for secret in secrets:
        assert secret not in caplog.text, secret
        assert secret not in json.dumps(service.results)
        assert secret not in json.dumps(service.problems)
    assert broker.clients and broker.clients[0].password == PASSWORD  # it was used
