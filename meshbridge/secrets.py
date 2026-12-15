"""Third-party secrets at rest (docs/DESIGN.md, B13-B14): ``<data>/secrets.json``.

``{"webhooks": {"<name>": {"url", "format"}}, "mqtt_password": "..."|null}``. A webhook URL
carries its own credential, so the whole file is treated like the openHop token: the data
directory is made 0700, the file is 0600, written through a temp file created
O_CREAT|O_EXCL|O_NOFOLLOW and renamed over the old one, and read with O_NOFOLLOW. Only the
service's ``_cmd`` handlers write it. No message built here contains a secret or a path.
"""

from __future__ import annotations

import errno
import json
import os
import re
import secrets as _random
import stat
from pathlib import Path
from typing import Any

from .constants import (
    MQTT_PASSWORD_MAX, SECRETS_FILE, SECRETS_FILE_MAX_BYTES, WEBHOOK_FORMATS,
    WEBHOOK_NAME_RE, WEBHOOKS_MAX,
)

_TMP_RE = re.compile(re.escape(f".{SECRETS_FILE}.") + r"[0-9a-f]{16}\.tmp")
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
URL_MAX = 500


class SecretStoreError(Exception):
    """A short message, safe to show in the UI (never a secret or a path)."""


def empty() -> dict[str, Any]:
    return {"webhooks": {}, "mqtt_password": None}


def valid_password(value: Any) -> bool:
    """1-200 printable characters (no controls, so it cannot break a log line or a form)."""
    return (type(value) is str and 1 <= len(value) <= MQTT_PASSWORD_MAX
            and value.isprintable())


class SecretStore:
    """``<data_dir>/secrets.json``. Not shared between threads (the service uses it from its
    event loop only)."""

    def __init__(self, data_dir: Path | str):
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / SECRETS_FILE
        # Why the last load() fell back to empty for a file that exists; None when it worked
        # or there was no file. Shown as a problem.
        self.problem: str | None = None

    def __repr__(self) -> str:
        return f"SecretStore({str(self.data_dir)!r})"

    def load(self) -> dict[str, Any]:
        """The secrets; empty() when there is no file, or (with ``problem`` set) when the
        file is a symlink, not a regular file, not ours, wider than 0600, too large or not
        valid. Such a file is left in place and never used."""
        self.problem = None
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | _O_CLOEXEC)
        except FileNotFoundError:
            return empty()
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.EMLINK):
                return self._refuse("secrets file is a symlink; refused")
            return self._refuse("secrets file is unreadable")
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                return self._refuse("secrets file is not a regular file; refused")
            if st.st_uid != os.getuid():
                return self._refuse("secrets file is not owned by this user; refused")
            if stat.S_IMODE(st.st_mode) & ~0o600:
                return self._refuse("secrets file permissions are wider than 0600; refused")
            raw = _read_all(fd, SECRETS_FILE_MAX_BYTES + 1)
        except OSError:
            return self._refuse("secrets file is unreadable")
        finally:
            os.close(fd)
        if len(raw) > SECRETS_FILE_MAX_BYTES:
            return self._refuse("secrets file is too large; refused")
        data = _parse(raw)
        if data is None:
            return self._refuse("secrets file is not valid")
        return data

    def _refuse(self, problem: str) -> dict[str, Any]:
        self.problem = problem
        return empty()

    def save(self, data: dict[str, Any]) -> None:
        """Write ``data`` atomically, 0600, in a 0700 directory. Raises SecretStoreError."""
        if _check(data) is None:
            raise SecretStoreError("invalid secrets")
        body = json.dumps(data, separators=(",", ":"), sort_keys=True).encode("utf-8")
        if len(body) > SECRETS_FILE_MAX_BYTES:
            raise SecretStoreError("too many secrets")
        try:
            os.chmod(self.data_dir, 0o700)
        except OSError:
            raise SecretStoreError("could not restrict the data directory") from None
        self._sweep_temps()
        tmp = self.data_dir / f".{SECRETS_FILE}.{_random.token_hex(8)}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | _O_CLOEXEC
        try:
            fd = os.open(tmp, flags, 0o600)
        except OSError:
            raise SecretStoreError("could not create the secrets file") from None
        try:
            try:
                os.fchmod(fd, 0o600)  # exact, whatever the umask
                view = memoryview(body)
                while view:
                    view = view[os.write(fd, view):]
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(tmp, self.path)  # replaces a symlink there, never follows it
        except BaseException as exc:
            _unlink_quietly(tmp)
            if not isinstance(exc, Exception):
                raise
            raise SecretStoreError("could not write the secrets file") from None
        self.problem = None
        self._fsync_dir()

    def _sweep_temps(self) -> None:
        try:
            names = os.listdir(self.data_dir)
        except OSError:
            return
        for name in names:
            if _TMP_RE.fullmatch(name):
                _unlink_quietly(self.data_dir / name)

    def _fsync_dir(self) -> None:
        try:
            fd = os.open(self.data_dir, os.O_RDONLY | _O_CLOEXEC)
        except OSError:
            return
        try:
            os.fsync(fd)
        except OSError:
            pass
        finally:
            os.close(fd)


def _check(obj: Any) -> dict[str, Any] | None:
    """``obj`` if it has exactly the secrets shape, else None. URLs are checked against
    their format by the service (B6), not here."""
    if not isinstance(obj, dict) or set(obj) != {"webhooks", "mqtt_password"}:
        return None
    hooks, password = obj["webhooks"], obj["mqtt_password"]
    if not isinstance(hooks, dict) or len(hooks) > WEBHOOKS_MAX:
        return None
    for name, hook in hooks.items():
        if type(name) is not str or not WEBHOOK_NAME_RE.fullmatch(name):
            return None
        if not isinstance(hook, dict) or set(hook) != {"url", "format"}:
            return None
        if type(hook["url"]) is not str or not 1 <= len(hook["url"]) <= URL_MAX:
            return None
        if hook["format"] not in WEBHOOK_FORMATS:
            return None
    if password is not None and not valid_password(password):
        return None
    return obj


def _parse(raw: bytes) -> dict[str, Any] | None:
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return _check(obj)


def _read_all(fd: int, limit: int) -> bytes:
    buf = bytearray()
    while len(buf) < limit:
        chunk = os.read(fd, limit - len(buf))
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)


def _unlink_quietly(path: Path) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass
