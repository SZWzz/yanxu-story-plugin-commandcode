#!/usr/bin/env python3
"""Exercise this plugin inside a real Yanxu Story plugin host.

The unit suite replaces the transport and the host, so it proves the maths and
the HTML but not that the package runs under the real sandbox. This script
checks the remaining seams against a Yanxu Story checkout:

* the host's own verifier accepts a signed build of this repository and reads
  its manifest (schema 2, one iframe page, the declared permissions);
* ``PluginProcess`` launches ``plugin.main:Plugin`` under the OS sandbox and
  serves both the page and the JSON route;
* the page reads a stub Command Code API over the network permission, and the
  API key written into the plugin's private storage never reaches the HTML.

Usage::

    python scripts/integration_check.py --app /path/to/yanxu-story

It needs no Yanxu Story server, no account and no real Command Code key.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _default_app() -> Path:
    return ROOT.parents[1] / "yanxu-story"


class _StubApi(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - http.server API
        paths = {
            "/alpha/billing/credits": {
                "credits": {"monthlyCredits": 12.0, "belowThreshold": False},
                "windowLimits": {
                    "fiveHour": {"used": 2.0, "cap": 10.0, "resetAt": 1_800_000_000_000, "exceeded": False},
                    "weekly": {"used": 30.0, "cap": 100.0, "resetAt": 1_800_400_000_000, "exceeded": False},
                },
            },
            "/alpha/usage/summary": {
                "totalMonthlyCredits": 38.0,
                "totalTokens": 1_250_000,
                "totalCost": 38.0,
                "periodStart": "2026-12-01T00:00:00Z",
            },
            "/alpha/billing/subscriptions": {
                "data": {
                    "status": "active",
                    "currentPeriodEnd": "2027-01-01T00:00:00Z",
                    "cancelAtPeriodEnd": False,
                }
            },
            "/alpha/whoami": {"user": {"name": "集成测试账号"}},
        }
        if self.headers.get("authorization") != "Bearer fixture-key":
            self._send(401, {})
            return
        body = paths.get(self.path.split("?", 1)[0])
        self._send(200 if body is not None else 404, body or {})

    def _send(self, status: int, payload: dict) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args) -> None:  # keep the script output readable
        del args


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path, default=_default_app())
    args = parser.parse_args(argv)
    app = args.app.expanduser().resolve()
    if not (app / "backend" / "plugin_packages.py").is_file():
        print(f"not a Yanxu Story checkout: {app}", file=sys.stderr)
        return 2

    sys.path.insert(0, str(ROOT / "scripts"))
    sys.path.insert(0, str(app))
    import pack_plugin  # noqa: E402
    from backend.plugin_packages import verify_package  # noqa: E402
    from backend.plugin_sandbox.runtime import PluginProcess, PluginProcessError  # noqa: E402

    manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))

    # 1. The host's verifier accepts a signed build.
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        key = tmp_path / "key.json"
        pack_plugin.keygen(key)
        package = tmp_path / "commandcode_quota.yxplugin"
        pack_plugin.pack(ROOT, key, package)
        verified = verify_package(package.read_bytes())
        assert verified.manifest.id == manifest["id"]
        assert [page.id for page in verified.manifest.pages] == ["overview"]
        assert verified.manifest.pages[0].layout["entry"] == "pages/overview/index.html"
        assert "network" in verified.manifest.permissions
        print(f"host verifier accepted the signed package ({verified.archive_sha256[:12]}…)")

    # 2. Run it under the real sandbox.
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StubApi)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    storage = Path(tempfile.mkdtemp(prefix="commandcode-quota-integration-"))
    (storage / "tmp").mkdir(exist_ok=True)
    (storage / "credentials.json").write_text(
        json.dumps({"api_key": "fixture-key", "base_url": f"http://127.0.0.1:{port}"}) + "\n",
        encoding="utf-8",
    )
    os.chmod(storage / "credentials.json", 0o600)

    process = PluginProcess(
        plugin_id=manifest["id"],
        package_dir=ROOT,
        storage_dir=storage,
        entry=manifest["entry"],
        permissions=tuple(manifest["permissions"]),
        route_timeout=15,
    )
    try:
        try:
            process.start()
        except PluginProcessError as exc:
            print(f"sandbox unavailable: {exc.code}: {exc}", file=sys.stderr)
            return 3

        page = process.route(
            method="GET", path="/pages/overview/index.html", query="", headers={}, body=b""
        )
        assert page["status"] == 200, page
        assert page["headers"].get("content-type", "").startswith("text/html"), page["headers"]
        import base64

        html = base64.b64decode(page["body"]).decode("utf-8")
        assert "还没有配置 API Key" not in html, "the key file should have been picked up"

        # The first dashboard call schedules the background refresh; wait for it.
        deadline = time.monotonic() + 15
        payload: dict = {}
        while time.monotonic() < deadline:
            response = process.route(
                method="GET", path="/dashboard", query="", headers={}, body=b""
            )
            payload = json.loads(base64.b64decode(response["body"]))
            if payload.get("ok"):
                break
            time.sleep(0.2)
        assert payload.get("ok"), f"dashboard never became ready: {payload}"
        assert payload["balance"]["monthlyCredits"] == 12.0
        assert [row["key"] for row in payload["windows"]] == ["fiveHour", "weekly", "monthly"]

        page = process.route(
            method="GET", path="/pages/overview/index.html", query="", headers={}, body=b""
        )
        html = base64.b64decode(page["body"]).decode("utf-8")
        assert "$12.00" in html
        assert "集成测试账号" in html
        assert "fixture-key" not in html, "the API key must never reach the page"
        assert not (storage / "snapshot.json").read_text(encoding="utf-8").count("fixture-key")

        credentials = process.route(
            method="GET", path="/credentials", query="", headers={}, body=b""
        )
        reported = json.loads(base64.b64decode(credentials["body"]))
        assert reported["configured"] is True and reported["source"] == "file"
        print("sandboxed worker served the page, the JSON route and the credential status")
    finally:
        process.stop()
        server.shutdown()
        server.server_close()
        for path in sorted(storage.rglob("*"), reverse=True):
            try:
                path.unlink() if path.is_file() else path.rmdir()
            except OSError:
                pass
        try:
            storage.rmdir()
        except OSError:
            pass
    print("integration check passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
