"""Turn a quota snapshot into the values the page renders.

The window maths follows the upstream client, which is the part worth keeping
faithful because it encodes how Command Code bills:

* the 5-hour and weekly windows come straight from ``credits.windowLimits``;
* Command Code publishes no monthly limit object — the monthly window is
  composed as ``usage.totalMonthlyCredits`` (spent this period) plus
  ``credits.monthlyCredits`` (remaining), with the reset time taken from
  ``subscription.currentPeriodEnd``;
* the warning line is only shown when this period's daily average says the
  remaining credit will run out *before* the reset.

Everything here is pure: no clock, no I/O, no HTML. ``view`` renders it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .commandcode import ENDPOINT_BY_KEY, ENDPOINTS, Snapshot

DAY_MS = 86_400_000


# ── formatting ──────────────────────────────────────────────────────────────


def to_ms(value: Any) -> int | None:
    """Normalise a timestamp: Command Code mixes epoch millis and ISO strings."""

    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value) if value > 0 else None
    if isinstance(value, str) and value.strip():
        text = value.strip().replace("Z", "+00:00")
        try:
            return int(datetime.fromisoformat(text).timestamp() * 1000)
        except ValueError:
            return None
    return None


def fmt_currency(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    return f"${value:.2f}"


def fmt_number(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    if value >= 1_000:
        return f"{value / 1_000:.1f}K"
    return str(round(value))


def _local(moment_ms: int) -> datetime:
    return datetime.fromtimestamp(moment_ms / 1000)


def fmt_day(moment_ms: int | None) -> str:
    if not moment_ms:
        return "—"
    return _local(moment_ms).strftime("%Y/%m/%d")


def fmt_datetime(moment_ms: int | None) -> str:
    if not moment_ms:
        return "—"
    return _local(moment_ms).strftime("%Y/%m/%d %H:%M:%S")


def fmt_duration(target_ms: int | None, now_ms: int) -> str:
    """How long until ``target_ms``; '已重置' once it has passed."""

    if not target_ms:
        return "—"
    if target_ms <= now_ms:
        return "已重置"
    remaining = target_ms - now_ms
    days, rest = divmod(remaining, DAY_MS)
    hours, rest = divmod(rest, 3_600_000)
    minutes = rest // 60_000
    if days:
        return f"{days}天{hours}小时"
    if hours:
        return f"{hours}小时{minutes}分"
    return f"{max(1, minutes)} 分钟"


def fmt_elapsed(since_ms: int | None, now_ms: int) -> str:
    if not since_ms:
        return "—"
    diff = now_ms - since_ms
    if diff < 0:
        return "未开始"
    days, rest = divmod(diff, DAY_MS)
    hours, rest = divmod(rest, 3_600_000)
    minutes = rest // 60_000
    if days:
        return f"{days} 天 {hours} 小时"
    if hours:
        return f"{hours} 小时 {minutes} 分"
    return f"{max(1, minutes)} 分钟"


def _fmt_reset_day(target_ms: int | None, now_ms: int) -> str:
    if not target_ms or target_ms <= now_ms:
        return ""
    day = fmt_day(target_ms)
    return "" if day == fmt_day(now_ms) else f"（{day}）"


# ── dashboard model ─────────────────────────────────────────────────────────


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _window(
    key: str,
    title: str,
    *,
    used: Any,
    cap: Any,
    reset_at: Any,
    exceeded: Any,
    now_ms: int,
    note: str | None = None,
) -> dict[str, Any]:
    used_value = _number(used) or 0.0
    cap_value = _number(cap) or (used_value if used_value > 0 else 1.0)
    if cap_value <= 0:
        cap_value = 1.0
    percent = min(100.0, (used_value / cap_value) * 100.0)
    reset_ms = to_ms(reset_at)
    return {
        "key": key,
        "title": title,
        "used": used_value,
        "cap": cap_value,
        "percent": round(percent, 1),
        "remaining": max(0.0, cap_value - used_value),
        "reset_at": reset_ms,
        "reset_in": fmt_duration(reset_ms, now_ms),
        "reset_day": _fmt_reset_day(reset_ms, now_ms),
        "exceeded": exceeded is True,
        "note": note,
        "used_text": f"{fmt_currency(used_value)} / 上限 {fmt_currency(cap_value)}",
        "remaining_text": f"剩余 {fmt_currency(max(0.0, cap_value - used_value))}",
    }


def build_dashboard(snapshot: Snapshot, now_ms: int) -> dict[str, Any]:
    credits = snapshot.value("credits") or {}
    balance = credits.get("credits") if isinstance(credits, dict) else None
    window_limits = credits.get("windowLimits") if isinstance(credits, dict) else None
    usage = snapshot.value("usage") or {}
    subscription = snapshot.value("subscriptions") or {}
    user = snapshot.value("whoami") or {}
    if not isinstance(balance, dict):
        balance = None
    if not isinstance(window_limits, dict):
        window_limits = None
    if not isinstance(usage, dict):
        usage = {}
    if not isinstance(subscription, dict):
        subscription = {}
    if not isinstance(user, dict):
        user = {}

    present = {key for key, value in snapshot.values.items() if value is not None}
    errors = [
        {
            "endpoint": key,
            "label": ENDPOINT_BY_KEY[key].label,
            "message": message,
        }
        for key, message in snapshot.errors.items()
        # An endpoint that still has a value is stale, not failed: listing it in
        # both places would make the page shout "查询失败" while showing numbers.
        if key in ENDPOINT_BY_KEY and key not in present
    ]
    stale = [
        {
            "endpoint": key,
            "label": ENDPOINT_BY_KEY[key].label,
            "message": message,
            "at": snapshot.fetched_at.get(key),
            "age": fmt_elapsed(snapshot.fetched_at.get(key), now_ms),
        }
        for key, message in snapshot.errors.items()
        if key in ENDPOINT_BY_KEY and key in present
    ]

    windows: list[dict[str, Any]] = []
    exhausted: list[str] = []
    if window_limits:
        for key, title in (("fiveHour", "5 小时窗口"), ("weekly", "每周窗口")):
            row = window_limits.get(key)
            if isinstance(row, dict):
                windows.append(_window(
                    key, title,
                    used=row.get("used"), cap=row.get("cap"),
                    reset_at=row.get("resetAt"), exceeded=row.get("exceeded"),
                    now_ms=now_ms,
                ))
                if row.get("exceeded") is True:
                    exhausted.append(title.replace("窗口", ""))

    month_used = _number(usage.get("totalMonthlyCredits"))
    month_remaining = _number(balance.get("monthlyCredits")) if balance else None
    month_cap = (
        month_used + month_remaining
        if month_used is not None and month_remaining is not None
        else None
    )
    period_start = to_ms(usage.get("periodStart"))
    period_days = (
        max(0.0, (now_ms - period_start) / DAY_MS) if period_start else None
    )
    daily_average = (
        month_used / period_days
        if month_used is not None and period_days and period_days > 0
        else None
    )

    eta_note = None
    month_reset = to_ms(subscription.get("currentPeriodEnd"))
    if (
        month_cap is not None
        and month_used is not None
        and daily_average
        and month_reset
    ):
        days_left = (month_reset - now_ms) / DAY_MS
        days_to_empty = (month_cap - month_used) / daily_average
        if days_left > 0.5 and 0 < days_to_empty < days_left:
            eta_note = f"按当前日均，约 {max(1, round(days_to_empty))} 天后用完"

    if month_cap is not None and month_used is not None:
        windows.append(_window(
            "monthly", "每月窗口",
            used=month_used, cap=month_cap,
            reset_at=month_reset,
            exceeded=bool(exhausted) or (window_limits or {}).get("exceeded") is True,
            now_ms=now_ms,
            note=eta_note,
        ))

    below_threshold = bool(balance and balance.get("belowThreshold") is True)
    limits_exceeded = bool(window_limits and window_limits.get("exceeded") is True)
    status = "out" if (exhausted or limits_exceeded) else ("low" if below_threshold else "ok")

    subscription_since = to_ms(subscription.get("createdAt")) or to_ms(
        subscription.get("currentPeriodStart")
    )
    subscription_failed = "subscriptions" in snapshot.errors
    subscription_view = {
        "available": bool(subscription),
        "failed": subscription_failed and not subscription,
        "since": subscription_since,
        "since_text": fmt_day(subscription_since),
        "elapsed": fmt_elapsed(subscription_since, now_ms),
        "period_end": month_reset,
        "period_end_text": fmt_day(month_reset),
        "cancel_at_period_end": subscription.get("cancelAtPeriodEnd") is True,
        "status": subscription.get("status"),
        "tier": subscription.get("tier") or subscription.get("plan"),
    }

    fetched = [at for at in snapshot.fetched_at.values() if isinstance(at, int)]
    return {
        "key_configured": bool(snapshot.fingerprint),
        "fetched_at": max(fetched) if fetched else None,
        "refreshing": snapshot.refreshing,
        "balance": balance,
        "window_limits": window_limits,
        "usage": usage,
        "subscription": subscription_view,
        "user": user,
        "windows": windows,
        "status": status,
        "exhausted": exhausted,
        "month_used": month_used,
        "month_cap": month_cap,
        "daily_average": daily_average,
        "period_days": period_days,
        "errors": errors,
        "stale": stale,
        "has_balance": balance is not None,
    }


STATUS_LABELS = {
    "ok": ("正常", "余额充足，所有窗口都还有余量"),
    "low": ("余额偏低", "余额已低于 Command Code 设定的提醒阈值"),
    "out": ("额度耗尽", "有窗口已用尽，需要等待重置或充值"),
}


def status_hint(level: str) -> str:
    return STATUS_LABELS.get(level, STATUS_LABELS["ok"])[1]


def build_readout_parts(model: dict[str, Any]) -> list[dict[str, Any]]:
    """Structured dock segments: label, rounded used percentage and tone."""

    windows = {str(row.get("key")): row for row in model.get("windows") or []}
    parts: list[dict[str, Any]] = []
    for key, label in (("fiveHour", "5h"), ("weekly", "周"), ("monthly", "月")):
        window = windows.get(key)
        if not window:
            continue
        used = _number(window.get("used"))
        cap = _number(window.get("cap"))
        if used is None or cap is None or cap <= 0:
            continue
        percent = min(100.0, max(0.0, used / cap * 100.0))
        rounded = int(percent + 0.5)
        tone = "error" if rounded >= 85 else "warn" if rounded >= 55 else "ok"
        parts.append({"label": label, "percent": rounded, "tone": tone})
    return parts


def build_readout(model: dict[str, Any]) -> str:
    """One-line composer readout: used percentages for the three windows.

    Matches the upstream DSH plugin's dock: ``5h 4% · 周 40% · 月 70%``.
    The balance and reset times stay in the popup/page.
    """

    parts = build_readout_parts(model)
    return " · ".join(f"{part['label']} {part['percent']}%" for part in parts) if parts else "额度 —"


def error_summary(model: dict[str, Any]) -> str:
    parts = [f"{row['label']} {row['message']}" for row in model.get("errors") or []]
    return "；".join(parts)


def endpoints_for_display() -> list[str]:
    return [endpoint.label for endpoint in ENDPOINTS]
