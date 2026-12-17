from __future__ import annotations

import copy
import json
import stat
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import pack_plugin  # noqa: E402  (the signing CLI lives outside the package)


def _manifest() -> dict:
    return json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))


def test_the_manifest_declares_one_iframe_page_in_the_workspace():
    manifest = _manifest()
    pack_plugin.validate_manifest(manifest)

    assert manifest["schema"] == 2
    assert manifest["id"] == "commandcode_quota"
    assert manifest["entry"] == "plugin.main:Plugin"
    assert {"network", "storage", "ui:pages", "provider:read"} <= set(manifest["permissions"])

    pages = manifest["contributes"]["pages"]
    assert [page["id"] for page in pages] == ["overview"]
    assert pages[0]["layout"] == {"kind": "iframe", "entry": "pages/overview/index.html"}
    assert pages[0]["nav"] == "settings"

    slots = {slot["slot"]: slot for slot in manifest["contributes"]["slots"]}
    assert set(slots) == {"composer.dock", "settings.section"}
    assert slots["composer.dock"]["layout"] == {"kind": "readout", "route": "/dock"}
    assert slots["settings.section"]["layout"] == {"kind": "settings"}
    assert manifest["contributes"]["settings"]["schema"]["properties"]["dock_enabled"]["default"] is True


def test_the_package_packs_signs_and_verifies_without_the_test_suite(tmp_path):
    key = tmp_path / "publisher.json"
    pack_plugin.keygen(key)
    assert stat.S_IMODE(key.stat().st_mode) == 0o600

    package = tmp_path / "commandcode_quota-0.1.0.yxplugin"
    pack_plugin.pack(ROOT, key, package)

    verified = pack_plugin.verify_package(package.read_bytes())
    assert verified["manifest"]["id"] == "commandcode_quota"
    assert verified["manifest"]["version"] == "0.3.2"
    assert "plugin/main.py" in verified["files"]
    assert "plugin/commandcode.py" in verified["files"]
    assert not any(name.startswith("tests/") for name in verified["files"])
    assert not any(name.startswith("docs/") for name in verified["files"])
    assert not any("__pycache__" in name or name.endswith(".pyc") for name in verified["files"])


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda m: m["contributes"]["pages"][0].update(nav="sidebar"),
                     id="unknown-nav"),
        pytest.param(lambda m: m["contributes"]["pages"][0]["layout"].update(entry="/etc/passwd"),
                     id="absolute-entry"),
        pytest.param(lambda m: m["contributes"]["pages"][0]["layout"].update(entry="../outside.html"),
                     id="parent-traversal"),
        pytest.param(lambda m: m["contributes"]["pages"][0]["layout"].update(kind="html"),
                     id="unknown-layout"),
        pytest.param(lambda m: m["contributes"]["pages"][0].update(id="Overview"),
                     id="invalid-page-id"),
        pytest.param(lambda m: m["permissions"].remove("ui:pages"),
                     id="pages-without-permission"),
    ],
)
def test_the_signer_refuses_page_declarations_the_host_would_reject(mutate):
    manifest = copy.deepcopy(_manifest())
    mutate(manifest)

    with pytest.raises(pack_plugin.PackageError):
        pack_plugin.validate_manifest(manifest)


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda m: m["contributes"]["slots"][0].update(slot="window.chrome"),
                     id="unknown-host-slot"),
        pytest.param(lambda m: m["contributes"]["slots"][0]["layout"].update(route="https://evil.example"),
                     id="absolute-route"),
        pytest.param(lambda m: m["contributes"]["slots"][0]["layout"].update(route="../escape"),
                     id="parent-route"),
        pytest.param(lambda m: m["contributes"]["slots"][0].update(layout={"kind": "settings"}),
                     id="wrong-layout-for-dock"),
        pytest.param(lambda m: m["permissions"].remove("ui:pages"),
                     id="slots-without-permission"),
    ],
)
def test_the_signer_refuses_slot_declarations_the_host_would_reject(mutate):
    manifest = copy.deepcopy(_manifest())
    mutate(manifest)

    with pytest.raises(pack_plugin.PackageError):
        pack_plugin.validate_manifest(manifest)
