"""Shared test helpers: a fixed clock, a service wired to the fakes, commands, runtime."""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket

from meshbridge.manager import PluginManager
from meshbridge.service import Service
from meshbridge._vendor.meshkit.token import TokenStore

NOW = 1_797_030_900.0
TOKEN = "a1b2c3d4" * 8  # openHop's shape: 64 hex chars
TOKEN_ID = 7
PASSWORD = "hunter2-Sup3r-s3cret"


class Clock:
    def __init__(self, t: float):
        self.t = t

    def __call__(self) -> float:
        return self.t


def cmd_id(offset_s: float = 0, suffix: str = "abc", now: float = NOW) -> str:
    return "c-%013d-%s" % (int((now + offset_s) * 1000), suffix)


def make(openhop, *, clock=None, mono=None, **kw) -> Service:
    kw.setdefault("manager", PluginManager(openhop.socket_path))
    kw.setdefault("allow_http_webhooks", True)
    return Service(openhop.data, clock=clock or Clock(NOW), monotonic=mono or Clock(1000.0),
                   **kw)


def write_config(openhop, **config) -> None:
    (openhop.data / "config.json").write_text(json.dumps(config))


def runtime(openhop) -> dict:
    return json.loads((openhop.data / "runtime.json").read_text())


async def run_cmd(service, action, args=None, suffix="abc", **extra):
    cmd = {"id": cmd_id(suffix=suffix, now=service._clock()), "action": action, **extra}
    if args is not None:
        cmd["args"] = args
    return await service.handle_command(cmd)


_SUFFIX = [0]


async def cmd(service, action, args=None):
    """run_cmd with a fresh id every time."""
    _SUFFIX[0] += 1
    return await run_cmd(service, action, args, suffix="s%d" % _SUFFIX[0])


async def connected(openhop, openhop_http, config=None, **kw) -> Service:
    """A service whose config points at the fake openHop and that holds a stored token."""
    write_config(openhop, openhop_url=openhop_http.url, **(config or {}))
    TokenStore(openhop.data).save(TOKEN, TOKEN_ID)
    service = make(openhop, **kw)
    await service.reload_config()
    return service


async def reconfigure(service, openhop, openhop_http, **config) -> None:
    write_config(openhop, openhop_url=openhop_http.url, **config)
    await service.reload_config()


async def add_hook(service, name, url, fmt="generic"):
    result = await cmd(service, "set_webhook", {"name": name, "url": url, "format": fmt})
    assert result["ok"], result
    return result


async def deliver(service, timeout: float = 5.0) -> None:
    """Run the webhook worker until everything queued has been tried."""
    task = asyncio.create_task(service.webhooks.run())
    try:
        await asyncio.wait_for(service.webhooks.drain(), timeout)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def closed_port_url() -> str:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    return "http://127.0.0.1:%d" % port


def pk(prefix: str, fill: str) -> str:
    return (prefix + fill * 64)[:64]


def advert(pubkey, ctype="Repeater", *, ago=600.0, name="node", first_ago=None, now=NOW):
    return {"pubkey": pubkey, "node_name": name, "is_repeater": ctype == "Repeater",
            "contact_type": ctype, "latitude": 51.5, "longitude": -0.1,
            "first_seen": now - (first_ago if first_ago is not None else ago),
            "last_seen": now - ago, "rssi": -90, "snr": 5.0, "advert_count": 3}
