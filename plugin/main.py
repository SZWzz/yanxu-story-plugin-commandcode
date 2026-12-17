"""Command Code balance and quota page for Yanxu Story.

Ported from ``dsh-commandcode-quota`` (MIT). The upstream package drew a status
row under the DSH composer; Yanxu Story draws it in the composer dock
(``contributes.slots``) and keeps the full page at Settings → Plugins
(``contributes.pages`` with ``nav: "settings"``); the JSON the page is rendered
from stays available at ``/dashboard``.

Credential resolution, in order:

1. the host's ``provider.credential`` call — the clean path once the host exposes
   the author's saved Command Code key (see ``docs/porting-notes.md``);
2. ``COMMANDCODE_API_KEY`` / ``STORYIDE_COMMANDCODE_API_KEY`` in the
   environment;
3. ``<plugin storage>/credentials.json`` (0600), editable by the author.

The key is never sent to the browser: the page is server-rendered by the plugin
process, and ``/dashboard`` only reports whether a key is configured.

Why the route never blocks on the network: the host caps a plugin HTTP route at
15 s, and Command Code's heavier endpoints take up to 20 s. ``/dashboard`` and
the page read the cached snapshot and ask a background thread for a refresh.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse

from .commandcode import DEFAULT_BASE_URL, DEFAULT_TIMEOUT_SECONDS, QuotaSnapshotStore
from .model import build_dashboard, build_readout, build_readout_parts
from .view import PAGE_PATH, render_page

PLUGIN_ID = "commandcode_quota"
PROVIDER = "command-code"
CREDENTIALS_FILE = "credentials.json"
MAX_KEY_LENGTH = 512

#: Host call that would remove the need for a hand-written key file. It does not
#: exist yet; the probe caches the refusal so a missing capability costs one
#: round trip per worker, not one per refresh.
HOST_CREDENTIAL_METHOD = "provider.credential"


def _env_api_key() -> str:
    for name in (
        "COMMANDCODE_API_KEY",
        "STORYIDE_COMMANDCODE_API_KEY",
        "STORYIDE_COMMAND_CODE_API_KEY",
    ):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def _plugin_storage_dir(ctx: Any) -> Path:
    """Resolve the plugin's private storage directory.

    The host launches the worker with ``HOME`` (``USERPROFILE`` on Windows) set
    to ``plugins/data/<id>/storage`` and creates it; the worker does not place it
    on ``PluginContext`` yet. The fallback keeps the plugin usable under a test
    harness that does not set those variables.
    """

    for name in ("HOME", "USERPROFILE"):
        value = os.environ.get(name, "").strip()
        if value:
            candidate = Path(value)
            # The host always creates ``tmp`` inside the private storage, which
            # distinguishes it from a real home directory.
            if (candidate / "tmp").is_dir() or (candidate / CREDENTIALS_FILE).exists():
                return candidate
            if candidate.name == "storage":
                return candidate
    package_dir = Path(getattr(ctx, "plugins_dir", ".") or ".")
    return package_dir.parent / "storage"


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _clean_key(value: Any) -> str:
    key = str(value or "").strip()
    if not key:
        raise ValueError("api_key 不能为空")
    if len(key) > MAX_KEY_LENGTH:
        raise ValueError("api_key 太长")
    if any(char in key for char in "\r\n\t"):
        raise ValueError("api_key 不能包含换行或制表符")
    return key


class Plugin:
    def __init__(self) -> None:
        self.name = "Command Code Quota"
        self.version = "0.3.2"
        self.enabled = True
        self.logger: Any = None
        self.host: Any = None
        self.storage_dir = Path("storage")
        self.quota: QuotaSnapshotStore | None = None
        self._host_credential_available: bool | None = None
        self._last_source = "none"
        self.config: dict[str, Any] = {}

    # ── host wiring ─────────────────────────────────────────────────────

    def setup(self, ctx: Any) -> None:
        self.logger = getattr(ctx, "logger", None)
        self.host = getattr(ctx, "host", None)
        config = getattr(ctx, "config", None)
        self.config = dict(config) if isinstance(config, dict) else {}
        self.storage_dir = _plugin_storage_dir(ctx)
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self.quota = QuotaSnapshotStore(
            self.storage_dir,
            base_url=os.environ.get("COMMANDCODE_BASE_URL", "").strip() or DEFAULT_BASE_URL,
            timeout_seconds=self._timeout_seconds(),
            logger=self.logger,
        )
        self._refresh_credentials()

    def _timeout_seconds(self) -> float:
        raw = os.environ.get("COMMANDCODE_TIMEOUT_SECONDS", "").strip()
        try:
            value = float(raw)
        except ValueError:
            return DEFAULT_TIMEOUT_SECONDS
        return value if 1.0 <= value <= 120.0 else DEFAULT_TIMEOUT_SECONDS

    # ── credentials ─────────────────────────────────────────────────────

    def credential_files(self) -> tuple[Path, Path]:
        return self.storage_dir / CREDENTIALS_FILE, self.storage_dir / "snapshot.json"

    def _host_credential(self) -> str:
        if self.host is None:
            return ""
        if self._host_credential_available is False:
            return ""
        try:
            result = self.host.call(HOST_CREDENTIAL_METHOD, {"provider": PROVIDER})
        except Exception:  # host refuses an unknown method; remember and move on
            self._host_credential_available = False
            return ""
        if not isinstance(result, dict):
            self._host_credential_available = False
            return ""
        self._host_credential_available = True
        if result.get("configured") is False:
            return ""
        return str(result.get("api_key") or "").strip()

    def _stored_credential(self) -> str:
        payload = _read_json(self.storage_dir / CREDENTIALS_FILE)
        return str(payload.get("api_key") or payload.get("key") or "").strip()

    def _stored_base_url(self) -> str:
        """Optional origin override from the credential file.

        The sandboxed worker only inherits a fixed environment, so an author
        behind a proxy (or a test standing in for the API) needs a way to point
        the plugin somewhere else. Absent means the official origin.
        """

        payload = _read_json(self.storage_dir / CREDENTIALS_FILE)
        value = str(payload.get("base_url") or "").strip()
        return value if value.startswith(("https://", "http://")) else ""

    def _resolve_key(self) -> tuple[str, str]:
        key = self._host_credential()
        if key:
            return key, "host"
        key = _env_api_key()
        if key:
            return key, "env"
        key = self._stored_credential()
        if key:
            return key, "file"
        return "", "none"

    def _refresh_credentials(self) -> None:
        if self.quota is None:
            return
        key, source = self._resolve_key()
        base_url = (
            os.environ.get("COMMANDCODE_BASE_URL", "").strip()
            or self._stored_base_url()
            or DEFAULT_BASE_URL
        )
        if self.quota.base_url != base_url.rstrip("/"):
            self.quota.base_url = base_url.rstrip("/")
        changed = key != self.quota.api_key or source != self._last_source
        if key != self.quota.api_key:
            self.quota.configure(key)
        self._last_source = source
        if changed and self.logger is not None:
            state = f"已配置（来源：{source}）" if key else "未配置"
            self.logger.info(f"Command Code 凭据{state}")
        self.quota.request_refresh(force=False)

    def save_credential(self, api_key: Any) -> dict[str, Any]:
        key = _clean_key(api_key)
        target = self.storage_dir / CREDENTIALS_FILE
        existing = _read_json(target)
        payload = {**existing, "api_key": key}
        if "key" in payload:
            del payload["key"]
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
        self._refresh_credentials()
        return {"configured": True}

    def clear_credential(self) -> dict[str, Any]:
        target = self.storage_dir / CREDENTIALS_FILE
        try:
            target.unlink()
        except FileNotFoundError:
            pass
        self._refresh_credentials()
        return {"configured": bool(self.quota and self.quota.api_key)}

    # ── routes ──────────────────────────────────────────────────────────

    def get_routes(self) -> APIRouter:
        router = APIRouter()

        @router.get("/dashboard")
        async def dashboard(refresh: int = 0):
            return JSONResponse(self.dashboard_payload(force=bool(refresh)))

        @router.get("/dock")
        async def dock(refresh: int = 0):
            return JSONResponse(self.dock_payload(force=bool(refresh)))

        @router.get("/credentials")
        async def credentials():
            path, _ = self.credential_files()
            return {
                "configured": bool(self.quota and self.quota.api_key),
                "source": self._last_source,
                "file": str(path),
            }

        @router.post("/credentials")
        async def save_credentials(request: Request):
            try:
                payload = await request.json()
            except (ValueError, UnicodeDecodeError) as exc:
                raise HTTPException(status_code=400, detail="请求体不是 JSON") from exc
            if not isinstance(payload, dict):
                raise HTTPException(status_code=400, detail="请求体必须是对象")
            try:
                return self.save_credential(payload.get("api_key") or payload.get("key"))
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        @router.delete("/credentials")
        async def delete_credentials():
            return self.clear_credential()

        @router.get("/pages/overview/index.html")
        async def overview_page(refresh: int = 0, message: str = ""):
            return HTMLResponse(self.render(force=bool(refresh), message=message or None))

        @router.get("/pages/overview/")
        async def overview_page_dir():
            return HTMLResponse(self.render())

        @router.get("/pages/overview/health.txt")
        async def health_txt():
            return PlainTextResponse("ok")

        return router

    # ── rendering ───────────────────────────────────────────────────────

    def dashboard_payload(self, *, force: bool = False) -> dict[str, Any]:
        if self.quota is None:
            return {"ok": False, "error": "插件尚未初始化", "windows": [], "errors": []}
        self._refresh_credentials()
        if force:
            self.quota.request_refresh(force=True)
        snapshot = self.quota.snapshot()
        now_ms = self.quota.now_ms()
        model = build_dashboard(snapshot, now_ms)
        model.update({
            "ok": bool(model["has_balance"]),
            "key_source": self._last_source,
            "raw": snapshot.values,
        })
        if not model["has_balance"] and model["errors"]:
            model["error"] = "；".join(
                f"{row['label']} {row['message']}" for row in model["errors"]
            )
        return model

    def dock_enabled(self) -> bool:
        """Whether the author keeps the composer readout visible.

        The host passes the saved settings as ``ctx.config`` at initialize; a
        missing document keeps the dock on (the page itself is always there).
        """

        value = self.config.get("dock_enabled", True)
        return value if isinstance(value, bool) else True

    def dock_payload(self, *, force: bool = False) -> dict[str, Any]:
        if not self.dock_enabled():
            return {"ok": True, "enabled": False, "text": "", "tone": "ok"}
        if self.quota is None:
            return {
                "ok": False,
                "enabled": True,
                "text": "配额：插件尚未初始化",
                "tone": "warn",
            }
        model = self.dashboard_payload(force=force)
        if not model.get("key_configured"):
            return {
                "ok": False,
                "enabled": True,
                "text": "配额：未配置 Command Code API Key",
                "tone": "warn",
            }
        if not model.get("has_balance"):
            return {
                "ok": False,
                "enabled": True,
                "text": "配额：暂不可用",
                "tone": "warn",
            }
        tone = "ok" if model.get("status") == "ok" else "warn"
        return {
            "ok": True,
            "enabled": True,
            "text": build_readout(model),
            "tone": tone,
            "icon": "bolt",
            "parts": build_readout_parts(model),
        }

    def render(self, *, force: bool = False, message: str | None = None) -> str:
        if self.quota is None:
            return render_page(
                {"key_configured": False, "errors": [], "windows": [], "has_balance": False},
                credential_file=str(self.storage_dir / CREDENTIALS_FILE),
                message=message or "插件尚未初始化",
            )
        self._refresh_credentials()
        if force:
            self.quota.request_refresh(force=True)
        model = build_dashboard(self.quota.snapshot(), self.quota.now_ms())
        return render_page(
            model,
            credential_file=str(self.storage_dir / CREDENTIALS_FILE),
            message=message,
        )


def _self_check() -> dict[str, Any]:
    """Used by the packaging smoke test: import, construct, list routes."""

    plugin = Plugin()
    return {
        "id": PLUGIN_ID,
        "name": plugin.name,
        "version": plugin.version,
        "page": PAGE_PATH,
        "import_path": __name__,
    }
