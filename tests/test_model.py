from __future__ import annotations

from datetime import datetime, timedelta, timezone

from plugin.commandcode import Snapshot
from plugin.model import (
    build_dashboard,
    fmt_currency,
    fmt_duration,
    fmt_number,
    to_ms,
)

from .conftest import credit_body, subscription_body, usage_body, whoami_body

NOW = int(datetime(2026, 12, 15, 10, 0, tzinfo=timezone(timedelta(hours=8))).timestamp() * 1000)


def _snapshot(**overrides):
    credits = credit_body()
    values = {
        "credits": credits,
        "usage": usage_body(),
        "subscriptions": subscription_body()["data"],
        "whoami": whoami_body()["user"],
    }
    errors = overrides.pop("errors", {})
    values.update(overrides.pop("values", {}))
    return Snapshot(
        values=values,
        fetched_at={key: NOW for key in values},
        errors=errors,
        fingerprint="fingerprint",
    )


def test_formatting_helpers():
    assert fmt_currency(12) == "$12.00"
    assert fmt_currency(None) == "—"
    assert fmt_number(1_250_000) == "1.2M"
    assert fmt_number(950) == "950"
    assert to_ms("2027-01-01T00:00:00Z") == 1_798_761_600_000
    assert to_ms(1_800_000_000_000) == 1_800_000_000_000
    assert to_ms("not a date") is None
    assert fmt_duration(NOW + 3 * 86_400_000, NOW) == "3天0小时"
    assert fmt_duration(NOW - 1, NOW) == "已重置"


def test_the_monthly_window_is_composed_from_usage_and_remaining_credit():
    model = build_dashboard(_snapshot(), NOW)

    windows = {window["key"]: window for window in model["windows"]}
    assert windows["fiveHour"]["percent"] == 20.0
    assert windows["weekly"]["percent"] == 30.0
    assert windows["monthly"]["used"] == 38.0
    assert windows["monthly"]["cap"] == 50.0, "38 spent + 12 remaining = the period allowance"
    assert windows["monthly"]["percent"] == 76.0
    assert windows["monthly"]["reset_at"] == to_ms("2027-01-01T00:00:00Z")
    assert model["status"] == "ok"
    assert model["fetched_at"] == NOW
    assert model["daily_average"] is not None


def test_the_overrun_note_only_appears_when_credit_runs_out_before_reset():
    model = build_dashboard(_snapshot(), NOW)
    monthly = next(window for window in model["windows"] if window["key"] == "monthly")
    assert monthly["note"] is not None and "天后用完" in monthly["note"]

    plenty = credit_body(monthly_credits=500.0)
    calm = build_dashboard(_snapshot(values={"credits": plenty}), NOW)
    monthly = next(window for window in calm["windows"] if window["key"] == "monthly")
    assert monthly["note"] is None


def test_status_follows_threshold_and_exhausted_flags():
    low = build_dashboard(_snapshot(values={"credits": credit_body(below_threshold=True)}), NOW)
    assert low["status"] == "low"

    exhausted_body = credit_body()
    exhausted_body["windowLimits"]["fiveHour"]["exceeded"] = True
    out = build_dashboard(_snapshot(values={"credits": exhausted_body}), NOW)
    assert out["status"] == "out"
    assert out["exhausted"] == ["5 小时"]


def test_subscription_metadata_is_projected_without_credentials():
    model = build_dashboard(_snapshot(), NOW)
    subscription = model["subscription"]
    assert subscription["available"] is True
    assert subscription["period_end"] == to_ms("2027-01-01T00:00:00Z")
    assert subscription["status"] == "active"
    assert model["user"] == {"name": "测试账号"}


def test_errors_and_stale_are_reported_separately():
    stale = build_dashboard(_snapshot(errors={"usage": "HTTP 503"}), NOW)
    assert [row["endpoint"] for row in stale["stale"]] == ["usage"]
    assert stale["errors"] == []

    missing = build_dashboard(_snapshot(values={"credits": None}, errors={"credits": "HTTP 401"}), NOW)
    assert [row["endpoint"] for row in missing["errors"]] == ["credits"]
    assert missing["has_balance"] is False


def test_no_key_means_no_balance_and_no_errors():
    model = build_dashboard(Snapshot(), NOW)
    assert model["key_configured"] is False
    assert model["has_balance"] is False
    assert model["windows"] == []
