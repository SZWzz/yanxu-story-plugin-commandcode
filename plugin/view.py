"""Server-rendered HTML for the quota page.

The host loads a plugin page inside ``<iframe sandbox="allow-scripts">``: an
opaque origin with no cookies, no storage, and — because the host's response
carries ``connect-src 'none'`` — no way to fetch its own JSON route. Forms are
blocked too (the sandbox does not grant ``allow-forms``).

So the page is rendered on the server from the snapshot and refreshed by
navigation: a plain link or the conditional ``<meta http-equiv="refresh">``.
That is also why there is no client-side rounding or window maths here — every
number arrives finished from ``model.build_dashboard``.

Only the theme is negotiated in the browser: an inline script posts
``{type: 'plugin:request', action: 'get_theme'}`` to the host, which answers with
the resolved theme. Style and script are inline (allowed by the page CSP) and
nothing is loaded from the network.
"""

from __future__ import annotations

import json
from html import escape
from typing import Any

from .model import STATUS_LABELS, error_summary, fmt_currency, fmt_datetime, fmt_number

PLUGIN_ID = "commandcode_quota"
PAGE_PATH = f"/api/plugins/{PLUGIN_ID}/pages/overview/index.html"

_CSS = """
:root {
  color-scheme: light;
  --bg: #ffffff;
  --surface: #f7f7f8;
  --surface-2: #fbfbfc;
  --ink: #1f2328;
  --ink-2: #4b5563;
  --ink-3: #6b7280;
  --line: #e6e7ea;
  --accent: #6a9bcc;
  --ok: #16a34a;
  --warn: #d97706;
  --err: #dc2626;
}
html[data-theme="dark"] {
  color-scheme: dark;
  --bg: #1d1e20;
  --surface: #26272a;
  --surface-2: #2c2d31;
  --ink: #f3f4f6;
  --ink-2: #cbd1d8;
  --ink-3: #9aa2ac;
  --line: #383a3f;
  --accent: #7fb0dd;
  --ok: #34d399;
  --warn: #fbbf24;
  --err: #f87171;
}
@media (prefers-color-scheme: dark) {
  html:not([data-theme]) {
    color-scheme: dark;
    --bg: #1d1e20;
    --surface: #26272a;
    --surface-2: #2c2d31;
    --ink: #f3f4f6;
    --ink-2: #cbd1d8;
    --ink-3: #9aa2ac;
    --line: #383a3f;
    --accent: #7fb0dd;
    --ok: #34d399;
    --warn: #fbbf24;
    --err: #f87171;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0;
  padding: 24px clamp(16px, 4vw, 40px) 40px;
  background: var(--bg);
  color: var(--ink);
  font: 14px/1.55 -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC",
    "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
  -webkit-font-smoothing: antialiased;
}
main { max-width: 880px; margin: 0 auto; }
.bar { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; }
h1 { margin: 0; font-size: 18px; font-weight: 650; letter-spacing: -0.01em; }
.sub { margin: 4px 0 0; color: var(--ink-3); font-size: 12px; }
.link { color: var(--accent); text-decoration: none; }
.link:hover { text-decoration: underline; }
.pill {
  display: inline-flex; align-items: center; gap: 6px;
  padding: 3px 10px; border-radius: 999px; font-size: 12px; font-weight: 600;
  white-space: nowrap; border: 1px solid transparent;
}
.pill::before { content: ""; width: 6px; height: 6px; border-radius: 50%; background: currentColor; }
.pill--ok { color: var(--ok); background: color-mix(in srgb, var(--ok) 12%, transparent); border-color: color-mix(in srgb, var(--ok) 34%, transparent); }
.pill--low { color: var(--warn); background: color-mix(in srgb, var(--warn) 14%, transparent); border-color: color-mix(in srgb, var(--warn) 38%, transparent); }
.pill--out { color: var(--err); background: color-mix(in srgb, var(--err) 14%, transparent); border-color: color-mix(in srgb, var(--err) 38%, transparent); }
.card {
  margin-top: 16px; padding: 16px 18px; border-radius: 12px;
  background: var(--surface-2); border: 1px solid var(--line);
}
.hero-label { margin: 0; color: var(--ink-3); font-size: 12px; }
.hero-value {
  margin: 2px 0 0; font-size: 34px; line-height: 1.1; font-weight: 700;
  letter-spacing: -0.02em; font-variant-numeric: tabular-nums;
}
.meta { margin: 5px 0 0; color: var(--ink-3); font-size: 12px; font-variant-numeric: tabular-nums; }
.windows { display: grid; gap: 12px; margin-top: 16px; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); }
.window { padding: 13px 15px 14px; border-radius: 12px; background: var(--surface); border: 1px solid var(--line); }
.window-head { display: flex; align-items: baseline; justify-content: space-between; gap: 10px; }
.window-title { font-size: 13px; font-weight: 600; color: var(--ink-2); }
.window-pct { font-size: 17px; font-weight: 700; font-variant-numeric: tabular-nums; letter-spacing: -0.01em; }
.badge-out { margin-left: 6px; font-size: 11px; font-weight: 700; color: var(--err); }
.track { height: 7px; margin: 10px 0 9px; border-radius: 999px; background: color-mix(in srgb, var(--ink) 10%, transparent); overflow: hidden; }
.fill { height: 100%; border-radius: 999px; }
.window-line { margin: 2px 0 0; color: var(--ink-3); font-size: 11.5px; font-variant-numeric: tabular-nums; }
.window-note { margin: 6px 0 0; color: var(--warn); font-size: 11.5px; }
.alert { margin-top: 14px; padding: 10px 13px; border-radius: 10px; font-size: 12px; line-height: 1.6; }
.alert--err { color: var(--err); background: color-mix(in srgb, var(--err) 10%, transparent); border: 1px solid color-mix(in srgb, var(--err) 30%, transparent); }
.alert--warn { color: var(--warn); background: color-mix(in srgb, var(--warn) 10%, transparent); border: 1px solid color-mix(in srgb, var(--warn) 30%, transparent); }
.alert--muted { color: var(--ink-3); background: var(--surface); border: 1px solid var(--line); }
code, pre { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 11.5px; }
pre { margin: 8px 0 0; padding: 10px 12px; overflow-x: auto; border-radius: 8px; background: var(--surface); border: 1px solid var(--line); color: var(--ink-2); }
.foot { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px; margin-top: 18px; padding-top: 12px; border-top: 1px solid var(--line); color: var(--ink-3); font-size: 11.5px; }
h2 { margin: 0 0 6px; font-size: 14px; font-weight: 650; }
.setup p { margin: 6px 0 0; color: var(--ink-2); font-size: 12.5px; }
.skeleton { margin-top: 16px; }
.skeleton span { display: block; height: 10px; margin: 10px 0; border-radius: 6px; background: color-mix(in srgb, var(--ink) 8%, transparent); }
"""

_THEME_SCRIPT = """
(function () {
  function apply(theme) {
    if (theme === "dark" || theme === "light") {
      document.documentElement.setAttribute("data-theme", theme);
    }
  }
  var requested = false;
  function ask() {
    if (requested) return;
    requested = true;
    try {
      window.parent.postMessage(
        { type: "plugin:request", id: "theme", action: "get_theme" },
        "*"
      );
    } catch (error) {
      /* the bridge is best-effort; the CSS prefers-color-scheme fallback stands */
    }
  }
  window.addEventListener("message", function (event) {
    var data = event.data;
    if (!data || data.type !== "plugin:response" || data.id !== "theme") return;
    if (data.ok && data.result && data.result.theme) apply(data.result.theme);
  });
  ask();
})();
"""


def _refresh_interval(model: dict[str, Any]) -> int:
    """How soon the page should reload itself.

    A page that is waiting on data or showing a stale value comes back quickly;
    a settled page only needs to catch the next background refresh.
    """

    if model.get("refreshing") or not model.get("has_balance"):
        return 15
    if model.get("errors") or model.get("stale"):
        return 60
    return 300


def _bar_color(percent: float, exceeded: bool) -> str:
    if exceeded or percent >= 85:
        return "var(--err)"
    if percent >= 55:
        return "var(--warn)"
    return "var(--accent)"


def _window_card(window: dict[str, Any]) -> str:
    percent = float(window.get("percent") or 0)
    exceeded = bool(window.get("exceeded"))
    color = _bar_color(percent, exceeded)
    badge = '<span class="badge-out">已用尽</span>' if exceeded else ""
    note = ""
    if window.get("note"):
        note = f'<p class="window-note">⚠ {escape(str(window["note"]))}</p>'
    reset = escape(str(window.get("reset_in") or "—"))
    reset_day = escape(str(window.get("reset_day") or ""))
    return f"""
      <article class="window">
        <div class="window-head">
          <span class="window-title">{escape(str(window.get("title") or ""))}{badge}</span>
          <span class="window-pct">{percent:.1f}%</span>
        </div>
        <div class="track"><div class="fill" style="width: {max(0.0, min(100.0, percent)):.1f}%; background: {color};"></div></div>
        <p class="window-line">{escape(str(window.get("used_text") or ""))}</p>
        <p class="window-line">{escape(str(window.get("remaining_text") or ""))} · 重置 {reset}{reset_day}</p>{note}
      </article>"""


def _setup_section(credential_file: str) -> str:
    example = json.dumps({"api_key": "<你的 Command Code API Key>"}, ensure_ascii=False, indent=2)
    return f"""
    <section class="card setup">
      <h2>还没有配置 API Key</h2>
      <p>这个插件用 Command Code 的账户接口读取余额和额度，需要一枚 Command Code API Key。
         它只保存在插件自己的私有目录里（权限 0600），不会进入项目数据库、备份或导出。</p>
      <p>把下面这个文件写好，页面下一次刷新就会开始拉取：</p>
      <pre>{escape(credential_file)}</pre>
      <pre>{escape(example)}</pre>
      <p>命令行一次写完（替换成你的 key）：</p>
      <pre>mkdir -p {escape(str(credential_file.rsplit('/', 1)[0]))}
printf '%s\\n' '{{"api_key": "cc-…"}}' &gt; {escape(credential_file)}
chmod 600 {escape(credential_file)}</pre>
      <p>如果宿主以后开放凭据读取接口（<code>provider.credential</code>），这个插件会优先用它，
         那时不需要再手写文件。</p>
    </section>"""


def render_page(
    model: dict[str, Any],
    *,
    credential_file: str,
    plugin_id: str = PLUGIN_ID,
    now_ms: int = 0,
    message: str | None = None,
    refresh_interval: int | None = None,
) -> str:
    status = str(model.get("status") or "ok")
    label, hint = STATUS_LABELS.get(status, STATUS_LABELS["ok"])
    interval = refresh_interval if refresh_interval is not None else _refresh_interval(model)
    theme_script = f"<script>{_THEME_SCRIPT}</script>"

    alert_rows: list[str] = []
    if message:
        alert_rows.append(f'<div class="alert alert--muted">{escape(message)}</div>')
    if model.get("errors"):
        reason = error_summary(model) or "上游接口没有返回数据"
        alert_rows.append(
            '<div class="alert alert--err">额度查询失败：'
            f"{escape(reason)}</div>"
        )
    if model.get("stale"):
        names = "、".join(escape(str(row.get("label"))) for row in model["stale"])
        alert_rows.append(
            f'<div class="alert alert--muted">⏱ {names} 本次没有取到新数据，'
            "下面显示的是上次成功获取的值。</div>"
        )
    subscription = model.get("subscription") or {}
    if subscription.get("cancel_at_period_end"):
        alert_rows.append(
            '<div class="alert alert--warn">⚠ 订阅将于 '
            f"{escape(str(subscription.get('period_end_text') or '—'))} 到期，不再续费。</div>"
        )

    if not model.get("key_configured"):
        body = _setup_section(credential_file)
    elif not model.get("has_balance"):
        failure = error_summary(model or {})
        detail = (
            f"上游返回：{escape(failure)}"
            if failure
            else "还没有拿到余额数据；后台正在重试，页面会自动刷新。"
        )
        body = f"""
    <div class="alert alert--err">{detail}</div>
    <section class="card skeleton" aria-busy="true">
      <span style="width: 42%"></span>
      <span style="width: 68%"></span>
      <span style="width: 55%"></span>
    </section>"""
    else:
        balance = model.get("balance") or {}
        usage = model.get("usage") or {}
        user = model.get("user") or {}
        windows = "".join(_window_card(window) for window in model.get("windows") or [])
        period_text = ""
        periods = model.get("period_days")
        if isinstance(periods, (int, float)) and periods >= 1:
            period_text = f"　本周期 {int(periods)} 天"
        subscription_line = (
            f"订阅开通 {escape(str(subscription.get('since_text') or '—'))}，"
            f"已 {escape(str(subscription.get('elapsed') or '—'))}"
            if subscription.get("since")
            else (
                "订阅接口本次未响应"
                if subscription.get("failed")
                else "订阅信息暂不可用"
            )
        )
        refreshed = model.get("refreshing")
        refreshing_note = (
            '<span class="alert alert--muted" style="margin:0;padding:2px 8px;">更新中…</span>'
            if refreshed
            else ""
        )
        body = f"""
    <section class="card">
      <p class="hero-label">本月剩余</p>
      <p class="hero-value">{escape(fmt_currency((balance or {}).get("monthlyCredits")))}</p>
      <p class="meta">总消耗 {escape(fmt_currency(usage.get("totalCost")))}　Tokens {escape(fmt_number(usage.get("totalTokens")))}</p>
      <p class="meta">日均 {escape(fmt_currency(model.get("daily_average")) if model.get("daily_average") is not None else '—')}{period_text}</p>
      <p class="meta">{subscription_line}</p>
    </section>
    <section class="windows">{windows}</section>
    <div class="foot">
      <span>{escape(str((user or {}).get("name") or ""))} {refreshing_note}</span>
      <span>数据时间 {escape(fmt_datetime(model.get("fetched_at")))}</span>
    </div>"""

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="{interval}">
<title>Command Code 额度 · {escape(label)}</title>
<style>{_CSS}</style>
</head>
<body>
<main>
  <header class="bar">
    <div>
      <h1>Command Code 额度</h1>
      <p class="sub">{escape(hint)} · <a class="link" href="?refresh=1">立即刷新</a></p>
    </div>
    <span class="pill pill--{escape(status)}">{escape(label)}</span>
  </header>
  {''.join(alert_rows)}
  {body}
</main>
{theme_script}
</body>
</html>"""


def render_missing_route() -> str:
    return (
        "<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<title>页面不存在</title></head><body style=\"font-family: sans-serif; padding: 24px;\">"
        "<p>这个插件页面不存在。</p></body></html>"
    )
