"""The service: reads config.json, answers its `_cmd` mailbox, polls openHop, relays opted-in
channel messages and mesh events to webhooks, feeds Home Assistant, writes runtime.json.

Six tasks share one asyncio event loop: the config poll, the heartbeat, the plugin manager
check, the openHop poller, the webhook worker and (in its own thread) the MQTT client.
Everything that can block (the manager socket, openHop's HTTP API, webhook POSTs, the
broker) runs in a thread, so nothing can delay the heartbeat. See docs/DESIGN.md
(Revision 1 and Contracts 1.0) for every rule and file shape.

Secrets (B13-B14, Mesh Lens R2-R5): the openHop token is read from its 0600 file only when
a request needs it; webhook URLs and the MQTT password live in the 0600 secrets.json. None
of them ever reaches runtime.json, mailbox.json, a `_cmd` result, a problem or a log line:
webhooks are named by name and host (and the page's last 4 characters) only. Mesh text is
attacker-controlled; it is never logged or kept, and only counts reach runtime.json.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from . import __version__
from . import constants as C
from ._vendor.meshkit.channels import HASHTAG_RE
from ._vendor.meshkit.openhop import (
    OpenHopAuthError, OpenHopClient, OpenHopError, check_openhop_url, iter_group_text,
)
from ._vendor.meshkit.token import (
    TokenStore, TokenStoreError, token_like_in, validate_token, validate_token_id,
)
from ._vendor.meshkit.webhook import WebhookWorker, check_url, host_of
from . import look
from .events import Events
from .manager import ManagerError, PluginManager, manager_socket
from .mqtt import MqttBridge, plain_allowed, probe, stats_values, valid_host
from .relay import Relay, trim_row
from .secrets import SecretStore, SecretStoreError, valid_password

logger = logging.getLogger(__name__)

_CMD_KEYS = {"id", "action", "args"}
_ACTION_ARGS = {
    "ping": (), "connect": ("token", "token_id"), "disconnect": (), "refresh": (),
    "set_webhook": ("name", "url", "format"), "delete_webhook": ("name",),
    "test_webhook": ("name",), "set_mqtt_password": ("password",),
    "clear_mqtt_password": (), "test_mqtt": (),
}
_TOKEN_TEXT_RE = re.compile(r"[A-Za-z0-9_-]{32,200}")
# B13: what makes config.json hold a secret it never should.
_SECRET_URL_MARKERS = ("hooks.slack.com", "discord.com/api/webhooks",
                       "discordapp.com/api/webhooks")
_SECRET_KEY_RE = re.compile(r"pass(word)?|passwd|secret", re.IGNORECASE)
_EVENT_KINDS = ("new_node", "silence", "collision")
_TOO_MANY_PAGES = "too many pages"


def default_config() -> dict[str, Any]:
    return {
        "schema_version": 1, "openhop_url": C.DEFAULT_OPENHOP_URL,
        "poll_seconds": C.POLL_SECONDS_DEFAULT, "event_target": None,
        "events": {k: False for k in _EVENT_KINDS},
        "silence_hours": C.SILENCE_HOURS_DEFAULT, "watchlist": [],
        "relay": {"channels": [], "nobridge_marker": C.NOBRIDGE_DEFAULT,
                  "blocked_senders": [], "relay_links": False},
        "mqtt": {"enabled": False, "host": "", "port": C.MQTT_PORT_DEFAULT, "tls": True,
                 "username": "", "ca_file": "", "base_topic": "meshbridge",
                 "discovery_prefix": "homeassistant",
                 "sensors_every_s": C.SENSORS_EVERY_S_DEFAULT},
    }


class _Worker(WebhookWorker):
    """meshkit's worker, plus a callback after every delivery so sent and dropped can be
    counted per budget (the worker's own counts are per target only). Relay items carry
    the event name "relay"; the hourly "paused" notice counts in neither budget."""

    def __init__(self, *, on_result: Callable[[str, str, bool], None], **kwargs: Any):
        super().__init__(**kwargs)
        self._on_result = on_result

    async def _deliver(self, item: dict[str, Any]) -> None:
        row = self._stats.get(item["url"])
        sent = row["sent"] if row else 0
        try:
            await super()._deliver(item)
        finally:
            if row is not None and item.get("event") != "paused":
                budget = "relay" if item.get("event") == "relay" else "event"
                self._on_result(row["name"], budget, row["sent"] > sent)


class Service:
    def __init__(self, data_dir: Path | str, *, manager: PluginManager | None = None,
                 clock: Callable[[], float] = time.time,
                 monotonic: Callable[[], float] = time.monotonic,
                 mqtt_factory: Callable[[str], Any] | None = None,
                 allow_http_webhooks: bool = False):
        self.data_dir = Path(data_dir)
        self.manager = manager or PluginManager(manager_socket(self.data_dir))
        self._clock = clock
        self._mono = monotonic  # scheduling only: immune to wall-clock jumps
        # openHop gives the plugin its own id; PLUGIN_ID is the fallback for local runs.
        self._plugin_id = os.environ.get("OPENHOP_PLUGIN_ID") or C.PLUGIN_ID
        self._stop = asyncio.Event()
        self._wake = asyncio.Event()
        self._raw_config: str | None = None
        self.cfg = parse_config("")[0]
        self._logged_problems: list[str] = []
        self.token_in_config = False
        self.secret_in_config = False
        self._config_problems: list[str] = []
        self._apply_problems: list[str] = []
        self.pings = 0
        self.manager_info: dict[str, Any] = {
            "reachable": False, "error": None, "state": None, "checked_at": None}
        self.processed, self.results = self._load_mailbox()
        self._result_at: dict[str, float] = {cid: self._clock() for cid in self.results}

        # Tests only: lets webhooks point at a local http:// receiver (never set by main).
        self._allow_http = allow_http_webhooks
        self.tokens = TokenStore(self.data_dir)
        self.secret_store = SecretStore(self.data_dir)
        self.secrets = self.secret_store.load()
        self.relay = Relay()
        self.events = Events()
        self.events.load_state(self._read_json(C.EVENTS_STATE_FILE))
        self._hook_counts: dict[str, dict[str, dict[str, int]]] = {}
        self._targets: dict[str, dict[str, str]] = {}   # usable webhooks by name (with URLs)
        self.webhooks = _Worker(
            username=C.WEBHOOK_USERNAME, caps=dict(C.WEBHOOK_CAPS),
            queue_max=C.WEBHOOK_QUEUE_MAX, on_paused=self._paused_notice,
            on_result=self._delivered, clock=clock, allow_http=allow_http_webhooks)
        self._mqtt_factory = mqtt_factory
        self.mqtt = MqttBridge(client_factory=mqtt_factory, clock=clock)
        self._mqtt_settings: dict[str, Any] | None = None

        self.connection: dict[str, Any] = {
            "state": "disconnected", "token_id": None, "error": None,
            "last_poll": None, "next_poll": None}
        # Bumped by connect and disconnect: a poll in flight across either must not
        # overwrite the new connection state with its (old token's) outcome.
        self._token_gen = 0
        self._poll_requested = False
        self._next_due: float | None = None
        self._last_poll_mono: float | None = None
        self._backoff_s = C.UNREACHABLE_BACKOFF_S
        self._cursor: float | None = None        # packets: the next start_timestamp
        self._adverts_due: float | None = None   # monotonic; None = at the next poll
        self._stats_due: float | None = None
        self._last_contact: float | None = None  # monotonic, the last successful request
        self._gap_at: float | None = None
        record = self.tokens.load()
        if record is not None:
            # Provisional until the first poll (run() polls at once) says otherwise.
            self.connection.update(state="connected", token_id=record["token_id"])
            self._poll_requested = True
        self._apply()

    @property
    def problems(self) -> list[str]:
        problems = list(self._config_problems) + list(self._apply_problems)
        for extra in (self.tokens.problem, self.secret_store.problem):
            if extra:
                problems.append(extra)
        if self._gap_at is not None and self._clock() - self._gap_at < C.GAP_PROBLEM_S:
            problems.append("relay: more group-text packets arrived than one poll can read; "
                            "some messages were not relayed")
        return problems

    @property
    def relay_gap(self) -> bool:
        return self._gap_at is not None and self._clock() - self._gap_at < C.GAP_PROBLEM_S

    def _interval_s(self) -> float:
        return float(self.cfg["poll_seconds"])

    # ---------------------------------------------------------------- run / stop

    async def run(self) -> None:
        """Run until stop(). Writes runtime.json once more on the way out."""
        await self.reload_config()
        loops = [asyncio.create_task(coro) for coro in
                 (self._config_loop(), self._heartbeat_loop(), self._manager_loop(),
                  self._poll_loop(), self.webhooks.run())]
        await self._stop.wait()
        for task in loops:
            task.cancel()
        # A manager, openHop or webhook call still blocked in its thread is abandoned, not
        # awaited: the process exits right after (see main.py).
        await asyncio.gather(*loops, return_exceptions=True)
        self.mqtt.stop()
        self.write_runtime()

    def stop(self) -> None:
        """Ask run() to finish. Call it from the event loop (a signal handler does)."""
        self._stop.set()
        self._wake.set()

    async def _sleep(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self._stop.wait(), seconds)
        except asyncio.TimeoutError:
            pass

    async def _config_loop(self) -> None:
        while not self._stop.is_set():
            await self._sleep(C.CONFIG_POLL_S)
            await self.reload_config()

    async def _heartbeat_loop(self) -> None:
        """runtime.json is rewritten every few seconds: the UI reads its age as "alive"."""
        while not self._stop.is_set():
            self.write_runtime()
            await self._sleep(C.RUNTIME_HEARTBEAT_S)

    async def _manager_loop(self) -> None:
        while not self._stop.is_set():
            await self._check_manager()
            await self._sleep(C.MANAGER_CHECK_S)

    async def _check_manager(self) -> None:
        info: dict[str, Any] = {"reachable": False, "error": None, "state": None}
        try:
            status = await asyncio.to_thread(self.manager.status, self._plugin_id)
            info.update(reachable=True, state=str(status.get("state", "")).lower() or None)
        except ManagerError as exc:
            info["error"] = str(exc)
        except Exception:
            logger.exception("manager check failed")
            info["error"] = "unexpected error talking to the plugin manager"
        info["checked_at"] = self._clock()
        self.manager_info = info
        self.write_runtime()

    # ---------------------------------------------------------------- poller

    async def _poll_loop(self) -> None:
        """Poll when one is requested (start-up, connect, refresh) or due; otherwise wait
        for the schedule, a wake-up or stop()."""
        while not self._stop.is_set():
            due = self._next_due is not None and self._mono() >= self._next_due
            if self._poll_requested or due:
                self._poll_requested = False
                await self.poll()
                continue
            timeout = None
            if self._next_due is not None:
                timeout = max(self._next_due - self._mono(), 0.0)
                self.connection["next_poll"] = self._clock() + timeout
            self._wake.clear()  # no await since the checks above, so no wake-up is lost
            try:
                await asyncio.wait_for(self._wake.wait(), timeout)
            except asyncio.TimeoutError:
                pass

    def _request_poll(self) -> None:
        self._poll_requested = True
        self._wake.set()

    def _plan(self) -> dict[str, Any]:
        """What this poll fetches. Packets only while a channel is opted in (B20)."""
        mono = self._mono()
        events_on = self.cfg["event_target"] in self._targets and any(
            self.cfg["events"].values())
        watch_on = self._mqtt_settings is not None and bool(self.cfg["watchlist"])
        plan = {
            "packets": self.relay.enabled,
            "adverts": (events_on or watch_on)
            and (self._adverts_due is None or mono >= self._adverts_due),
            "stats": self._mqtt_settings is not None
            and (self._stats_due is None or mono >= self._stats_due),
        }
        # Nothing else to ask: still check the token now and then, so the state is honest.
        plan["keepalive"] = not any(plan.values()) and (
            self._last_contact is None or mono - self._last_contact >= C.ADVERTS_EVERY_S)
        return plan

    async def poll(self) -> None:
        """One poll: fetch what is due, then relay, raise events, publish sensors, and
        update the connection state."""
        gen = self._token_gen
        record = self.tokens.load()  # re-read each time: the file is the source of truth
        if record is None:
            self.connection.update(state="disconnected", token_id=None, error=None,
                                   next_poll=None)
            self._next_due = None
            self.write_runtime()
            return
        now = self._clock()
        plan = self._plan()
        if plan["packets"]:
            # Start a fresh cursor one interval back; never read more than 15 minutes back.
            floor = now - C.CLOCK_SKEW_MAX_S
            since = self._cursor if self._cursor is not None else now - self._interval_s()
            plan["since"] = max(since, floor)
        url = self.cfg["openhop_url"]
        self._last_poll_mono = self._mono()
        state, error, fetched = "connected", None, None
        if any(plan[k] for k in ("packets", "adverts", "stats", "keepalive")):
            try:
                fetched = await asyncio.to_thread(_fetch, url, record["token"], plan)
            except OpenHopAuthError as exc:
                state, error = "rejected", "openHop rejected the token (%s)" % exc
            except OpenHopError as exc:
                state, error = "unreachable", str(exc)[:C.ERROR_MAX]
            except Exception:
                logger.exception("poll failed")
                state, error = self.connection["state"], "poll failed (see the plugin log)"
        if gen != self._token_gen:  # connected or disconnected meanwhile: theirs wins
            self.write_runtime()
            return
        if fetched is not None:
            self._last_contact = self._mono()
            self._take(fetched, plan, now)
        if fetched is None and error is None and self.connection["state"] != "connected":
            state, error = self.connection["state"], self.connection["error"]
        self._flush_batches(now)
        if (state, error) != (self.connection["state"], self.connection["error"]):
            if error:
                logger.warning("openHop poll: %s", error)
            else:
                logger.info("openHop poll: %s", state)
        self.connection.update(state=state, error=error, token_id=record["token_id"])
        if state == "unreachable":
            delay = max(min(self._backoff_s, C.UNREACHABLE_BACKOFF_MAX_S), self._interval_s())
            self._backoff_s = min(self._backoff_s * 2, C.UNREACHABLE_BACKOFF_MAX_S)
        else:
            delay = self._interval_s()
            self._backoff_s = C.UNREACHABLE_BACKOFF_S
        if fetched is not None:
            self.connection["last_poll"] = now  # the last successful poll
        self._next_due = self._mono() + delay
        self.connection["next_poll"] = self._clock() + delay
        self.write_runtime()

    def _take(self, fetched: dict[str, Any], plan: dict[str, Any], now: float) -> None:
        """On the event loop: everything a successful fetch brought."""
        mono = self._mono()
        if plan["packets"]:
            if fetched["gap"]:
                self._gap_at = now
                logger.warning("relay: too many group-text packets for one poll; skipped")
                self._cursor = now - 1.0
            else:
                rows = fetched["rows"]
                self.relay.process(rows, now, self._send_relay)
                if rows:
                    newest = max(r["timestamp"] for r in rows)
                    self._cursor = max(self._cursor or 0.0, newest - 1.0)
                elif self._cursor is None:
                    self._cursor = plan["since"]
        if plan["adverts"]:
            self._adverts_due = mono + C.ADVERTS_EVERY_S
            self._take_adverts(fetched["adverts"], now)
        if plan["stats"]:
            self._stats_due = mono + self.cfg["mqtt"]["sensors_every_s"]
            self.mqtt.publish_stats(stats_values(fetched["stats"]))

    def _take_adverts(self, rows: list[dict], now: float) -> None:
        target = self._targets.get(self.cfg["event_target"] or "")
        enabled = {k: bool(target) and self.cfg["events"][k] for k in _EVENT_KINDS}
        alerts = self.events.update(rows, now, enabled=enabled, watchlist=self.cfg["watchlist"],
                                    silence_hours=self.cfg["silence_hours"],
                                    defang=not self.cfg["relay"]["relay_links"])
        for alert in alerts:
            self._send_event("silence", alert["line"], look.event_embed("silence", [alert]))
        if self.events.changed:
            self._write_json(C.EVENTS_STATE_FILE, self.events.state())
            self.events.changed = False
        if self._mqtt_settings is not None:
            self.mqtt.publish_watch(self.events.watch_states(self.cfg["watchlist"], now))

    def _flush_batches(self, now: float) -> None:
        if self.cfg["event_target"] not in self._targets:
            self.events.clear_pending()
            return
        for kind, text, embed in self.events.due_batches(now):
            self._send_event(kind, text, embed)

    # ---------------------------------------------------------------- webhooks

    def _send_relay(self, channel: str, target: str, text: str, fields: dict) -> bool:
        hook = self._targets.get(target)
        if hook is None:
            return False
        why = self.webhooks.enqueue(hook, text, "relay", event="relay", fields=fields,
                                    embed=look.relay_embed(channel, fields["sender"],
                                                           fields["message"],
                                                           fields.get("hops")))
        if why is not None:
            self._count(target, "relay", "dropped")
        return why is None

    def _send_event(self, kind: str, text: str,
                    embed: dict[str, Any] | None = None) -> str | None:
        name = self.cfg["event_target"]
        hook = self._targets.get(name or "")
        if hook is None:
            return "webhook not configured"
        why = self.webhooks.enqueue(hook, text, "event", event=kind, embed=embed)
        if why is not None:
            self._count(name, "event", "dropped")
        return why

    def _paused_notice(self, name: str, budget: str, dropped: int) -> str:
        """B7: one line per target per hour when a budget runs out."""
        what = "Relay" if budget == "relay" else "Events"
        return "Mesh Bridge: %s paused for this hour, %d dropped" % (what, dropped)

    def _delivered(self, name: str, budget: str, ok: bool) -> None:
        self._count(name, budget, "sent" if ok else "dropped")

    def _count(self, name: str, budget: str, key: str) -> None:
        counts = self._hook_counts.setdefault(name, _hook_counts())
        counts[budget][key] += 1

    def _url_ok(self, url: Any, fmt: str) -> str | None:
        """B6: the URL if it fits its format's host and path (see meshkit check_url)."""
        if self._allow_http and isinstance(url, str) and url.startswith("http://"):
            return url if check_url("https://" + url[len("http://"):], "generic") else None
        return check_url(url, fmt)

    # ---------------------------------------------------------------- config

    async def reload_config(self) -> None:
        """Re-read config.json when it changed; apply it and run its `_cmd`, if any."""
        try:
            raw = (self.data_dir / "config.json").read_text(encoding="utf-8")
        except FileNotFoundError:
            raw = ""
        except OSError:
            logger.warning("could not read config.json")
            return
        if raw == self._raw_config:
            return
        self._raw_config = raw
        config, problems, token_in, secret_in = parse_config(raw)
        old_seconds = self.cfg["poll_seconds"]
        self.cfg = config
        self._config_problems = problems
        if token_in and not self.token_in_config:
            logger.warning("config.json contains a token-like value; re-save the settings")
        if secret_in and not self.secret_in_config:
            logger.warning("config.json contains a webhook address or a password; "
                           "re-save the settings")
        self.token_in_config, self.secret_in_config = token_in, secret_in
        self._apply()
        if (config["poll_seconds"] != old_seconds and self._next_due is not None
                and self._last_poll_mono is not None
                and self.connection["state"] != "unreachable"):
            self._next_due = self._last_poll_mono + self._interval_s()
            self._wake.set()
        cmd = config.get("_cmd")
        if cmd is not None:
            if self._cmd_id(cmd) is None:
                self._config_problems.append(
                    "_cmd ignored: it needs an id like c-<13 digits>-<suffix>")
            else:
                await self.handle_command(cmd)
        problems = self.problems
        if problems != self._logged_problems:
            for problem in problems:
                if problem not in self._logged_problems:
                    logger.warning("config: %s", problem)
            self._logged_problems = problems
        self.write_runtime()

    def _apply(self) -> None:
        """Apply config and secrets together: webhooks, relay channels, events, MQTT."""
        problems: list[str] = []
        cfg = self.cfg
        targets: dict[str, dict[str, str]] = {}
        for name, hook in sorted(self.secrets["webhooks"].items()):
            url = self._url_ok(hook["url"], hook["format"])
            if url is None:
                problems.append("webhook %s: not a valid %s webhook address; skipped"
                                % (name, hook["format"]))
                continue
            targets[name] = {"url": url, "name": name, "format": hook["format"]}
        problems.extend(self.webhooks.configure(list(targets.values())))
        accepted = {row["name"] for row in self.webhooks.summary()}
        self._targets = {n: t for n, t in targets.items() if n in accepted}

        channels = []
        for entry in cfg["relay"]["channels"]:
            if entry["target"] not in self._targets:
                problems.append("relay %s: webhook %s is not configured; not relayed"
                                % (entry["channel"], entry["target"]))
                continue
            channels.append(entry)
        was_enabled = self.relay.enabled
        self.relay.configure(channels, marker=cfg["relay"]["nobridge_marker"],
                             blocked=cfg["relay"]["blocked_senders"],
                             relay_links=cfg["relay"]["relay_links"])
        if not self.relay.enabled or not was_enabled:
            self._cursor = None  # a relay switched on starts from now, not from history

        target = cfg["event_target"]
        if target is not None and target not in self._targets:
            problems.append("event_target: webhook %s is not configured; no events sent"
                            % target)
        elif target is None and any(cfg["events"].values()):
            problems.append("events are on but event_target is not set; no events sent")

        settings = cfg["mqtt_settings"]
        password = self.secrets["mqtt_password"]
        if settings is not None and password and not settings["tls"]:
            problems.append("mqtt: the password is sent unencrypted because tls is off")
        if settings is not None and password and not settings["username"]:
            problems.append("mqtt: a password is set but no username; it is not sent")
        if (settings is None) != (self._mqtt_settings is None) or settings != \
                self._mqtt_settings:
            self._stats_due = None
            self._adverts_due = None
        self._mqtt_settings = settings
        self.mqtt.apply(settings, password)
        if settings is not None:
            self.mqtt.publish_watch(self.events.watch_states(cfg["watchlist"], self._clock()))
        self._apply_problems = problems

    # ---------------------------------------------------------------- mailbox

    @staticmethod
    def _cmd_id(cmd: Any) -> re.Match[str] | None:
        cid = cmd.get("id") if isinstance(cmd, dict) else None
        return C.CMD_ID_RE.match(cid) if isinstance(cid, str) else None

    async def handle_command(self, cmd: Any) -> dict[str, Any] | None:
        """Run one `_cmd` once. Returns its recorded result, or None when the id is unusable
        or was already processed. Only the config loop calls this, one command at a time."""
        match = self._cmd_id(cmd)
        if match is None or cmd["id"] in self.processed:
            return None
        sent_at = int(match.group(1)) / 1000
        now = self._clock()
        if now - sent_at > C.CMD_MAX_AGE_S or sent_at - now > C.CMD_MAX_FUTURE_S:
            result: dict[str, Any] = _error("expired")
        else:
            try:
                result = await self._run_action(cmd)
            except Exception:
                logger.exception("a command failed")
                result = _error("internal error (see the plugin log)")
        # Remember the id before anything else can go wrong: at most once, never twice.
        self.processed = (self.processed + [cmd["id"]])[-C.MAILBOX_PROCESSED_KEPT:]
        self.results[cmd["id"]] = result
        self._result_at[cmd["id"]] = now
        self._trim_results(now)
        self._save_mailbox()
        self.write_runtime()
        return result

    async def _run_action(self, cmd: dict[str, Any]) -> dict[str, Any]:
        """The strict schema: only id, action and args; only known actions and args."""
        extra = sorted(str(k)[:40] for k in set(cmd) - _CMD_KEYS)
        if extra:
            return _error("unknown keys: " + ", ".join(extra))
        args = cmd.get("args", {})
        if not isinstance(args, dict):
            return _error("args must be an object")
        action = cmd.get("action")
        if not isinstance(action, str) or action not in _ACTION_ARGS:
            return _error("unknown action")
        unknown = sorted(str(k)[:40] for k in args if k not in _ACTION_ARGS[action])
        if unknown:
            return _error("unknown args: " + ", ".join(unknown))
        if action == "ping":
            self.pings += 1
            return _ok({"pong": True, "pings": self.pings})
        if action == "connect":
            return await self._connect(args)
        if action == "disconnect":
            return self._disconnect()
        if action == "refresh":
            return self._refresh()
        if action == "set_webhook":
            return self._set_webhook(args)
        if action == "delete_webhook":
            return self._delete_webhook(args)
        if action == "test_webhook":
            return self._test_webhook(args)
        if action == "set_mqtt_password":
            return self._set_mqtt_password(args)
        if action == "clear_mqtt_password":
            return self._clear_mqtt_password()
        return await self._test_mqtt()

    async def _connect(self, args: dict[str, Any]) -> dict[str, Any]:
        """Test the token against /api/stats; store it only if that works (R2a)."""
        token, token_id = args.get("token"), args.get("token_id")
        if not validate_token(token):
            return _error("token must be 20-200 characters of A-Z, a-z, 0-9, _ or -")
        if not validate_token_id(token_id):
            return _error("token_id must be a positive integer")
        url = self.cfg["openhop_url"]
        try:
            await asyncio.to_thread(lambda: _client(url, token).stats())
        except OpenHopAuthError as exc:
            return _error("openHop rejected the token (%s)" % exc)
        except OpenHopError as exc:
            return _error("could not reach openHop: %s" % str(exc)[:C.ERROR_MAX])
        try:
            self.tokens.save(token, token_id)
        except (TokenStoreError, ValueError) as exc:
            return _error(str(exc)[:C.ERROR_MAX])
        self._token_gen += 1
        self._backoff_s = C.UNREACHABLE_BACKOFF_S
        self._cursor = None
        self.connection.update(state="connected", token_id=token_id, error=None)
        logger.info("connected to openHop (token id %d)", token_id)
        self._request_poll()
        return _ok({"connected": True, "token_id": token_id})

    def _disconnect(self) -> dict[str, Any]:
        try:
            self.tokens.clear()
        except TokenStoreError as exc:
            return _error(str(exc)[:C.ERROR_MAX])
        self._token_gen += 1
        self._next_due = None
        self._poll_requested = False
        self.connection.update(state="disconnected", token_id=None, error=None,
                               next_poll=None)
        logger.info("disconnected from openHop")
        return _ok({"disconnected": True})

    def _refresh(self) -> dict[str, Any]:
        if self.connection["state"] == "disconnected":
            return _error("not connected")
        if (self._last_poll_mono is not None
                and self._mono() - self._last_poll_mono < C.REFRESH_MIN_S):
            return _ok({"polled": False, "reason": "too soon"})
        self._request_poll()
        return _ok({"polled": True})

    def _set_webhook(self, args: dict[str, Any]) -> dict[str, Any]:
        """B6, B13: validate, store in secrets.json, answer with name, host and last 4.
        The URL is never echoed, not even in an error."""
        name, url, fmt = args.get("name"), args.get("url"), args.get("format")
        if type(name) is not str or not C.WEBHOOK_NAME_RE.fullmatch(name):
            return _error("name must be 1-32 characters of A-Z, a-z, 0-9, space, _ or -")
        if fmt not in C.WEBHOOK_FORMATS:
            return _error("format must be discord, slack or generic")
        checked = self._url_ok(url, fmt)
        if checked is None:
            return _error({
                "discord": "url must be https://discord.com/api/webhooks/... "
                           "(or discordapp.com)",
                "slack": "url must be https://hooks.slack.com/...",
                "generic": "url must be an https address with no user, password or "
                           "fragment"}[fmt])
        hooks = dict(self.secrets["webhooks"])
        if name not in hooks and len(hooks) >= C.WEBHOOKS_MAX:
            return _error("at most %d webhooks" % C.WEBHOOKS_MAX)
        for other, hook in hooks.items():
            if other != name and hook["url"] == checked:
                return _error("that address is already saved as %s" % other)
        hooks[name] = {"url": checked, "format": fmt}
        error = self._save_secrets({**self.secrets, "webhooks": hooks})
        if error:
            return error
        logger.info("webhook %s (%s) saved", name, host_of(checked))
        return _ok({"name": name, "host": host_of(checked), "last4": checked[-4:]})

    def _delete_webhook(self, args: dict[str, Any]) -> dict[str, Any]:
        name = args.get("name")
        if type(name) is not str or name not in self.secrets["webhooks"]:
            return _error("no such webhook")
        users = [e["channel"] for e in self.cfg["relay"]["channels"] if e["target"] == name]
        if self.cfg["event_target"] == name:
            users.append("events")
        if users:
            return _error("in use by %s; change those first" % ", ".join(users))
        hooks = {k: v for k, v in self.secrets["webhooks"].items() if k != name}
        error = self._save_secrets({**self.secrets, "webhooks": hooks})
        if error:
            return error
        self._hook_counts.pop(name, None)
        logger.info("webhook %s deleted", name)
        return _ok({"deleted": True})

    def _test_webhook(self, args: dict[str, Any]) -> dict[str, Any]:
        name = args.get("name")
        if type(name) is not str or name not in self.secrets["webhooks"]:
            return _error("no such webhook")
        hook = self._targets.get(name)
        if hook is None:
            return _error("webhook %s is not usable (see problems)" % name)
        why = self.webhooks.enqueue(hook, "Mesh Bridge test", "event", event="test",
                                    embed=look.test_embed())
        if why is not None:
            self._count(name, "event", "dropped")
            return _error(why)
        return _ok({"queued": True})

    def _set_mqtt_password(self, args: dict[str, Any]) -> dict[str, Any]:
        password = args.get("password")
        if not valid_password(password):
            return _error("password must be 1-%d printable characters" % C.MQTT_PASSWORD_MAX)
        error = self._save_secrets({**self.secrets, "mqtt_password": password})
        return error or _ok({"set": True})

    def _clear_mqtt_password(self) -> dict[str, Any]:
        error = self._save_secrets({**self.secrets, "mqtt_password": None})
        return error or _ok({"cleared": True})

    async def _test_mqtt(self) -> dict[str, Any]:
        """Connect once with the current settings (enabled or not) and report."""
        settings = self.cfg["mqtt_candidate"]
        if settings is None:
            return _error("mqtt settings are incomplete or not allowed (see problems)")
        password = self.secrets["mqtt_password"]
        connected, error = await asyncio.to_thread(probe, settings, password,
                                                   self._mqtt_factory)
        return _ok({"connected": connected, "error": error})

    def _save_secrets(self, data: dict[str, Any]) -> dict[str, Any] | None:
        try:
            self.secret_store.save(data)
        except SecretStoreError as exc:
            return _error(str(exc)[:C.ERROR_MAX])
        self.secrets = data
        self._apply()
        return None

    def _load_mailbox(self) -> tuple[list[str], dict[str, Any]]:
        """mailbox.json survives restarts, so a command is not run again after one."""
        try:
            data = json.loads((self.data_dir / "mailbox.json").read_text(encoding="utf-8"))
            processed, results = data["processed"], data["results"]
            if isinstance(processed, list) and isinstance(results, dict):
                return [str(i) for i in processed][-C.MAILBOX_PROCESSED_KEPT:], results
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError):
            logger.warning("mailbox.json is unreadable; starting with an empty mailbox")
        return [], {}

    def _save_mailbox(self) -> None:
        self._write_json("mailbox.json", self._mailbox_payload())

    def _mailbox_payload(self) -> dict[str, Any]:
        return {"processed": self.processed, "results": self.results}

    # ---------------------------------------------------------------- runtime.json

    def _webhooks_payload(self) -> list[dict[str, Any]]:
        """By name and host only (B14); the URL's last 4 characters, never more."""
        rows = {row["name"]: row for row in self.webhooks.summary()}
        out = []
        for name, hook in sorted(self.secrets["webhooks"].items()):
            row = rows.get(name) or {}
            counts = self._hook_counts.get(name) or _hook_counts()
            out.append({"name": name, "host": host_of(hook["url"]), "format": hook["format"],
                        "last4": hook["url"][-4:],
                        "relay": dict(counts["relay"]), "event": dict(counts["event"]),
                        "last_ok": row.get("last_ok"), "last_error": row.get("last_error"),
                        "last_error_at": row.get("last_error_at")})
        return out

    def runtime_payload(self) -> dict[str, Any]:
        return {
            "version": __version__,
            "updated_at": self._clock(),
            "problems": self.problems,
            "manager": dict(self.manager_info),
            "connection": {**self.connection, "token_in_config": self.token_in_config,
                           "secret_in_config": self.secret_in_config},
            "webhooks": self._webhooks_payload(),
            "relay": {"channels": self.relay.stats(), "gap": self.relay_gap},
            "events": {"pending_new": self.events.pending("new_node"),
                       "last_batch_at": self.events.last_batch_at,
                       "silent": list(self.events.silent),
                       "collisions_known": len(self.events.collisions_known or ())},
            "mqtt": self.mqtt.status(),
            "mailbox": self._mailbox_payload(),
        }

    def _trim_results(self, now: float) -> None:
        """Keep mailbox results few, small and recent: runtime.json is rewritten every
        heartbeat. Oldest go first: past MAILBOX_RESULTS_KEPT, past MAILBOX_RESULTS_MAX_BYTES
        in total, or older than MAILBOX_RESULT_TTL_S."""
        def drop_oldest() -> None:
            cid = next(iter(self.results))
            del self.results[cid]
            self._result_at.pop(cid, None)
        while self.results and now - self._result_at.get(next(iter(self.results)), now) \
                > C.MAILBOX_RESULT_TTL_S:
            drop_oldest()
        while len(self.results) > C.MAILBOX_RESULTS_KEPT:
            drop_oldest()
        while self.results and len(json.dumps(self.results)) > C.MAILBOX_RESULTS_MAX_BYTES:
            drop_oldest()

    def write_runtime(self) -> None:
        self._trim_results(self._clock())
        self._write_json("runtime.json", self.runtime_payload())

    def _read_json(self, name: str) -> Any:
        try:
            return json.loads((self.data_dir / name).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            logger.warning("%s is unreadable; starting fresh", name)
            return None

    def _write_json(self, name: str, payload: dict[str, Any]) -> None:
        """Atomic: write a temp file in the same directory, then rename it over the target."""
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(prefix=f".{name}.", dir=self.data_dir)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.data_dir / name)
        except OSError as exc:
            logger.error("could not write %s: %s", name, exc.strerror or type(exc).__name__)
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass


# -------------------------------------------------------------------- fetching (a thread)


def _client(url: str, token: str) -> OpenHopClient:
    return OpenHopClient(url, token, allowed_paths=C.ALLOWED_GET_PATHS)


def _fetch(url: str, token: str, plan: dict[str, Any]) -> dict[str, Any]:
    """In a thread. Everything the plan asks for, fetched before anything is processed, so
    a failed poll changes nothing. Rows are cut to the four fields the relay uses (B19)."""
    client = _client(url, token)
    out: dict[str, Any] = {"rows": [], "gap": False, "adverts": [], "stats": None}
    if plan["packets"]:
        try:
            for page in iter_group_text(client, plan["since"], limit=C.PACKETS_LIMIT,
                                        max_pages=C.PACKETS_MAX_PAGES):
                out["rows"].extend(trim_row(row) for row in page)
        except OpenHopError as exc:
            if type(exc) is not OpenHopError or str(exc) != _TOO_MANY_PAGES:
                raise
            out["rows"], out["gap"] = [], True
    if plan["adverts"]:
        for contact_type in C.CONTACT_TYPES:
            out["adverts"].extend(client.adverts(contact_type, C.ADVERTS_HOURS))
    if plan["stats"] or plan["keepalive"]:
        out["stats"] = client.stats()
    return out


# -------------------------------------------------------------------- config parsing


def parse_config(raw: str) -> tuple[dict[str, Any], list[str], bool, bool]:
    """Validate, never raise: a bad value falls back to its default and is reported. A
    rejected value is never echoed (it could be anything, even a secret). Also says whether
    a token-like value (R2a) or a webhook address or password (B13) is anywhere in it."""
    loaded: Any = None
    problems: list[str] = []
    token_in = secret_in = False
    if raw.strip():
        try:
            loaded = json.loads(raw)
        except ValueError:
            problems.append("config.json is not valid JSON; using the defaults")
            token_in = token_like_in(_TOKEN_TEXT_RE.findall(raw))
            secret_in = any(m in raw.lower() for m in _SECRET_URL_MARKERS)
        if loaded is not None:
            token_in = token_like_in(loaded)
            secret_in = _secret_like_in(loaded)
            if not isinstance(loaded, dict):
                problems.append("config.json must be a JSON object; using the defaults")
    src: dict[str, Any] = loaded if isinstance(loaded, dict) else {}
    cfg = default_config()
    cfg.update({k: v for k, v in src.items() if k not in cfg})  # unknown keys (and _cmd) kept

    url = check_openhop_url(src.get("openhop_url", C.DEFAULT_OPENHOP_URL))
    if url is None:
        problems.append("openhop_url must be http://127.0.0.1, http://[::1] or "
                        "http://localhost with a port and no path; using "
                        + C.DEFAULT_OPENHOP_URL)
        url = C.DEFAULT_OPENHOP_URL
    cfg["openhop_url"] = url
    cfg["poll_seconds"] = _int(src, "poll_seconds", C.POLL_SECONDS_DEFAULT,
                               C.POLL_SECONDS_RANGE, problems)
    cfg["silence_hours"] = _int(src, "silence_hours", C.SILENCE_HOURS_DEFAULT,
                                C.SILENCE_HOURS_RANGE, problems)

    target = src.get("event_target")
    if target is not None and (type(target) is not str
                               or not C.WEBHOOK_NAME_RE.fullmatch(target)):
        problems.append("event_target must be a webhook name or null")
        target = None
    cfg["event_target"] = target

    events = src.get("events", {})
    if not isinstance(events, dict):
        problems.append("events must be an object")
        events = {}
    for kind in _EVENT_KINDS:
        cfg["events"][kind] = _bool(events, kind, False, problems, "events.")

    cfg["watchlist"] = _watchlist(src.get("watchlist", []), problems)
    cfg["relay"] = _relay(src.get("relay", {}), problems)
    cfg["mqtt"], cfg["mqtt_candidate"], cfg["mqtt_settings"] = _mqtt(src.get("mqtt", {}),
                                                                     problems)
    return cfg, problems, token_in, secret_in


def _secret_like_in(obj: Any) -> bool:
    """B13: a webhook address, or a non-empty value under a password-like key, anywhere."""
    stack = [obj]
    while stack:
        item = stack.pop()
        if type(item) is str:
            low = item.lower()
            if any(m in low for m in _SECRET_URL_MARKERS):
                return True
        elif isinstance(item, dict):
            for key, value in item.items():
                if (type(key) is str and _SECRET_KEY_RE.search(key) and type(value) is str
                        and value):
                    return True
                stack.append(value)
        elif isinstance(item, list):
            stack.extend(item)
    return False


def _int(src: dict, key: str, default: int, bounds: tuple[int, int], problems: list[str],
         prefix: str = "") -> int:
    value = src.get(key, default)
    low, high = bounds
    if not (type(value) is int and low <= value <= high):  # bool is not an int here
        problems.append("%s%s must be a whole number from %d to %d" % (prefix, key, low, high))
        return default
    return value


def _bool(src: dict, key: str, default: bool, problems: list[str], prefix: str = "") -> bool:
    value = src.get(key, default)
    if type(value) is not bool:
        problems.append("%s%s must be true or false" % (prefix, key))
        return default
    return value


def _watchlist(value: Any, problems: list[str]) -> list[str]:
    if not isinstance(value, list):
        problems.append("watchlist must be a list of pubkeys")
        return []
    out: list[str] = []
    bad = 0
    for item in value:
        pk = item.strip().lower() if type(item) is str else ""
        if not C.PUBKEY_RE.fullmatch(pk):
            bad += 1
        elif pk not in out:
            out.append(pk)
    if bad:
        problems.append("watchlist: %d entries are not 64-hex pubkeys; skipped" % bad)
    if len(out) > C.WATCHLIST_MAX:
        problems.append("watchlist: at most %d pubkeys; the rest are ignored"
                        % C.WATCHLIST_MAX)
        out = out[:C.WATCHLIST_MAX]
    return out


def _relay(value: Any, problems: list[str]) -> dict[str, Any]:
    out = default_config()["relay"]
    if not isinstance(value, dict):
        problems.append("relay must be an object")
        return out
    channels = value.get("channels", [])
    if not isinstance(channels, list):
        problems.append("relay.channels must be a list")
        channels = []
    seen: set[str] = set()
    for entry in channels:
        channel = entry.get("channel") if isinstance(entry, dict) else None
        target = entry.get("target") if isinstance(entry, dict) else None
        if (not isinstance(entry, dict) or set(entry) - {"channel", "target"}
                or type(channel) is not str
                or not (channel == C.PUBLIC_CHANNEL or HASHTAG_RE.fullmatch(channel))
                or type(target) is not str or not C.WEBHOOK_NAME_RE.fullmatch(target)):
            problems.append("relay.channels: each entry must be {\"channel\": \"#name\" or "
                            "\"Public\", \"target\": \"<webhook name>\"}; one skipped")
            continue
        if channel in seen:
            problems.append("relay.channels: %s is listed twice; the first is used" % channel)
            continue
        if len(out["channels"]) >= C.RELAY_CHANNELS_MAX:
            problems.append("relay.channels: at most %d; the rest are ignored"
                            % C.RELAY_CHANNELS_MAX)
            break
        seen.add(channel)
        out["channels"].append({"channel": channel, "target": target})
    marker = value.get("nobridge_marker", C.NOBRIDGE_DEFAULT)
    if not (type(marker) is str and 1 <= len(marker.strip()) <= C.NOBRIDGE_MAX
            and marker.isprintable()):
        problems.append("relay.nobridge_marker must be text of 1-%d characters"
                        % C.NOBRIDGE_MAX)
        marker = C.NOBRIDGE_DEFAULT
    out["nobridge_marker"] = marker.strip()
    blocked = value.get("blocked_senders", [])
    if not isinstance(blocked, list) or not all(
            type(b) is str and 1 <= len(b) <= C.NAME_MAX for b in blocked):
        problems.append("relay.blocked_senders must be a list of names of 1-%d characters"
                        % C.NAME_MAX)
        blocked = [b for b in blocked if type(b) is str and 1 <= len(b) <= C.NAME_MAX] \
            if isinstance(blocked, list) else []
    if len(blocked) > C.BLOCKED_SENDERS_MAX:
        problems.append("relay.blocked_senders: at most %d; the rest are ignored"
                        % C.BLOCKED_SENDERS_MAX)
        blocked = blocked[:C.BLOCKED_SENDERS_MAX]
    out["blocked_senders"] = list(blocked)
    out["relay_links"] = _bool(value, "relay_links", False, problems, "relay.")
    return out


def _mqtt(value: Any, problems: list[str]) -> tuple[dict, dict | None, dict | None]:
    """``(the mqtt section, candidate settings for test_mqtt, settings to run with)``.
    The candidate ignores ``enabled``; both are None when host or transport is not OK."""
    out = default_config()["mqtt"]
    if not isinstance(value, dict):
        problems.append("mqtt must be an object")
        return out, None, None
    out["enabled"] = _bool(value, "enabled", False, problems, "mqtt.")
    out["tls"] = _bool(value, "tls", True, problems, "mqtt.")
    out["port"] = _int(value, "port", C.MQTT_PORT_DEFAULT, (1, 65535), problems, "mqtt.")
    out["sensors_every_s"] = _int(value, "sensors_every_s", C.SENSORS_EVERY_S_DEFAULT,
                                  C.SENSORS_EVERY_S_RANGE, problems, "mqtt.")
    ok = True
    host = value.get("host", "")
    if host == "":
        ok = False
    elif not valid_host(host):
        problems.append("mqtt.host must be a host name or an IP address")
        host, ok = "", False
    out["host"] = host
    username = value.get("username", "")
    if not (type(username) is str and len(username) <= C.MQTT_USERNAME_MAX
            and username.isprintable()):
        problems.append("mqtt.username must be text of at most %d characters"
                        % C.MQTT_USERNAME_MAX)
        username = ""
    out["username"] = username
    ca_file = value.get("ca_file", "")
    if not (type(ca_file) is str and len(ca_file) <= C.CA_FILE_MAX and ca_file.isprintable()
            and (ca_file == "" or ca_file.startswith("/"))):
        problems.append("mqtt.ca_file must be an absolute path or empty")
        ca_file = ""
    out["ca_file"] = ca_file
    for key in ("base_topic", "discovery_prefix"):
        topic = value.get(key, out[key])
        if type(topic) is not str or not C.TOPIC_RE.fullmatch(topic):
            problems.append("mqtt.%s must be 1-4 levels of A-Z, a-z, 0-9, _ or -" % key)
            topic = out[key]
        out[key] = topic
    if out["base_topic"] == out["discovery_prefix"]:
        problems.append("mqtt.base_topic must differ from mqtt.discovery_prefix")
        ok = False
    if ok and not out["tls"] and not plain_allowed(host):
        problems.append("mqtt: plain MQTT (tls off) is only allowed to loopback, private "
                        "(RFC1918/ULA) or .local hosts; MQTT disabled")
        ok = False
    if out["enabled"] and not host:
        problems.append("mqtt is enabled but has no host; MQTT disabled")
    candidate = None
    if ok:
        candidate = {k: out[k] for k in ("host", "port", "tls", "username", "ca_file",
                                         "base_topic", "discovery_prefix")}
    return out, candidate, (candidate if out["enabled"] else None)


def _hook_counts() -> dict[str, dict[str, int]]:
    return {"relay": {"sent": 0, "dropped": 0}, "event": {"sent": 0, "dropped": 0}}


def _ok(result: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "result": result}


def _error(message: str) -> dict[str, Any]:
    return {"ok": False, "error": message}

