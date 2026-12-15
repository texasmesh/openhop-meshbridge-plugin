"""Home Assistant over MQTT discovery (docs/DESIGN.md, B15-B18).

One worker thread owns the paho client: it connects, runs ``client.loop()``, and publishes
the latest snapshot the service handed over. The service only swaps that snapshot under a
lock, so a slow or dead broker can never hold up its event loop or the heartbeat.

- B15: topics, ``unique_id`` and ``object_id`` are fixed strings, the operator's validated
  base topic and discovery prefix, and ``[0-9a-f]`` pubkey prefixes. Nothing else.
- B16: mesh data appears only in a binary sensor's ``name`` (cleaned again here) and as
  plain state values; payloads are fixed dicts serialised with json.dumps and there are no
  templates at all.
- B17: the only subscription is ``<discovery_prefix>/status`` (HA's birth message, which
  makes us republish). Availability is retained, with a last will. A sensor that goes away
  gets an empty retained config, which removes it from HA.
- B18: paho-mqtt is imported only when a client is made, i.e. only when MQTT is enabled.
  Its logger runs at WARNING, so no payload is ever logged.
- TLS is on by default and always verified (system CAs, or the operator's CA file); plain
  MQTT is only for loopback, RFC1918/ULA and ``.local`` hosts (enforced by the service via
  plain_allowed()). Errors are fixed phrases: never a password, never exception text.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import math
import re
import secrets as _random
import socket
import ssl
import threading
import time
from typing import Any, Callable

from ._vendor.meshkit.sanitize import clean_name
from .constants import (
    MQTT_BACKOFF_MAX_S, MQTT_BACKOFF_S, MQTT_CONNECT_TIMEOUT_S, MQTT_KEEPALIVE_S, NAME_MAX,
)

logger = logging.getLogger(__name__)
PAHO_LOGGER = "meshbridge.paho"

# key in our snapshot -> (name, unit, device_class, state_class)
REPEATER_SENSORS = {
    "rx_count": ("Packets received", None, None, "total_increasing"),
    "forwarded_count": ("Packets forwarded", None, None, "total_increasing"),
    "uptime_seconds": ("Uptime", "s", "duration", "measurement"),
    "noise_floor_dbm": ("Noise floor", "dBm", "signal_strength", "measurement"),
    "neighbours": ("Neighbours", None, None, "measurement"),
}
_HOST_RE = re.compile(r"[A-Za-z0-9]([A-Za-z0-9-]{0,62})(\.[A-Za-z0-9]([A-Za-z0-9-]{0,62}))*\.?")
_PRIVATE_NETS = [ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "::1/128", "fc00::/7")]
_PK_PREFIX = 12  # hex chars of a pubkey used in topics and ids

ClientFactory = Callable[[str], Any]


# --------------------------------------------------------------------- settings helpers


def valid_host(host: Any) -> bool:
    """A DNS name or an IP literal (no scheme, port, path or brackets)."""
    if type(host) is not str or not 1 <= len(host) <= 253:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return _HOST_RE.fullmatch(host) is not None


def plain_allowed(host: str) -> bool:
    """May plain (non-TLS) MQTT go to ``host``? Loopback, RFC1918, ULA, ``localhost`` and
    ``.local`` only."""
    name = host.lower().rstrip(".")
    if name == "localhost" or name.endswith(".local"):
        return True
    try:
        addr = ipaddress.ip_address(name)
    except ValueError:
        return False
    return any(addr in net for net in _PRIVATE_NETS)


def stats_values(stats: dict) -> dict[str, Any]:
    """The repeater sensors present in openHop's /api/stats: key -> a finite number, or None
    when the key is there but has no usable value (the sensor stays, its state is not sent).
    """
    out: dict[str, Any] = {}
    for key in ("rx_count", "forwarded_count", "uptime_seconds", "noise_floor_dbm"):
        if key in stats:
            out[key] = _number(stats[key])
    if "neighbors" in stats:
        neighbours = stats["neighbors"]
        out["neighbours"] = len(neighbours) if isinstance(neighbours, (dict, list)) else None
    return out


def _number(value: Any) -> int | float | None:
    if type(value) is int:
        return value
    if type(value) is float and math.isfinite(value):
        return round(value, 1)
    return None


# --------------------------------------------------------------------- the paho client


def paho_client(client_id: str) -> Any:
    """A paho 2.x client. paho is imported here, never at module level (B18)."""
    import paho.mqtt.client as mqtt

    client = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
                         client_id=client_id, protocol=mqtt.MQTTv311)
    paho_log = logging.getLogger(PAHO_LOGGER)
    paho_log.setLevel(logging.WARNING)  # B14: paho logs payloads only at DEBUG
    client.enable_logger(paho_log)
    return client


def error_phrase(exc: BaseException) -> str:
    """A fixed phrase for a connect failure; never the exception's text."""
    if isinstance(exc, ssl.SSLCertVerificationError):
        return "TLS certificate not trusted"
    if isinstance(exc, (ssl.SSLError, ssl.CertificateError)):
        return "TLS error"
    if isinstance(exc, _CAFileError):
        return "CA file could not be read"
    if isinstance(exc, socket.gaierror):
        return "host not found"
    if isinstance(exc, ConnectionRefusedError):
        return "connection refused"
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "timed out"
    if isinstance(exc, OSError):
        return "connection failed"
    return "connection failed (%s)" % type(exc).__name__


class _CAFileError(Exception):
    pass


def _refusal(reason_code: Any) -> str | None:
    """None when a CONNACK reason code means success, else a short phrase. paho's
    ReasonCode names are fixed strings ("Not authorized"), safe to show."""
    failed = getattr(reason_code, "is_failure", None)
    if failed is None:
        failed = reason_code not in (0, None)
    if not failed:
        return None
    name = getattr(reason_code, "getName", None)
    text = name() if callable(name) else str(reason_code)
    return "broker refused the connection (%s)" % clean_name(text, 40)


def _connect(factory: ClientFactory, settings: dict, password: str | None,
             on_connect: Callable, on_message: Callable | None) -> Any:
    """A client connected at the TCP/TLS level (CONNACK arrives through loop()). Blocking:
    call it from a thread. Raises what paho or the socket raise."""
    client = factory("meshbridge-" + _random.token_hex(4))
    if settings["tls"]:
        try:
            context = ssl.create_default_context(cafile=settings["ca_file"] or None)
        except (OSError, ssl.SSLError, ValueError):
            raise _CAFileError() from None
        context.check_hostname = True
        context.verify_mode = ssl.CERT_REQUIRED
        client.tls_set_context(context)
    if settings["username"]:
        client.username_pw_set(settings["username"], password or None)
    base = settings["base_topic"]
    client.will_set(base + "/status", "offline", qos=1, retain=True)
    client.on_connect = on_connect
    if on_message is not None:
        client.on_message = on_message
    client.connect_timeout = MQTT_CONNECT_TIMEOUT_S
    client.connect(settings["host"], settings["port"], keepalive=MQTT_KEEPALIVE_S)
    return client


def probe(settings: dict, password: str | None, factory: ClientFactory | None = None,
          timeout: float = MQTT_CONNECT_TIMEOUT_S) -> tuple[bool, str | None]:
    """Connect once and wait for the CONNACK (``test_mqtt``). Blocking, bounded by
    ``timeout`` plus the connect timeout."""
    result: dict[str, Any] = {}

    def on_connect(client, userdata, flags, reason_code, properties=None):
        result["error"] = _refusal(reason_code)

    try:
        client = _connect(factory or paho_client, settings, password, on_connect, None)
    except Exception as exc:
        return False, error_phrase(exc)
    try:
        deadline = time.monotonic() + timeout
        while "error" not in result and time.monotonic() < deadline:
            if client.loop(timeout=0.2) != 0:
                return False, result.get("error") or "connection lost"
        if "error" not in result:
            return False, "timed out"
        return result["error"] is None, result["error"]
    finally:
        try:
            client.disconnect()
        except Exception:
            pass


# --------------------------------------------------------------------- discovery payloads


def _device_repeater() -> dict:
    return {"identifiers": ["meshbridge_repeater"], "name": "Mesh Bridge repeater",
            "manufacturer": "openHop", "model": "Mesh Bridge"}


def desired(settings: dict, snapshot: dict) -> tuple[dict[str, str], dict[str, str]]:
    """``(configs, states)``: topic -> payload for every sensor the snapshot has."""
    disc, base = settings["discovery_prefix"], settings["base_topic"]
    availability = base + "/status"
    configs: dict[str, str] = {}
    states: dict[str, str] = {}
    for key, value in snapshot.get("stats", {}).items():
        name, unit, device_class, state_class = REPEATER_SENSORS[key]
        state_topic = "%s/repeater/%s" % (base, key)
        config: dict[str, Any] = {
            "name": name, "unique_id": "meshbridge_repeater_" + key,
            "object_id": "meshbridge_repeater_" + key, "state_topic": state_topic,
            "availability_topic": availability, "payload_available": "online",
            "payload_not_available": "offline", "state_class": state_class,
            "device": _device_repeater()}
        if unit:
            config["unit_of_measurement"] = unit
        if device_class:
            config["device_class"] = device_class
        configs["%s/sensor/meshbridge_repeater/%s/config" % (disc, key)] = json.dumps(config)
        if value is not None:
            states[state_topic] = str(value)
    for node in snapshot.get("watch", []):
        pk = node["pubkey"][:_PK_PREFIX]
        uid = "meshbridge_%s_heard" % pk
        state_topic = "%s/node/%s/heard" % (base, pk)
        label = clean_name(node.get("name"), NAME_MAX) or "Node " + pk[:8]
        config = {
            "name": label + " heard", "unique_id": uid, "object_id": uid,
            "state_topic": state_topic, "payload_on": "ON", "payload_off": "OFF",
            "availability_topic": availability, "payload_available": "online",
            "payload_not_available": "offline", "device_class": "connectivity",
            "device": {"identifiers": ["meshbridge_" + pk], "name": "Mesh node " + pk[:8],
                       "via_device": "meshbridge_repeater"}}
        configs["%s/binary_sensor/meshbridge_%s/heard/config" % (disc, pk)] = json.dumps(config)
        if node.get("heard") is not None:
            states[state_topic] = "ON" if node["heard"] else "OFF"
    return configs, states


# --------------------------------------------------------------------- the bridge


class MqttBridge:
    """The service's handle. apply() (re)starts or stops the worker; publish_*() hand over
    the latest values; status() is for runtime.json. Every method returns at once."""

    def __init__(self, *, client_factory: ClientFactory | None = None,
                 clock: Callable[[], float] = time.time):
        self._factory = client_factory or paho_client
        self._clock = clock
        self._lock = threading.Lock()
        self._sync_lock = threading.Lock()
        self._snapshot: dict[str, Any] = {"stats": {}, "watch": []}
        self._version = 0
        self._session: _Session | None = None
        self._key: Any = None
        # Config topics announced (retained) in this process and their state topics, so a
        # removed sensor gets its empty config even after a reconnect.
        self.announced: dict[str, str] = {}
        self.state, self.error, self.last_publish = "off", None, None

    def apply(self, settings: dict | None, password: str | None) -> None:
        key = None if settings is None else (tuple(sorted(settings.items())), password)
        if key == self._key:
            return
        self._key = key
        previous, self._session = self._session, None
        if previous is not None:
            previous.stop()
        if settings is None:
            self.state, self.error = "off", None
            return
        self.state, self.error = "connecting", None
        self._session = _Session(self, dict(settings), password, previous)
        self._session.start()

    def stop(self) -> None:
        self.apply(None, None)

    def publish_stats(self, values: dict[str, Any]) -> None:
        with self._lock:
            self._snapshot = {**self._snapshot, "stats": dict(values)}
            self._version += 1

    def publish_watch(self, nodes: list[dict]) -> None:
        with self._lock:
            self._snapshot = {**self._snapshot, "watch": [dict(n) for n in nodes]}
            self._version += 1

    def snapshot(self) -> tuple[int, dict]:
        with self._lock:
            return self._version, self._snapshot

    def status(self) -> dict[str, Any]:
        return {"state": self.state, "error": self.error, "last_publish": self.last_publish}

    def _report(self, session: "_Session", state: str, error: str | None) -> None:
        if session is self._session:  # a stopped session never overwrites the new one
            if (state, error) != (self.state, self.error):
                if error:
                    logger.warning("MQTT: %s", error)
                else:
                    logger.info("MQTT: %s", state)
            self.state, self.error = state, error


class _Session(threading.Thread):
    """One broker configuration: connect, loop, publish, reconnect with backoff."""

    def __init__(self, bridge: MqttBridge, settings: dict, password: str | None,
                 previous: "_Session | None" = None):
        super().__init__(name="meshbridge-mqtt", daemon=True)
        self.bridge, self.settings, self.password = bridge, settings, password
        self._previous = previous  # finishes first, so its "offline" never follows our "online"
        # Not `_stop`: threading.Thread has a private _stop() method (Python <= 3.12) that
        # join() calls; shadowing it with an Event breaks every stop on 3.11/3.12.
        self._halt = threading.Event()
        self._connected = False
        self._birth = False      # HA (re)started: republish everything
        self._synced = -1        # the snapshot version last published
        self._configs: dict[str, str] = {}   # config payloads published by this session
        self._refused = False

    def stop(self) -> None:
        self._halt.set()

    # paho callbacks (run inside client.loop(), on this thread)

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        refusal = _refusal(reason_code)
        if refusal:
            self.bridge._report(self, "error", refusal)
            self._refused = True
            return
        self._connected = True
        client.subscribe(self.settings["discovery_prefix"] + "/status", qos=1)  # B17
        client.publish(self.settings["base_topic"] + "/status", "online", qos=1, retain=True)
        self._birth = True
        self.bridge._report(self, "connected", None)

    def _on_message(self, client, userdata, message):
        if message.topic == self.settings["discovery_prefix"] + "/status" and \
                bytes(message.payload or b"")[:16] == b"online":
            self._birth = True

    def run(self) -> None:
        if self._previous is not None:
            self._previous.join(MQTT_CONNECT_TIMEOUT_S + 2.0)
            self._previous = None
        backoff = MQTT_BACKOFF_S
        while not self._halt.is_set():
            self._connected, self._refused = False, False
            self.bridge._report(self, "connecting", None)
            try:
                client = _connect(self.bridge._factory, self.settings, self.password,
                                  self._on_connect, self._on_message)
            except Exception as exc:
                self.bridge._report(self, "error", error_phrase(exc))
                self._halt.wait(backoff)
                backoff = min(backoff * 2, MQTT_BACKOFF_MAX_S)
                continue
            try:
                lost = self._serve(client)
            except Exception as exc:
                lost = "connection lost (%s)" % type(exc).__name__
            finally:
                self._close(client)
            if self._halt.is_set():
                return
            if self._connected:
                backoff = MQTT_BACKOFF_S
            if not self._refused:
                self.bridge._report(self, "error", lost)
            self._halt.wait(backoff)
            backoff = min(backoff * 2, MQTT_BACKOFF_MAX_S)

    def _serve(self, client: Any) -> str:
        """Loop until stopped or the connection fails; returns why it ended."""
        started = time.monotonic()
        while not self._halt.is_set():
            if client.loop(timeout=0.5) != 0:
                return "connection lost"
            if self._refused:
                return "refused"
            if not self._connected:
                if time.monotonic() - started > MQTT_CONNECT_TIMEOUT_S:
                    return "timed out"
                continue
            self._sync(client)
        return "stopped"

    def _sync(self, client: Any) -> None:
        with self.bridge._sync_lock:  # an old session's last pass never interleaves
            if not self._halt.is_set():
                self._sync_locked(client)

    def _sync_locked(self, client: Any) -> None:
        version, snapshot = self.bridge.snapshot()
        force, self._birth = self._birth, False
        if version == self._synced and not force:
            return
        configs, states = desired(self.settings, snapshot)
        announced = self.bridge.announced
        published = False
        for topic in [t for t in announced if t not in configs]:
            client.publish(topic, "", qos=1, retain=True)          # B17: removes the entity
            if announced[topic]:
                client.publish(announced[topic], "", qos=1, retain=True)
            del announced[topic]
            published = True
        state_of = _state_topics(configs)
        for topic, payload in configs.items():
            if force or topic not in announced or self._configs.get(topic) != payload:
                client.publish(topic, payload, qos=1, retain=True)
                published = True
            announced[topic] = state_of.get(topic, "")
        self._configs = configs
        for topic, payload in states.items():
            client.publish(topic, payload, qos=0, retain=True)
            published = True
        self._synced = version
        if published:
            self.bridge.last_publish = self.bridge._clock()

    def _close(self, client: Any) -> None:
        try:
            if self._connected:
                client.publish(self.settings["base_topic"] + "/status", "offline", qos=1,
                               retain=True)
                client.loop(timeout=0.1)
            client.disconnect()
            client.loop(timeout=0.1)
        except Exception:
            pass


def _state_topics(configs: dict[str, str]) -> dict[str, str]:
    return {topic: json.loads(payload)["state_topic"] for topic, payload in configs.items()}
