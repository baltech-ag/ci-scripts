"""Merging partial SBOMs and making the result deterministic.

Same input -> byte-identical ``sboms/*.cdx.json``: serialNumber and timestamp
are removed, bom-refs are derived from the component content (purl, or
type/name/version/hash) instead of tool-generated ids, duplicates are merged
and every list is sorted.
"""
from __future__ import annotations

import json
from pathlib import Path

from sbom import SbomError
from sbom.syft import SPEC_VERSION, Part
from sbom.validate import spdx_license_ids

ROOT = "__root__"
REF_LIST_KEYS = ("dependsOn", "provides", "assemblies", "dependencies")


def merge(parts: list[Part]) -> dict:
    """Combines the parts of Variant 1 into one CycloneDX document."""
    components: list[dict] = []
    dependencies: dict[str, list[str]] = {ROOT: []}
    tools: list[dict] = []
    for index, part in enumerate(parts):
        prefix = f"__p{index}__:"
        local: dict[str, str] = {}
        part_components = []
        for number, comp in enumerate(part.components):
            comp = dict(comp)
            old = comp.get("bom-ref") or f"__c{number}__"
            comp["bom-ref"] = local[old] = prefix + old
            part_components.append(comp)
        if part.anchor is not None:
            anchor = dict(part.anchor, **{"bom-ref": prefix + "__anchor__"})
            anchor_ref = anchor["bom-ref"]
            components.append(anchor)
            dependencies[ROOT].append(anchor_ref)
        else:
            anchor_ref = ROOT
        if part.source_ref:
            local[part.source_ref] = anchor_ref

        depended_on: set[str] = set()
        for dep in part.dependencies:
            ref = local.get(dep.get("ref"))
            if ref is None:
                continue
            targets = [local[d] for d in dep.get("dependsOn", []) if d in local and local[d] != ref]
            dependencies.setdefault(ref, []).extend(targets)
            depended_on.update(targets)
        top_level = [c["bom-ref"] for c in part_components if c["bom-ref"] not in depended_on]
        dependencies.setdefault(anchor_ref, []).extend(top_level)
        components += part_components
        tools += part.tools

    return {
        "$schema": f"http://cyclonedx.org/schema/bom-{SPEC_VERSION}.schema.json",
        "bomFormat": "CycloneDX",
        "specVersion": SPEC_VERSION,
        "version": 1,
        "metadata": {
            "tools": {"components": tools},
            "component": {"bom-ref": ROOT, "type": "application", "name": "", "version": ""},
        },
        "components": components,
        "dependencies": [{"ref": ref, "dependsOn": refs} for ref, refs in dependencies.items()],
    }


def _content_ref(comp: dict) -> str:
    if comp.get("purl"):
        return comp["purl"]
    ref = f"{comp.get('type', 'library')}:{comp.get('name', '')}@{comp.get('version', '')}"
    sha256 = next((h["content"] for h in comp.get("hashes", []) if h.get("alg") == "SHA-256"), None)
    return f"{ref}#sha256:{sha256}" if sha256 else ref


def _remap(node: object, mapping: dict[str, str]) -> object:
    if isinstance(node, dict):
        result = {}
        for key, value in node.items():
            if key == "ref" and isinstance(value, str):
                result[key] = mapping.get(value, value)
            elif key in REF_LIST_KEYS and isinstance(value, list) and all(isinstance(v, str) for v in value):
                result[key] = [mapping.get(v, v) for v in value]
            elif key == "bom-ref":
                result[key] = value
            else:
                result[key] = _remap(value, mapping)
        return result
    if isinstance(node, list):
        return [_remap(v, mapping) for v in node]
    return node


def _fix_licenses(comp: dict, spdx_ids: set[str]) -> None:
    """License ids unknown to the vendored SPDX list become names.

    Syft may know newer SPDX ids than the vendored schema; as ``id`` they
    would make the SBOM invalid, as ``name`` the information is kept.
    """
    for entry in comp.get("licenses", []):
        lic = entry.get("license")
        if isinstance(lic, dict) and "id" in lic and lic["id"] not in spdx_ids:
            lic["name"] = lic.pop("id")


def _normalize_components(components: list[dict], mapping: dict[str, str], seen: set[str]) -> list[dict]:
    """Assigns content based bom-refs, drops duplicates, sorts (recursively)."""
    result = []
    spdx_ids = spdx_license_ids()
    for comp in components:
        comp = dict(comp)
        _fix_licenses(comp, spdx_ids)
        new = _content_ref(comp)
        old = comp.get("bom-ref")
        if old is not None:
            mapping[old] = new
        if new in seen:
            continue
        seen.add(new)
        comp["bom-ref"] = new
        if "components" in comp:
            comp["components"] = _normalize_components(comp["components"], mapping, seen)
        result.append(comp)
    return sorted(result, key=lambda c: c["bom-ref"])


def finalize(doc: dict, name: str, version: str, root_fields: dict | None = None) -> dict:
    """``root_fields`` (type, supplier, licenses, purl, ...) describe the main component."""
    doc = json.loads(json.dumps(doc))  # deep copy
    doc.pop("serialNumber", None)
    doc["version"] = 1
    metadata = doc.setdefault("metadata", {})
    metadata.pop("timestamp", None)

    root_ref = f"{name}@{version}"
    mapping: dict[str, str] = {}
    root = metadata.get("component") or {}
    if root.get("bom-ref"):
        mapping[root["bom-ref"]] = root_ref
    root = {k: v for k, v in root.items() if k not in ("bom-ref", "name", "version", "purl", "cpe", "hashes")}
    metadata["component"] = {"bom-ref": root_ref, "type": root.pop("type", "application"),
                             "name": name, "version": version, **root}
    if metadata["component"]["type"] == "file":  # Syft's directory source
        metadata["component"]["type"] = "application"
    if root_fields:
        metadata["component"].update(root_fields)
        if "supplier" in root_fields:
            metadata["supplier"] = root_fields["supplier"]

    seen = {root_ref}
    doc["components"] = _normalize_components(doc.get("components", []), mapping, seen)
    doc = _remap(doc, mapping)

    if "dependencies" in doc:
        merged: dict[str, set[str]] = {}
        for dep in doc["dependencies"]:
            if dep["ref"] not in seen:
                continue
            merged.setdefault(dep["ref"], set()).update(
                d for d in dep.get("dependsOn", []) if d in seen and d != dep["ref"]
            )
        doc["dependencies"] = [
            {"ref": ref, "dependsOn": sorted(refs)} for ref, refs in sorted(merged.items())
        ]

    tools = doc["metadata"].get("tools")
    if isinstance(tools, dict) and isinstance(tools.get("components"), list):
        unique = {json.dumps(t, sort_keys=True): t for t in tools["components"]}
        tools["components"] = [unique[k] for k in sorted(unique)]
    return doc


def write(doc: dict, path: Path) -> None:
    text = json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
    with open(path, "w", encoding="utf-8", newline="\n") as file:
        file.write(text)


def read(path: Path) -> dict:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SbomError(f"{path.name} is no valid JSON: {exc}") from exc
    if not isinstance(doc, dict) or doc.get("bomFormat") != "CycloneDX":
        raise SbomError(f"{path.name} is no CycloneDX JSON document")
    return doc
