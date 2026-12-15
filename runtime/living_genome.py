#!/usr/bin/env python3
"""Read-only Living Genome discovery/retrieval adapter for AIFT-Runtime.

This adapter reads a checked-in Living Genome package manifest and its entries.
It never executes package code, fetches over the network, or grants execution
authority. Knowledge retrieval is distinct from execution authorization.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

FORBIDDEN_KEYS = {
    "privateRecord", "privateRecords", "secret", "secrets", "credential",
    "credentials", "password", "privateKey", "monetaryBalance",
    "monetaryBalances", "administrativePermission", "administrativePermissions",
}


def fail(message: str) -> None:
    raise SystemExit(f"living-genome runtime adapter: {message}")


def load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        fail(f"cannot read {path}: {exc}")
    if not isinstance(value, dict):
        fail(f"{path} must contain a JSON object")
    return value


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_forbidden(value: Any, label: str = "document") -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if key in FORBIDDEN_KEYS:
                fail(f"forbidden key in {label}: {key}")
            check_forbidden(child, f"{label}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            check_forbidden(child, f"{label}[{index}]")


def package_metadata(manifest: dict[str, Any]) -> dict[str, Any]:
    if manifest.get("schema") == "aift.living-genome.package.v1":
        entries = manifest.get("entries")
        if not isinstance(entries, list):
            fail("package manifest entries must be an array")
        source = manifest.get("source")
        if not isinstance(source, dict):
            fail("package manifest source is required")
        return {
            "kind": "living-genome-package",
            "version": manifest.get("version"),
            "status": manifest.get("status"),
            "entries": entries,
            "source": source,
            "authority": manifest.get("authority", {}),
        }
    if manifest.get("kind") == "living-genome-manifest":
        source = manifest.get("source")
        if not isinstance(source, dict):
            fail("Living Genome manifest source is required")
        return {
            "kind": "living-genome-manifest",
            "version": manifest.get("schemaVersion"),
            "status": manifest.get("status"),
            "entries": [],
            "source": source,
            "authority": manifest.get("authority", {}),
        }
    fail("unrecognized Living Genome manifest schema")


def resolve_entry(root: Path, entry: dict[str, Any]) -> Path:
    relative = str(entry.get("path", ""))
    if not relative or relative.startswith("/") or ".." in Path(relative).parts:
        fail(f"invalid entry path: {relative!r}")
    path = (root / relative).resolve()
    try:
        path.relative_to(root.resolve())
    except ValueError:
        fail(f"entry escapes package root: {relative}")
    if not path.is_file():
        fail(f"missing entry: {relative}")
    return path


def command_discover(args: argparse.Namespace) -> int:
    manifest = load_json(args.manifest)
    metadata = package_metadata(manifest)
    check_forbidden(manifest, "manifest")
    entries = metadata["entries"]
    if metadata["kind"] == "living-genome-package":
        for entry in entries:
            if not isinstance(entry, dict) or "path" not in entry:
                fail("invalid package entry")
    output = {
        "schema": "aift.living-genome.runtime-adapter.v1",
        "mode": "read-only",
        "executionAuthorized": False,
        "kind": metadata["kind"],
        "version": metadata["version"],
        "status": metadata["status"],
        "entryCount": len(entries),
        "source": metadata["source"],
        "authority": metadata["authority"],
        "evidenceClassification": {
            "packageStatus": metadata["status"],
            "independentAcceptance": "not-started",
            "execution": "not-authorized",
        },
        "consumers": ["Aetherion", "Monolithic0de", "Mysterion Cortex", "BookSmith"],
        "network": False,
    }
    print(json.dumps(output, indent=2, sort_keys=True))
    return 0


def command_retrieve(args: argparse.Namespace) -> int:
    manifest = load_json(args.manifest)
    metadata = package_metadata(manifest)
    root = args.root.resolve()
    entry_path = None
    for entry in metadata["entries"]:
        if str(entry.get("path")) == args.entry:
            entry_path = entry
            break
    if entry_path is None:
        fail(f"entry not found in manifest: {args.entry}")
    path = resolve_entry(root, entry_path)
    if sha256_file(path) != entry_path.get("sha256"):
        fail(f"sha256 mismatch: {args.entry}")
    if path.stat().st_size != entry_path.get("size"):
        fail(f"size mismatch: {args.entry}")
    check_forbidden(json.loads(path.read_text(encoding="utf-8")) if path.suffix == ".json" else {}, args.entry)
    if args.print_content:
        sys.stdout.write(path.read_text(encoding="utf-8"))
        if not path.read_text(encoding="utf-8").endswith("\n"):
            sys.stdout.write("\n")
    else:
        print(json.dumps({
            "schema": "aift.living-genome.retrieval.v1",
            "mode": "read-only",
            "path": args.entry,
            "size": path.stat().st_size,
            "sha256": sha256_file(path),
            "executionAuthorized": False,
        }, indent=2, sort_keys=True))
    return 0


def command_attribution(args: argparse.Namespace) -> int:
    manifest = load_json(args.manifest)
    metadata = package_metadata(manifest)
    source = metadata["source"]
    print(json.dumps({
        "schema": "aift.living-genome.attribution.v1",
        "mode": "read-only",
        "kind": metadata["kind"],
        "version": metadata["version"],
        "source": {
            "repository": source.get("repository"),
            "commit": source.get("commit"),
            "gitBlob": source.get("gitBlob"),
            "manifestSha256": source.get("manifestSha256"),
            "projectionSha256": source.get("projectionSha256"),
        },
        "authority": metadata["authority"],
        "executionAuthorized": False,
    }, indent=2, sort_keys=True))
    return 0


def command_classify(args: argparse.Namespace) -> int:
    manifest = load_json(args.manifest)
    metadata = package_metadata(manifest)
    status = metadata.get("status")
    classification = "canonical-draft" if status == "canonical-draft" else "unclassified"
    if metadata["kind"] == "living-genome-package":
        classification = "evidence-package"
    print(json.dumps({
        "schema": "aift.living-genome.classification.v1",
        "mode": "read-only",
        "kind": metadata["kind"],
        "status": status,
        "evidenceClassification": classification,
        "independentAcceptance": "not-started",
        "executionAuthorized": False,
        "network": False,
    }, indent=2, sort_keys=True))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    discover = subparsers.add_parser("discover", help="read-only discovery metadata")
    discover.add_argument("--manifest", type=Path, required=True)
    discover.set_defaults(func=command_discover)

    retrieve = subparsers.add_parser("retrieve", help="read one verified entry without executing it")
    retrieve.add_argument("--manifest", type=Path, required=True)
    retrieve.add_argument("--root", type=Path, required=True)
    retrieve.add_argument("--entry", required=True)
    retrieve.add_argument("--print-content", action="store_true")
    retrieve.set_defaults(func=command_retrieve)

    attribution = subparsers.add_parser("attribution", help="source attribution")
    attribution.add_argument("--manifest", type=Path, required=True)
    attribution.set_defaults(func=command_attribution)

    classify = subparsers.add_parser("classify", help="evidence classification")
    classify.add_argument("--manifest", type=Path, required=True)
    classify.set_defaults(func=command_classify)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
