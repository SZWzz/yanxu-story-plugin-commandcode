"""Test fixtures shared by the plugin's suites.

Nothing here opens a socket: the Command Code transport is replaced by a fake
that answers from a dict, and the plugin's storage directory is a temp dir.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from plugin.main import Plugin


class FakeTransport:
    """Scriptable stand-in for ``urllib_transport``."""

    def __init__(self, responses: dict[str, Any] | None = None) -> None:
        self.responses = dict(responses or {})
        self.calls: list[dict[str, Any]] = []
        #: path -> outcomes consumed before ``responses`` applies. Each entry is
        #: either an exception (raised) or a ``(status, payload)`` tuple. Keyed by
        #: path so a parallel refresh cannot make the test order-dependent.
        self.failures: dict[str, list[Any]] = {}

    def __call__(self, url: str, headers: dict[str, str], timeout: float) -> tuple[int, Any]:
        path = "/" + url.split("://", 1)[-1].split("/", 1)[-1]
        self.calls.append({"url": url, "path": path, "headers": dict(headers), "timeout": timeout})
        queued = self.failures.get(path)
        if queued:
            outcome = queued.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        outcome = self.responses.get(path)
        if outcome is None:
            return 404, {}
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def fail(self, path: str, *outcomes: Any) -> None:
        self.failures.setdefault(path, []).extend(outcomes)

    def calls_for(self, path: str) -> list[dict[str, Any]]:
        return [call for call in self.calls if call["path"] == path]


def credit_body(*, monthly_credits: float = 12.0, below_threshold: bool = False) -> dict[str, Any]:
    return {
        "credits": {"monthlyCredits": monthly_credits, "belowThreshold": below_threshold},
        "windowLimits": {
            "fiveHour": {"used": 2.0, "cap": 10.0, "resetAt": 1_800_000_000_000, "exceeded": False},
            "weekly": {"used": 30.0, "cap": 100.0, "resetAt": 1_800_400_000_000, "exceeded": False},
        },
    }


def usage_body(*, total_monthly: float = 38.0) -> dict[str, Any]:
    return {
        "totalMonthlyCredits": total_monthly,
        "totalTokens": 1_250_000,
        "totalCost": 38.0,
        "periodStart": "2026-12-01T00:00:00Z",
        "successRate": 98,
    }


def subscription_body(*, period_end: str = "2027-01-01T00:00:00Z") -> dict[str, Any]:
    return {
        "data": {
            "status": "active",
            "currentPeriodEnd": period_end,
            "currentPeriodStart": "2026-12-01T00:00:00Z",
            "cancelAtPeriodEnd": False,
            "tier": "pro",
        }
    }


def whoami_body(*, name: str = "测试账号") -> dict[str, Any]:
    return {"user": {"name": name}}


def default_responses() -> dict[str, Any]:
    return {
        "/alpha/billing/credits": (200, credit_body()),
        "/alpha/usage/summary": (200, usage_body()),
        "/alpha/billing/subscriptions": (200, subscription_body()),
        "/alpha/whoami": (200, whoami_body()),
    }


@pytest.fixture()
def storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "storage"
    (directory / "tmp").mkdir(parents=True)
    # The host launches the worker with HOME pointing at this directory.
    monkeypatch.setenv("HOME", str(directory))
    monkeypatch.delenv("USERPROFILE", raising=False)
    for name in (
        "COMMANDCODE_API_KEY",
        "STORYIDE_COMMANDCODE_API_KEY",
        "STORYIDE_COMMAND_CODE_API_KEY",
        "COMMANDCODE_BASE_URL",
        "COMMANDCODE_TIMEOUT_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)
    return directory


@pytest.fixture()
def plugin(storage: Path) -> Plugin:
    instance = Plugin()
    instance.setup(SimpleNamespace(logger=None, host=None, plugins_dir=str(storage.parent / "package")))
    return instance


@pytest.fixture()
def transport() -> FakeTransport:
    return FakeTransport(default_responses())


def write_credentials(storage: Path, key: str) -> Path:
    target = storage / "credentials.json"
    target.write_text(json.dumps({"api_key": key}) + "\n", encoding="utf-8")
    return target
