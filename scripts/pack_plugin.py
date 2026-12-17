#!/usr/bin/env python3
"""Build, sign, and inspect Yanxu Story ``.yxplugin`` packages.

This is intentionally standalone: plugin authors do not need the Yanxu Story source
tree. The signature format matches the host's package verifier.

Usage::

    python scripts/pack_plugin.py keygen --out keys/publisher.json
    python scripts/pack_plugin.py pack . \
        --key keys/publisher.json --out dist/commandcode_quota-0.1.0.yxplugin
    python scripts/pack_plugin.py inspect dist/commandcode_quota-0.1.0.yxplugin
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import re
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

PACKAGED_ROOT_FILES = frozenset({"manifest.json", "README.md", "README.txt", "LICENSE", "LICENSE.md", "NOTICE"})
PACKAGED_PREFIXES = ("plugin/", "wheels/")

ALLOWED_PERMISSIONS = frozenset({
    "notes:read", "notes:write", "network", "storage", "log",
    "agent:tools", "ui:pages", "story:read", "story:propose", "provider:read",
})
HOST_SLOTS = {"composer.dock", "settings.section"}
MANIFEST_SCHEMAS = {1, 2}
SIGNATURE_SCHEMA = 1
TOOL_NAME = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
ID_NAME = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
PAGE_ID = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
PAGE_LAYOUTS = {"markdown", "list", "dashboard", "iframe"}


class PackageError(ValueError):
    pass


def canonical_json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def fingerprint_of(public_key_b64: str) -> str:
    return "sha256:" + hashlib.sha256(base64.b64decode(public_key_b64)).hexdigest()


def validate_manifest(manifest: dict[str, Any]) -> None:
    if manifest.get("schema") not in MANIFEST_SCHEMAS:
        raise PackageError("manifest.schema must be 1 or 2")
    for field in ("id", "name", "version", "entry", "publisher"):
        if not isinstance(manifest.get(field), str) or not manifest[field].strip():
            raise PackageError(f"manifest.{field} is required")
    if not ID_NAME.match(manifest["id"]):
        raise PackageError("manifest.id must be lowercase letters/digits/underscore")
    permissions = manifest.get("permissions", [])
    if not isinstance(permissions, list) or not all(
        isinstance(item, str) and item in ALLOWED_PERMISSIONS for item in permissions
    ):
        raise PackageError("manifest.permissions contains an unknown permission")
    contributes = manifest.get("contributes")
    if contributes is not None and manifest["schema"] != 2:
        raise PackageError("contributes requires schema 2")
    if contributes is not None:
        if not isinstance(contributes, dict):
            raise PackageError("contributes must be an object")
        tools = contributes.get("tools", [])
        if not isinstance(tools, list):
            raise PackageError("contributes.tools must be a list")
        if tools and "agent:tools" not in permissions:
            raise PackageError("tools require the agent:tools permission")
        seen = set()
        for tool in tools:
            if not isinstance(tool, dict):
                raise PackageError("each tool must be an object")
            name = tool.get("name")
            if not isinstance(name, str) or not TOOL_NAME.match(name):
                raise PackageError("tool.name must be lowercase letters/digits/underscore")
            if name in seen:
                raise PackageError(f"duplicate tool: {name}")
            seen.add(name)
            if not isinstance(tool.get("description"), str) or not tool["description"].strip():
                raise PackageError(f"tool {name}: description is required")
            schema = tool.get("input_schema")
            if not isinstance(schema, dict) or schema.get("type") != "object":
                raise PackageError(f"tool {name}: input_schema must be type=object")
            if tool.get("access", "read") != "read":
                raise PackageError(f"tool {name}: only read-only tools are supported for now")
            if tool.get("risk", "low") != "low":
                raise PackageError(f"tool {name}: only risk=low is supported")
        pages = contributes.get("pages", [])
        if not isinstance(pages, list):
            raise PackageError("contributes.pages must be a list")
        if pages and "ui:pages" not in permissions:
            raise PackageError("pages require the ui:pages permission")
        seen_pages: set[str] = set()
        for page in pages:
            if not isinstance(page, dict):
                raise PackageError("each page must be an object")
            page_id = page.get("id")
            if not isinstance(page_id, str) or not PAGE_ID.match(page_id):
                raise PackageError("page.id must be lowercase letters/digits/underscore")
            if page_id in seen_pages:
                raise PackageError(f"duplicate page: {page_id}")
            seen_pages.add(page_id)
            if not isinstance(page.get("title"), str) or not page["title"].strip():
                raise PackageError(f"page {page_id}: title is required")
            if page.get("nav", "workspace") not in {"workspace", "settings"}:
                raise PackageError(f"page {page_id}: nav must be workspace or settings")
            layout = page.get("layout")
            if not isinstance(layout, dict) or layout.get("kind") not in PAGE_LAYOUTS:
                raise PackageError(f"page {page_id}: layout.kind must be one of {sorted(PAGE_LAYOUTS)}")
            if layout.get("kind") == "iframe":
                entry = layout.get("entry")
                if not isinstance(entry, str) or not entry or entry.startswith("/") or ".." in entry.split("/"):
                    raise PackageError(f"page {page_id}: iframe entry must be a package-relative path")
        settings = contributes.get("settings")
        if settings is not None and (not isinstance(settings, dict) or not isinstance(settings.get("schema"), dict)):
            raise PackageError("contributes.settings.schema must be an object")
        slots = contributes.get("slots", [])
        if not isinstance(slots, list):
            raise PackageError("contributes.slots must be a list")
        if slots and "ui:pages" not in permissions:
            raise PackageError("slots require the ui:pages permission")
        seen_slots: set[str] = set()
        for slot in slots:
            if not isinstance(slot, dict):
                raise PackageError("each slot must be an object")
            slot_id = slot.get("id")
            if not isinstance(slot_id, str) or not PAGE_ID.match(slot_id):
                raise PackageError("slot.id must be lowercase letters/digits/underscore")
            if slot_id in seen_slots:
                raise PackageError(f"duplicate slot: {slot_id}")
            seen_slots.add(slot_id)
            target = slot.get("slot")
            if target not in HOST_SLOTS:
                raise PackageError(f"slot {slot_id}: unknown host slot {target!r}")
            if not isinstance(slot.get("title"), str) or not slot["title"].strip():
                raise PackageError(f"slot {slot_id}: title is required")
            layout = slot.get("layout")
            if not isinstance(layout, dict):
                raise PackageError(f"slot {slot_id}: layout must be an object")
            kind = layout.get("kind")
            if kind == "readout":
                route = layout.get("route")
                if (
                    not isinstance(route, str)
                    or not route.startswith("/")
                    or route.startswith("//")
                    or ".." in route.split("/")
                    or "://" in route
                    or "?" in route
                    or "#" in route
                    or any(char.isspace() for char in route)
                ):
                    raise PackageError(f"slot {slot_id}: layout.route must be a plugin-relative path")
            elif kind == "settings":
                if settings is None:
                    raise PackageError(f"slot {slot_id}: settings layout requires contributes.settings")
            else:
                raise PackageError(f"slot {slot_id}: layout.kind must be readout/settings")
            if target == "settings.section" and kind != "settings":
                raise PackageError(f"slot {slot_id}: settings.section only accepts the settings layout")
            if target == "composer.dock" and kind != "readout":
                raise PackageError(f"slot {slot_id}: composer.dock only accepts the readout layout")


def _read_files(source: Path) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for path in sorted(source.rglob("*")):
        if not path.is_file() or path.name == "signature.json":
            continue
        # Tests import the package in place, so __pycache__ and editor droppings
        # exist next to the sources; never sign machine-specific bytecode.
        if path.suffix in {".pyc", ".pyo"} or any(
            part == "__pycache__" or part.startswith(".") for part in path.relative_to(source).parts
        ):
            continue
        relative = path.relative_to(source).as_posix()
        if relative.startswith("/") or ".." in relative.split("/") or "\\" in relative:
            raise PackageError(f"unsafe path: {relative}")
        if relative not in PACKAGED_ROOT_FILES and not relative.startswith(PACKAGED_PREFIXES):
            continue
        files[relative] = path.read_bytes()
    if "manifest.json" not in files:
        raise PackageError("manifest.json is required at the package root")
    return files


def _read_key(path: Path) -> Ed25519PrivateKey:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("algorithm") != "ed25519" or not isinstance(data.get("private_key"), str):
        raise PackageError("not an ed25519 key generated by pack_plugin.py keygen")
    return Ed25519PrivateKey.from_private_bytes(base64.b64decode(data["private_key"]))


def keygen(out: Path) -> None:
    private = Ed25519PrivateKey.generate()
    raw_private = private.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()
    )
    raw_public = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    public_b64 = base64.b64encode(raw_public).decode("ascii")
    material = {
        "algorithm": "ed25519",
        "private_key": base64.b64encode(raw_private).decode("ascii"),
        "public_key": public_b64,
        "fingerprint": fingerprint_of(public_b64),
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(material, indent=2) + "\n", encoding="utf-8")
    os.chmod(out, 0o600)
    print(f"publisher key: {out}")
    print(f"fingerprint: {material['fingerprint']}")


def pack(source: Path, key_path: Path, out: Path) -> Path:
    files = _read_files(source)
    manifest = json.loads(files["manifest.json"].decode("utf-8"))
    validate_manifest(manifest)
    entry = manifest["entry"].split(":", 1)[0].replace(".", "/")
    if f"{entry}.py" not in files and f"{entry}/__init__.py" not in files:
        raise PackageError(f"entry module is missing: {entry}")

    private = _read_key(key_path)
    public_b64 = base64.b64encode(
        private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    ).decode("ascii")
    fingerprint = fingerprint_of(public_b64)

    payload = {
        "schema": SIGNATURE_SCHEMA,
        "manifest": manifest,
        "files": {
            path: hashlib.sha256(content).hexdigest()
            for path, content in files.items()
            if path not in {"manifest.json", "signature.json"}
        },
    }
    signature = private.sign(canonical_json(payload))
    signature_doc = {
        "algorithm": "ed25519",
        "key_id": fingerprint,
        "public_key": public_b64,
        "signature": base64.b64encode(signature).decode("ascii"),
        "signed_at": datetime.now(UTC).isoformat(),
    }

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for relative, content in files.items():
            info = zipfile.ZipInfo(relative, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, content)
        archive.writestr(
            "signature.json",
            json.dumps(signature_doc, ensure_ascii=False, indent=2) + "\n",
        )

    blob = buffer.getvalue()
    verified = verify_package(blob)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(blob)
    print(f"package: {out} ({len(blob)} bytes)")
    print(f"plugin: {verified['manifest']['id']} {verified['manifest']['version']}")
    print(f"fingerprint: {verified['fingerprint']}")
    return out


def verify_package(blob: bytes) -> dict[str, Any]:
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        names = archive.namelist()
        if "signature.json" not in names or "manifest.json" not in names:
            raise PackageError("package is missing manifest.json or signature.json")
        for name in names:
            if name.startswith("/") or ".." in name.split("/") or "\\" in name:
                raise PackageError(f"unsafe path: {name}")
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        validate_manifest(manifest)
        signature_doc = json.loads(archive.read("signature.json").decode("utf-8"))
        public_b64 = signature_doc.get("public_key")
        if not isinstance(public_b64, str) or signature_doc.get("algorithm") != "ed25519":
            raise PackageError("unsupported signature")
        fingerprint = fingerprint_of(public_b64)
        if signature_doc.get("key_id") != fingerprint:
            raise PackageError("signature key_id does not match the public key")
        files = {
            name: hashlib.sha256(archive.read(name)).hexdigest()
            for name in names
            if name not in {"manifest.json", "signature.json"}
        }
        payload = {"schema": SIGNATURE_SCHEMA, "manifest": manifest, "files": files}
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        try:
            Ed25519PublicKey.from_public_bytes(base64.b64decode(public_b64)).verify(
                base64.b64decode(signature_doc["signature"]), canonical_json(payload)
            )
        except InvalidSignature as exc:
            raise PackageError("invalid signature") from exc
    return {
        "manifest": manifest,
        "fingerprint": fingerprint,
        "files": files,
        "archive_sha256": hashlib.sha256(blob).hexdigest(),
    }


def inspect(path: Path) -> None:
    result = verify_package(path.read_bytes())
    print(json.dumps(
        {"manifest": result["manifest"], "fingerprint": result["fingerprint"],
         "archive_sha256": result["archive_sha256"]},
        ensure_ascii=False, indent=2,
    ))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    keygen_parser = sub.add_parser("keygen")
    keygen_parser.add_argument("--out", required=True, type=Path)
    pack_parser = sub.add_parser("pack")
    pack_parser.add_argument("source", type=Path)
    pack_parser.add_argument("--key", required=True, type=Path)
    pack_parser.add_argument("--out", required=True, type=Path)
    inspect_parser = sub.add_parser("inspect")
    inspect_parser.add_argument("package", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "keygen":
            keygen(args.out)
        elif args.command == "pack":
            pack(args.source, args.key, args.out)
        else:
            inspect(args.package)
    except PackageError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
