"""Home Assistant over MQTT (B15-B18, TLS rules): a fake paho client for the details, and
the real paho client against a minimal in-process broker for the wire."""

import json
import re
import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path

import pytest

from meshbridge import constants as C
from meshbridge import mqtt as mqtt_module
from meshbridge.mqtt import MqttBridge, desired, probe, stats_values

from fake_paho import FakeBroker
from helpers import NOW, PASSWORD, Clock, cmd, connected, make, pk, reconfigure, advert
from mini_broker import MiniBroker

SETTINGS = {"host": "broker.example.com", "port": 8883, "tls": True, "username": "ha",
            "ca_file": "", "base_topic": "meshbridge", "discovery_prefix": "homeassistant"}
TOPIC_RE = re.compile(r"(homeassistant/(sensor|binary_sensor)/meshbridge_[0-9a-z_]+/[a-z_]+/"
                      r"config|meshbridge/(status|repeater/[a-z_]+|node/[0-9a-f]{12}/heard))")
ID_RE = re.compile(r"meshbridge_[0-9a-z_]+")
EVIL = 'x"}{{ states }}\n/#+‮'


def wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


@pytest.fixture
def bridge():
    broker = FakeBroker()
    b = MqttBridge(client_factory=broker.factory, clock=lambda: NOW)
    b.broker = broker
    yield b
    b.stop()


def test_stats_values_picks_the_sensors_from_openhops_stats():
    assert stats_values({"rx_count": 10, "forwarded_count": 4, "uptime_seconds": 42.25,
                         "noise_floor_dbm": None, "neighbors": {"a": 1, "b": 2},
                         "dropped_count": 1, "config": {"node_name": "x"}}) == {
        "rx_count": 10, "forwarded_count": 4, "uptime_seconds": 42.2,
        "noise_floor_dbm": None, "neighbours": 2}
    assert stats_values({"rx_count": True, "uptime_seconds": float("inf")}) == {
        "rx_count": None, "uptime_seconds": None}


def test_b15_b16_topics_ids_and_payloads_are_fixed_templates():
    snapshot = {"stats": stats_values({"rx_count": 1, "forwarded_count": 2,
                                       "uptime_seconds": 3, "noise_floor_dbm": -110.0,
                                       "neighbors": []}),
                "watch": [{"pubkey": pk("ab", "1"), "name": EVIL, "heard": True},
                          {"pubkey": pk("cd", "2"), "name": "", "heard": None}]}
    configs, states = desired(SETTINGS, snapshot)
    assert len(configs) == 7
    for topic, payload in configs.items():
        assert TOPIC_RE.fullmatch(topic), topic
        body = json.loads(payload)
        assert payload == json.dumps(body)
        assert ID_RE.fullmatch(body["unique_id"]) and body["object_id"] == body["unique_id"]
        assert TOPIC_RE.fullmatch(body["state_topic"])
        assert not any(k.endswith("_template") for k in body), body
        for key, value in body.items():  # mesh data only in "name"
            if key != "name":
                assert "states" not in json.dumps(value)
    for topic in states:
        assert TOPIC_RE.fullmatch(topic), topic
    node = json.loads(configs["homeassistant/binary_sensor/meshbridge_ab1111111111/heard/config"])
    assert node["name"] == 'x"}{{ states }}/#+ heard'  # cleaned: no newline, no bidi
    assert node["device"]["name"] == "Mesh node ab111111"
    assert states["meshbridge/node/ab1111111111/heard"] == "ON"
    assert "meshbridge/node/cd2222222222/heard" not in states  # not fetched yet
    assert states["meshbridge/repeater/noise_floor_dbm"] == "-110.0"
    assert states["meshbridge/repeater/neighbours"] == "0"


def test_tls_is_verified_and_the_password_goes_with_the_username(bridge):
    bridge.apply(SETTINGS, PASSWORD)
    assert wait_for(lambda: bridge.status()["state"] == "connected")
    client = bridge.broker.clients[0]
    assert client.tls_context.verify_mode == ssl.CERT_REQUIRED
    assert client.tls_context.check_hostname is True
    assert (client.username, client.password) == ("ha", PASSWORD)
    assert client.connect_args == ("broker.example.com", 8883, C.MQTT_KEEPALIVE_S)
    assert client.will == ("meshbridge/status", "offline", True)
    assert client.subscribed == ["homeassistant/status"]  # B17: nothing else, ever
    assert ("meshbridge/status", "online", True) in client.published


def test_plain_mqtt_sets_no_tls(bridge):
    bridge.apply({**SETTINGS, "tls": False, "host": "10.0.0.5", "port": 1883}, None)
    assert wait_for(lambda: bridge.status()["state"] == "connected")
    client = bridge.broker.clients[0]
    assert client.tls_context is None and client.username == "ha" and client.password is None


def test_a_bad_ca_file_is_an_error_without_its_path(bridge, tmp_path):
    bridge.apply({**SETTINGS, "ca_file": str(tmp_path / "missing-ca.pem")}, PASSWORD)
    assert wait_for(lambda: bridge.status()["state"] == "error")
    assert bridge.status()["error"] == "CA file could not be read"
    assert bridge.broker.clients[0].connect_args is None


@pytest.mark.parametrize("exc, phrase", [
    (ConnectionRefusedError(61, "refused " + PASSWORD), "connection refused"),
    (socket.gaierror(8, "nodename " + PASSWORD), "host not found"),
    (ssl.SSLCertVerificationError("bad cert " + PASSWORD), "TLS certificate not trusted"),
    (TimeoutError(), "timed out"),
    (OSError("x " + PASSWORD), "connection failed"),
])
def test_connect_errors_are_fixed_phrases(bridge, exc, phrase):
    bridge.broker.connect_error = exc
    bridge.apply(SETTINGS, PASSWORD)
    assert wait_for(lambda: bridge.status()["state"] == "error")
    assert bridge.status()["error"] == phrase


def test_a_refused_connack_is_reported(bridge):
    bridge.broker.connack = 5
    bridge.apply(SETTINGS, PASSWORD)
    assert wait_for(lambda: bridge.status()["state"] == "error")
    assert bridge.status()["error"].startswith("broker refused the connection")
    assert PASSWORD not in bridge.status()["error"]


def test_b17_sensors_appear_update_and_are_removed(bridge):
    bridge.apply(SETTINGS, None)
    assert wait_for(lambda: bridge.status()["state"] == "connected")
    bridge.publish_stats(stats_values({"rx_count": 5, "forwarded_count": 1,
                                       "uptime_seconds": 9, "noise_floor_dbm": -100.0}))
    a, b = pk("ab", "1"), pk("cd", "2")
    bridge.publish_watch([{"pubkey": a, "name": "hill", "heard": True},
                          {"pubkey": b, "name": "dale", "heard": False}])
    retained = bridge.broker.retained
    cfg_b = "homeassistant/binary_sensor/meshbridge_cd2222222222/heard/config"
    assert wait_for(lambda: cfg_b in retained and "meshbridge/repeater/rx_count" in retained)
    assert retained["meshbridge/repeater/rx_count"] == "5"
    assert retained["meshbridge/node/cd2222222222/heard"] == "OFF"
    assert bridge.status()["last_publish"] == NOW
    # b leaves the watchlist; noise floor disappears from stats
    bridge.publish_watch([{"pubkey": a, "name": "hill", "heard": True}])
    bridge.publish_stats(stats_values({"rx_count": 6, "forwarded_count": 1,
                                       "uptime_seconds": 9}))
    assert wait_for(lambda: cfg_b not in retained)
    assert (cfg_b, "", True) in bridge.broker.published()  # an empty retained config
    assert "meshbridge/node/cd2222222222/heard" not in retained
    assert wait_for(lambda: "homeassistant/sensor/meshbridge_repeater/noise_floor_dbm/config"
                    not in retained)
    assert retained["meshbridge/repeater/rx_count"] == "6"


def test_b17_home_assistant_birth_republishes(bridge):
    bridge.apply(SETTINGS, None)
    bridge.publish_stats({"rx_count": 1})
    cfg = "homeassistant/sensor/meshbridge_repeater/rx_count/config"
    assert wait_for(lambda: cfg in bridge.broker.retained)
    count = [t for t, _, _ in bridge.broker.published()].count(cfg)
    bridge.broker.birth()
    assert wait_for(lambda: [t for t, _, _ in bridge.broker.published()].count(cfg) > count)


def test_stopping_publishes_offline_and_ends_the_thread(bridge):
    bridge.apply(SETTINGS, None)
    assert wait_for(lambda: bridge.status()["state"] == "connected")
    session = bridge._session
    bridge.stop()
    session.join(2)
    assert not session.is_alive()
    assert bridge.broker.retained["meshbridge/status"] == "offline"
    assert bridge.status()["state"] == "off"


def test_b18_paho_is_imported_only_when_mqtt_is_enabled(tmp_path):
    code = (
        "import asyncio, sys, json\n"
        "from pathlib import Path\n"
        "from meshbridge.service import Service\n"
        "d = Path(sys.argv[1])\n"
        "(d / 'config.json').write_text(json.dumps({'mqtt': {'host': 'h.local'}}))\n"
        "s = Service(d)\n"
        "asyncio.run(s.reload_config())\n"
        "assert not [m for m in sys.modules if m.startswith('paho')], 'imported early'\n"
        "(d / 'config.json').write_text(json.dumps({'mqtt': {'host': '127.0.0.1', "
        "'enabled': True, 'tls': False, 'port': 1}}))\n"
        "asyncio.run(s.reload_config())\n"
        "import time; time.sleep(0.5)\n"
        "assert 'paho.mqtt.client' in sys.modules\n"
        "import logging; assert logging.getLogger('meshbridge.paho').level == logging.WARNING\n"
        "s.mqtt.stop()\n")
    root = Path(__file__).parents[1]
    result = subprocess.run([sys.executable, "-c", code, str(tmp_path)], cwd=root,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


# ---------------------------------------------------------------------- through the service


async def test_service_publishes_sensors_and_watchlist(openhop, openhop_http):
    broker = FakeBroker()
    watched = pk("ab", "1")
    openhop_http.adverts = {"Repeater": [advert(watched, name="hill", ago=60)]}
    service = await connected(openhop, openhop_http, mqtt_factory=broker.factory)
    try:
        await reconfigure(service, openhop, openhop_http, watchlist=[watched],
                          mqtt={"enabled": True, "host": "broker.example.com",
                                "sensors_every_s": 30})
        await service.poll()
        assert {"/api/stats", "/api/adverts_by_contact_type"} <= set(openhop_http.paths())
        retained = broker.retained
        assert wait_for(lambda: retained.get("meshbridge/node/ab1111111111/heard") == "ON"
                        and retained.get("meshbridge/repeater/rx_count") == "10")
        assert retained["meshbridge/repeater/neighbours"] == "2"
        assert json.loads(retained["homeassistant/binary_sensor/meshbridge_ab1111111111/heard/"
                                   "config"])["name"] == "hill heard"
        assert service.runtime_payload()["mqtt"]["state"] == "connected"
        # a removed watchlist node gets an empty retained config
        await reconfigure(service, openhop, openhop_http,
                          mqtt={"enabled": True, "host": "broker.example.com"})
        assert wait_for(lambda: "homeassistant/binary_sensor/meshbridge_ab1111111111/heard/"
                                "config" not in retained)
    finally:
        service.mqtt.stop()


async def test_a_password_over_plain_mqtt_is_a_warning(openhop):
    service = make(openhop, mqtt_factory=FakeBroker().factory)
    try:
        await cmd(service, "set_mqtt_password", {"password": PASSWORD})
        (openhop.data / "config.json").write_text(json.dumps({"mqtt": {
            "enabled": True, "host": "192.168.1.2", "tls": False, "port": 1883,
            "username": "ha"}}))
        await service.reload_config()
        assert any("sent unencrypted" in p for p in service.problems)
    finally:
        service.mqtt.stop()


async def test_test_mqtt_uses_the_settings_even_when_disabled(openhop):
    broker = FakeBroker()
    service = make(openhop, mqtt_factory=broker.factory)
    assert (await cmd(service, "test_mqtt"))["ok"] is False  # no host yet
    (openhop.data / "config.json").write_text(json.dumps({"mqtt": {"host": "b.local"}}))
    await service.reload_config()
    assert await cmd(service, "test_mqtt") == {"ok": True, "result": {"connected": True,
                                                                      "error": None}}
    broker.connack = 5
    result = await cmd(service, "test_mqtt")
    assert result["result"]["connected"] is False
    assert result["result"]["error"].startswith("broker refused")


async def test_sensors_follow_sensors_every_s(openhop, openhop_http):
    mono, clock = Clock(1000.0), Clock(NOW)
    service = await connected(openhop, openhop_http, mqtt_factory=FakeBroker().factory,
                              mono=mono, clock=clock)
    try:
        await reconfigure(service, openhop, openhop_http,
                          mqtt={"enabled": True, "host": "b.local", "sensors_every_s": 60})
        await service.poll()
        mono.t += 30
        await service.poll()
        assert openhop_http.paths().count("/api/stats") == 1
        mono.t += 30
        await service.poll()
        assert openhop_http.paths().count("/api/stats") == 2
    finally:
        service.mqtt.stop()


# ---------------------------------------------------------------------- the real paho client


def test_real_paho_end_to_end_with_a_mini_broker():
    broker = MiniBroker()
    bridge = MqttBridge(clock=lambda: NOW)
    try:
        settings = {**SETTINGS, "host": "127.0.0.1", "port": broker.port, "tls": False}
        bridge.apply(settings, PASSWORD)
        bridge.publish_stats({"rx_count": 3, "neighbours": 1})
        bridge.publish_watch([{"pubkey": pk("ab", "1"), "name": "hill", "heard": False}])
        assert wait_for(lambda: bridge.status()["state"] == "connected")
        assert wait_for(lambda: b"OFF" == broker.retained.get(
            "meshbridge/node/ab1111111111/heard"))
        assert broker.connects[0]["username"] == "ha"
        assert broker.connects[0]["password"] == PASSWORD
        assert broker.connects[0]["will"] == ("meshbridge/status", b"offline", True)
        assert broker.subscriptions == ["homeassistant/status"]
        assert broker.retained["meshbridge/status"] == b"online"
        assert broker.retained["meshbridge/repeater/rx_count"] == b"3"
        count = len(broker.publishes)
        broker.send("homeassistant/status", b"online")  # HA restarted
        assert wait_for(lambda: len(broker.publishes) >= count + 4)
        bridge.publish_watch([])
        assert wait_for(lambda: "homeassistant/binary_sensor/meshbridge_ab1111111111/heard/"
                                "config" not in broker.retained)
        bridge.stop()
        assert wait_for(lambda: broker.retained.get("meshbridge/status") == b"offline")
    finally:
        bridge.stop()
        broker.close()


def test_real_paho_probe():
    broker = MiniBroker()
    try:
        settings = {**SETTINGS, "host": "127.0.0.1", "port": broker.port, "tls": False}
        assert probe(settings, None) == (True, None)
        broker.connack_code = 5
        connected, error = probe(settings, PASSWORD)
        assert connected is False and error.startswith("broker refused the connection")
        assert PASSWORD not in error
    finally:
        broker.close()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    assert probe({**SETTINGS, "host": "127.0.0.1", "port": port, "tls": False}, None) == \
        (False, "connection refused")


def test_real_paho_tls_refuses_a_plain_server():
    broker = MiniBroker()
    try:
        connected, error = probe({**SETTINGS, "host": "127.0.0.1", "port": broker.port}, None,
                                 timeout=3)
        assert connected is False and error in ("TLS error", "connection failed", "timed out")
    finally:
        broker.close()


def test_paho_logger_is_quiet():
    client = mqtt_module.paho_client("meshbridge-test")
    assert client is not None
    import logging
    assert logging.getLogger(mqtt_module.PAHO_LOGGER).level == logging.WARNING


def test_a_settings_change_never_leaves_the_bridge_offline(bridge):
    for port in (8883, 8884, 8885):
        bridge.apply({**SETTINGS, "port": port}, None)
        assert wait_for(lambda: bridge.status()["state"] == "connected")
        assert wait_for(lambda: len([c for c in bridge.broker.clients if c.connected]) == 1)
    assert bridge.broker.retained["meshbridge/status"] == "online"
    published = [p for p, payload, _ in bridge.broker.published() if p == "meshbridge/status"]
    assert len(published) == 5  # online, offline, online, offline, online: in that order
    assert [payload for p, payload, _ in bridge.broker.published()
            if p == "meshbridge/status"] == ["online", "offline"] * 2 + ["online"]
