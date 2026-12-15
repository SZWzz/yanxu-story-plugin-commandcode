"""Command Code balance/quota reader and its cached snapshot.

Ported from ``dsh-commandcode-quota`` (MIT,
https://github.com/fuqiancheng/dsh-commandcode-quota), host half. The upstream
module registered a DSH web route that fanned out to four Command Code
endpoints on every request and aggregated them. The data rules are kept:

* four endpoints, called in parallel, each with ``Authorization: Bearer <key>``;
* a connection-level failure is retried once, a deliberate timeout is not;
* a failed endpoint falls back to its last good value for up to six hours and
  is reported as stale; an HTTP 401 is never masked by cached data;
* the snapshot is keyed by a fingerprint of the API key, so switching keys can
  never show another account's numbers;
* when every endpoint fails the payload carries a readable reason.

What changes is *when* the calls happen. The Yanxu Story plugin host answers an
HTTP route with a hard 15 s cap (``DEFAULT_ROUTE_TIMEOUT``), while Command Code's
usage / subscriptions / whoami endpoints were measured at 8-20 s upstream. So
the network work runs in a background thread and a route only ever reads the
snapshot: a slow upstream can no longer turn into a gateway timeout, and the
page keeps rendering the last good numbers with a "refreshing" marker.

The module is standard library only. The network transport is injectable so the
tests never open a socket.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_BASE_URL = "https://api.commandcode.ai"
# Command Code's usage / subscriptions / whoami endpoints were measured at
# 8-20 s. Anything below 20 s would abort requests that do eventually answer.
DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_USER_AGENT = "yanxu-story-commandcode-quota/0.1.0"

SNAPSHOT_FILE = "snapshot.json"
# A value older than this is not fit to show even as a fallback.
STALE_AFTER_MS = 6 * 60 * 60 * 1000


@dataclass(frozen=True)
class Endpoint:
    key: str
    path: str
    label: str
    # How long a value is trusted before the background refresh asks again.
    ttl_ms: int


# Balance is cheap, so it moves every three minutes; the other three are heavy
# queries and move every thirty minutes. Same split as upstream.
ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint("credits", "/alpha/billing/credits", "余额", 3 * 60 * 1000),
    Endpoint("usage", "/alpha/usage/summary", "用量", 30 * 60 * 1000),
    Endpoint("subscriptions", "/alpha/billing/subscriptions", "订阅", 30 * 60 * 1000),
    Endpoint("whoami", "/alpha/whoami", "账户", 30 * 60 * 1000),
)
ENDPOINT_BY_KEY = {endpoint.key: endpoint for endpoint in ENDPOINTS}


class TransportError(RuntimeError):
    """The request never produced an HTTP response."""

    def __init__(self, message: str, *, timed_out: bool = False) -> None:
        super().__init__(message)
        self.timed_out = timed_out


Transport = Callable[[str, dict[str, str], float], "tuple[int, Any]"]


def urllib_transport(url: str, headers: dict[str, str], timeout: float) -> tuple[int, Any]:
    """Issue one GET and decode a JSON body when there is one."""

    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed https origin
            body = response.read()
            status = int(response.status)
    except urllib.error.HTTPError as exc:  # a 4xx/5xx that still has a body
        body = exc.read() if hasattr(exc, "read") else b""
        status = int(exc.code)
    except TimeoutError as exc:
        raise TransportError(f"请求超时（{timeout:.0f}s）", timed_out=True) from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise TransportError(f"请求超时（{timeout:.0f}s）", timed_out=True) from exc
        raise TransportError(f"{type(exc.reason).__name__}: {exc.reason}") from exc
    except OSError as exc:
        raise TransportError(f"{type(exc).__name__}: {exc}") from exc

    payload: Any = None
    if body:
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = None
    return status, payload


def key_fingerprint(api_key: str) -> str:
    """Short, non-reversible tag stored next to the snapshot.

    The snapshot never contains the key itself; the fingerprint only makes sure
    a key change cannot reuse the previous account's numbers.
    """

    return hashlib.sha256(str(api_key).encode("utf-8")).hexdigest()[:16]


@dataclass
class Snapshot:
    """Last known values for the four endpoints, plus what is wrong with them."""

    values: dict[str, Any] = field(default_factory=dict)
    fetched_at: dict[str, int] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    fingerprint: str = ""
    refreshing: bool = False

    def value(self, key: str) -> Any:
        return self.values.get(key)

    def age_ms(self, key: str, now_ms: int) -> int | None:
        at = self.fetched_at.get(key)
        return None if at is None else max(0, now_ms - at)

    def as_dict(self) -> dict[str, Any]:
        return {
            "fingerprint": self.fingerprint,
            "values": self.values,
            "fetched_at": self.fetched_at,
            "errors": self.errors,
        }


class QuotaSnapshotStore:
    """Owns the snapshot, the refresh thread and its on-disk copy."""

    def __init__(
        self,
        storage_dir: str | Path,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        transport: Transport | None = None,
        now: Callable[[], float] = time.time,
        logger: Any = None,
    ) -> None:
        self.storage_dir = Path(storage_dir)
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.transport: Transport = transport or urllib_transport
        self.now = now
        self.logger = logger
        self._lock = threading.Lock()
        self._refresh_lock = threading.Lock()
        self._snapshot = Snapshot()
        self._api_key = ""
        self._thread: threading.Thread | None = None

    # ── state ────────────────────────────────────────────────────────────

    def now_ms(self) -> int:
        return int(self.now() * 1000)

    @property
    def api_key(self) -> str:
        return self._api_key

    def configure(self, api_key: str) -> None:
        """Install (or clear) the key; a different key discards prior values."""

        api_key = str(api_key or "").strip()
        with self._lock:
            if api_key == self._api_key:
                return
            self._api_key = api_key
            if not api_key:
                self._snapshot = Snapshot()
                return
            fingerprint = key_fingerprint(api_key)
            if self._snapshot.fingerprint == fingerprint:
                return
            self._snapshot = Snapshot(fingerprint=fingerprint)
            self._hydrate(fingerprint)

    def snapshot(self) -> Snapshot:
        with self._lock:
            return Snapshot(
                values=dict(self._snapshot.values),
                fetched_at=dict(self._snapshot.fetched_at),
                errors=dict(self._snapshot.errors),
                fingerprint=self._snapshot.fingerprint,
                refreshing=self._thread is not None and self._thread.is_alive(),
            )

    # ── refresh ─────────────────────────────────────────────────────────

    def due(self, *, force: bool = False) -> list[Endpoint]:
        now_ms = self.now_ms()
        with self._lock:
            snapshot = self._snapshot
            result = []
            for endpoint in ENDPOINTS:
                if force:
                    result.append(endpoint)
                    continue
                age = snapshot.age_ms(endpoint.key, now_ms)
                if age is None or age >= endpoint.ttl_ms:
                    result.append(endpoint)
        return result

    def request_refresh(self, *, force: bool = False) -> bool:
        """Start a refresh in the background; return True when one was started.

        Routes call this and return immediately, so a slow upstream never blocks
        the HTTP response the host waits on.
        """

        if not self._api_key:
            return False
        if not self.due(force=force):
            return False
        with self._refresh_lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            thread = threading.Thread(
                target=self._refresh_safely,
                kwargs={"force": force},
                name="commandcode-quota-refresh",
                daemon=True,
            )
            self._thread = thread
            thread.start()
            return True

    def wait_for_refresh(self, timeout: float | None = None) -> None:
        """Testing hook; production code never waits on the refresh thread."""

        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def _refresh_safely(self, *, force: bool) -> None:
        try:
            self.refresh(force=force)
        except Exception as exc:  # a background thread must never kill the worker
            self._log(f"refresh failed: {type(exc).__name__}: {exc}")

    def refresh(self, *, force: bool = False) -> None:
        """Fetch every due endpoint, then persist. Safe to call from tests."""

        if not self._api_key:
            return
        with self._lock:
            fingerprint = self._snapshot.fingerprint
        endpoints = self.due(force=force)
        if not endpoints:
            return

        results: dict[str, tuple[int, Any] | TransportError] = {}
        threads: list[threading.Thread] = []

        def run(endpoint: Endpoint) -> None:
            results[endpoint.key] = self._fetch(endpoint)

        for endpoint in endpoints:
            thread = threading.Thread(target=run, args=(endpoint,), daemon=True)
            thread.start()
            threads.append(thread)
        for thread in threads:
            thread.join()

        now_ms = self.now_ms()
        with self._lock:
            if self._snapshot.fingerprint != fingerprint:
                return  # the key changed while the requests were in flight
            for endpoint in endpoints:
                result = results.get(endpoint.key)
                if result is None:
                    continue
                if isinstance(result, TransportError):
                    self._record_failure(endpoint, f"请求失败：{result}", now_ms, timed_out=result.timed_out)
                    continue
                status, payload = result
                if status == 401:
                    # A bad key is not a transient failure: cached numbers would
                    # claim the account is fine while every call is refused.
                    self._snapshot.values.pop(endpoint.key, None)
                    self._snapshot.fetched_at.pop(endpoint.key, None)
                    self._snapshot.errors[endpoint.key] = "API key 无效或无权限（HTTP 401）"
                    continue
                if status != 200 or payload is None:
                    self._record_failure(endpoint, f"HTTP {status}", now_ms)
                    continue
                value = self._apply(endpoint.key, payload)
                if value is None:
                    self._record_failure(endpoint, "返回内容无法识别", now_ms)
                    continue
                self._snapshot.values[endpoint.key] = value
                self._snapshot.fetched_at[endpoint.key] = now_ms
                self._snapshot.errors.pop(endpoint.key, None)
        self._persist()

    def _record_failure(self, endpoint: Endpoint, message: str, now_ms: int, *, timed_out: bool = False) -> None:
        # A timed-out request is not retried (upstream behaviour: the server is
        # already slow, a second round only makes the panel older); a connection
        # failure is retried inside ``_fetch``.
        del timed_out
        previous = self._snapshot.errors.get(endpoint.key)
        self._snapshot.errors[endpoint.key] = message
        if previous != message:
            self._log(f"{endpoint.key}: {message}")
        if endpoint.key not in self._snapshot.values:
            return
        at = self._snapshot.fetched_at.get(endpoint.key)
        if at is not None and now_ms - at > STALE_AFTER_MS:
            self._snapshot.values.pop(endpoint.key, None)
            self._snapshot.fetched_at.pop(endpoint.key, None)

    def _fetch(self, endpoint: Endpoint) -> tuple[int, Any] | TransportError:
        url = f"{self.base_url}{endpoint.path}"
        headers = {
            "authorization": f"Bearer {self._api_key}",
            "accept": "application/json",
            "user-agent": DEFAULT_USER_AGENT,
        }
        try:
            return self.transport(url, headers, self.timeout_seconds)
        except TransportError as exc:
            if exc.timed_out:
                return exc
            try:  # connection-level hiccup: one retry
                return self.transport(url, headers, self.timeout_seconds)
            except TransportError as retry:
                return retry
        except Exception as exc:  # a broken transport must not escape the thread
            return TransportError(f"{type(exc).__name__}: {exc}")

    @staticmethod
    def _apply(key: str, payload: Any) -> Any:
        """Normalise one endpoint's body to the shape the view reads."""

        if not isinstance(payload, dict):
            return None
        if key == "credits":
            if "credits" not in payload and "windowLimits" not in payload:
                return None
            return {
                "credits": payload.get("credits"),
                "windowLimits": payload.get("windowLimits"),
            }
        if key == "usage":
            return payload
        if key == "subscriptions":
            data = payload.get("data")
            return data if isinstance(data, dict) else None
        if key == "whoami":
            user = payload.get("user")
            return user if isinstance(user, dict) else None
        return payload

    # ── persistence ─────────────────────────────────────────────────────

    def _snapshot_path(self) -> Path:
        return self.storage_dir / SNAPSHOT_FILE

    def _hydrate(self, fingerprint: str) -> None:
        """Restore a snapshot across a worker restart, same key only."""

        try:
            payload = json.loads(self._snapshot_path().read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            return
        if not isinstance(payload, dict) or payload.get("fingerprint") != fingerprint:
            return
        values = payload.get("values")
        fetched_at = payload.get("fetched_at")
        if not isinstance(values, dict) or not isinstance(fetched_at, dict):
            return
        now_ms = self.now_ms()
        for endpoint in ENDPOINTS:
            value = values.get(endpoint.key)
            at = fetched_at.get(endpoint.key)
            if value is None or not isinstance(at, int):
                continue
            if now_ms - at > STALE_AFTER_MS:
                continue
            self._snapshot.values[endpoint.key] = value
            self._snapshot.fetched_at[endpoint.key] = at

    def _persist(self) -> None:
        with self._lock:
            snapshot = self._snapshot
            if not snapshot.fingerprint:
                return
            payload = {
                "fingerprint": snapshot.fingerprint,
                "saved_at": self.now_ms(),
                "values": snapshot.values,
                "fetched_at": snapshot.fetched_at,
            }
        try:
            self.storage_dir.mkdir(parents=True, exist_ok=True)
            target = self._snapshot_path()
            temporary = target.with_suffix(".json.tmp")
            temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.chmod(temporary, 0o600)
            os.replace(temporary, target)
        except OSError as exc:
            self._log(f"cannot persist snapshot: {exc}")

    def _log(self, message: str) -> None:
        logger = self.logger
        target = getattr(logger, "info", None)
        if callable(target):
            target(message)
