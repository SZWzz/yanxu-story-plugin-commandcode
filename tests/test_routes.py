from __future__ import annotations

import json
import stat

from fastapi import FastAPI
from fastapi.testclient import TestClient

from .conftest import credit_body, default_responses, subscription_body, usage_body, whoami_body


def _client(plugin) -> TestClient:
    app = FastAPI()
    app.include_router(plugin.get_routes())
    return TestClient(app)


def _inject_transport(plugin, transport) -> None:
    plugin.quota.transport = transport
    plugin.quota.base_url = "https://mock.invalid"
    plugin.quota.timeout_seconds = 5


def test_the_page_renders_a_server_side_dashboard(plugin, transport, storage):
    _inject_transport(plugin, transport)
    client = _client(plugin)

    saved = client.post("/credentials", json={"api_key": "fixture-key"})
    assert saved.status_code == 200
    plugin.quota.wait_for_refresh(5)

    page = client.get("/pages/overview/index.html")
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    html = page.text
    for expected in ("$12.00", "5 小时窗口", "每周窗口", "每月窗口", "测试账号", "76.0%"):
        assert expected in html, expected
    assert "fixture-key" not in html
    # No external resources: the page CSP (`default-src 'none'`) would refuse them.
    assert "http://" not in html and "https://" not in html
    assert "立即刷新" in html


def test_the_dashboard_json_is_available_for_api_consumers(plugin, transport, storage):
    _inject_transport(plugin, transport)
    plugin.save_credential("fixture-key")
    plugin.quota.wait_for_refresh(5)
    client = _client(plugin)

    payload = client.get("/dashboard").json()

    assert payload["ok"] is True
    assert payload["key_configured"] is True
    assert payload["key_source"] == "file"
    assert [window["key"] for window in payload["windows"]] == ["fiveHour", "weekly", "monthly"]
    assert payload["balance"]["monthlyCredits"] == 12.0
    assert payload["raw"]["whoami"]["name"] == "测试账号"
    assert "fixture-key" not in json.dumps(payload)


def test_saving_a_credential_writes_a_private_file(plugin, transport, storage):
    _inject_transport(plugin, transport)
    client = _client(plugin)

    response = client.post("/credentials", json={"api_key": "  fixture-key  "})

    assert response.status_code == 200
    target = storage / "credentials.json"
    assert json.loads(target.read_text(encoding="utf-8")) == {"api_key": "fixture-key"}
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    listed = client.get("/credentials").json()
    assert listed["configured"] is True
    assert listed["file"] == str(target)


def test_a_blank_or_malformed_key_is_refused(plugin, transport):
    _inject_transport(plugin, transport)
    client = _client(plugin)

    assert client.post("/credentials", json={"api_key": "   "}).status_code == 400
    assert client.post("/credentials", json={"api_key": "line\nbreak"}).status_code == 400
    assert client.post("/credentials", content="not json",
                       headers={"content-type": "application/json"}).status_code == 400
    assert client.get("/credentials").json()["configured"] is False


def test_deleting_a_credential_clears_the_page_again(plugin, transport):
    _inject_transport(plugin, transport)
    plugin.save_credential("fixture-key")
    plugin.quota.wait_for_refresh(5)
    client = _client(plugin)

    assert client.delete("/credentials").json() == {"configured": False}
    assert not (plugin.storage_dir / "credentials.json").exists()
    page = client.get("/pages/overview/index.html").text
    assert "还没有配置 API Key" in page


def test_the_page_explains_how_to_provide_a_key_when_none_is_configured(plugin):
    client = _client(plugin)

    html = client.get("/pages/overview/index.html").text

    assert "还没有配置 API Key" in html
    assert str(plugin.storage_dir / "credentials.json") in html
    assert "chmod 600" in html


def test_dynamic_text_is_escaped(plugin, transport):
    _inject_transport(plugin, transport)
    transport.responses["/alpha/whoami"] = (200, whoami_body(name='<script>alert("x")</script>'))
    plugin.save_credential("fixture-key")
    plugin.quota.wait_for_refresh(5)
    client = _client(plugin)

    html = client.get("/pages/overview/index.html").text

    assert '<script>alert("x")</script>' not in html
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;" in html


def test_every_failed_endpoint_produces_a_readable_reason(plugin, transport):
    _inject_transport(plugin, transport)
    transport.responses = {path: (503, {}) for path in default_responses()}
    plugin.save_credential("fixture-key")
    plugin.quota.wait_for_refresh(5)
    client = _client(plugin)

    payload = client.get("/dashboard").json()
    assert payload["ok"] is False
    assert "余额 HTTP 503" in payload["error"]
    assert "用量 HTTP 503" in payload["error"]
    html = client.get("/pages/overview/index.html").text
    assert "额度查询失败" in html
    assert "HTTP 503" in html

    # The JSON route stays honest about partial data too.
    transport.responses["/alpha/usage/summary"] = (200, usage_body())
    transport.responses["/alpha/whoami"] = (200, whoami_body())
    transport.responses["/alpha/billing/credits"] = (200, credit_body())
    transport.responses["/alpha/billing/subscriptions"] = (200, subscription_body())
    plugin.quota.refresh(force=True)
    refreshed = client.get("/dashboard").json()
    assert refreshed["ok"] is True


def test_saving_a_key_keeps_an_optional_origin_override(plugin, transport, storage):
    (storage / "credentials.json").write_text(
        json.dumps({"base_url": "http://127.0.0.1:9", "api_key": "old"}) + "\n",
        encoding="utf-8",
    )
    _inject_transport(plugin, transport)
    plugin._refresh_credentials()
    assert plugin.quota.base_url == "http://127.0.0.1:9"

    plugin.save_credential("new-key")

    assert json.loads((storage / "credentials.json").read_text(encoding="utf-8")) == {
        "base_url": "http://127.0.0.1:9",
        "api_key": "new-key",
    }
    assert plugin.quota.base_url == "http://127.0.0.1:9"


def test_the_host_provider_credential_is_preferred_over_a_local_file(plugin, transport, storage):
    called = []

    class Host:
        def call(self, name, arguments):
            called.append((name, arguments))
            if name != "provider.credential":
                raise RuntimeError(f"unexpected host call: {name}")
            return {"provider": "command-code", "configured": True, "api_key": "host-key"}

    plugin.host = Host()
    (storage / "credentials.json").write_text(
        json.dumps({"api_key": "file-key"}) + "\n", encoding="utf-8"
    )
    _inject_transport(plugin, transport)
    plugin._refresh_credentials()

    assert called == [("provider.credential", {"provider": "command-code"})]
    assert plugin.quota.api_key == "host-key"
    assert plugin._last_source == "host"
    plugin.quota.wait_for_refresh(5)
    assert transport.calls
    assert all(
        call["headers"]["authorization"] == "Bearer host-key"
        for call in transport.calls
    )


def test_a_host_without_the_credential_method_falls_back_to_the_local_file(plugin, transport, storage):
    class Host:
        def call(self, name, arguments):
            raise RuntimeError("unknown_host_method")

    plugin.host = Host()
    (storage / "credentials.json").write_text(
        json.dumps({"api_key": "file-key"}) + "\n", encoding="utf-8"
    )
    plugin._refresh_credentials()

    assert plugin.quota.api_key == "file-key"
    assert plugin._last_source == "file"
    # The refusal is remembered: a later refresh does not re-ask the host.
    from types import SimpleNamespace

    plugin.host = SimpleNamespace(call=lambda *_: (_ for _ in ()).throw(AssertionError("re-probed")))
    plugin._refresh_credentials()
    assert plugin.quota.api_key == "file-key"


def test_the_dock_readout_reports_the_balance_and_windows(plugin, transport):
    _inject_transport(plugin, transport)
    plugin.save_credential("fixture-key")
    plugin.quota.wait_for_refresh(5)
    client = _client(plugin)

    payload = client.get("/dock").json()

    assert payload["ok"] is True
    assert payload["text"] == "5h 20% · 周 30% · 月 76%"
    assert payload["icon"] == "bolt"
    assert payload["parts"] == [
        {"label": "5h", "percent": 20, "tone": "ok"},
        {"label": "周", "percent": 30, "tone": "ok"},
        {"label": "月", "percent": 76, "tone": "warn"},
    ]
    assert payload["tone"] == "ok"
    assert "fixture-key" not in json.dumps(payload)


def test_the_dock_readout_follows_the_plugin_setting(plugin, transport):
    _inject_transport(plugin, transport)
    plugin.save_credential("fixture-key")
    plugin.quota.wait_for_refresh(5)
    plugin.config = {"dock_enabled": False}
    client = _client(plugin)

    assert client.get("/dock").json() == {
        "ok": True, "enabled": False, "text": "", "tone": "ok",
    }

    plugin.config = {"dock_enabled": True}
    payload = client.get("/dock").json()
    assert payload["enabled"] is True
    assert payload["text"]


def test_the_dock_readout_explains_a_missing_key(plugin):
    client = _client(plugin)

    payload = client.get("/dock").json()

    assert payload == {
        "ok": False,
        "enabled": True,
        "text": "配额：未配置 Command Code API Key",
        "tone": "warn",
    }
    assert "fixture-key" not in json.dumps(payload)


def test_the_dock_readout_marks_exhausted_windows(plugin, transport):
    _inject_transport(plugin, transport)
    transport.responses["/alpha/billing/credits"] = (200, credit_body(below_threshold=True))
    plugin.save_credential("fixture-key")
    plugin.quota.wait_for_refresh(5)
    client = _client(plugin)

    payload = client.get("/dock").json()

    assert payload["tone"] == "warn"
    assert payload["text"] == "5h 20% · 周 30% · 月 76%"
