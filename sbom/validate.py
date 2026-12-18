"""Validation against the vendored CycloneDX JSON schemas (1.5 / 1.6)."""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from jsonschema import Draft7Validator
from referencing import Registry, Resource

from sbom import SbomError

SCHEMA_DIR = Path(__file__).parent / "schema"
SUPPORTED = ("1.5", "1.6")


def spdx_license_ids() -> set[str]:
    return set(json.loads((SCHEMA_DIR / "spdx.schema.json").read_text(encoding="utf-8"))["enum"])


def _registry() -> Registry:
    resources = []
    for path in SCHEMA_DIR.glob("*.json"):
        schema = json.loads(path.read_text(encoding="utf-8"))
        resources.append((schema["$id"], Resource.from_contents(schema)))
    return Registry().with_resources(resources)


def validate(doc: dict) -> None:
    spec = doc.get("specVersion")
    if spec not in SUPPORTED:
        raise SbomError(f"CycloneDX specVersion {spec!r} not supported (supported: {', '.join(SUPPORTED)})")
    schema = json.loads((SCHEMA_DIR / f"bom-{spec}.schema.json").read_text(encoding="utf-8"))
    validator = Draft7Validator(schema, registry=_registry(), format_checker=Draft7Validator.FORMAT_CHECKER)
    errors = sorted(validator.iter_errors(doc), key=lambda e: list(e.absolute_path))
    if errors:
        details = "\n".join(
            f"  {'/'.join(str(p) for p in e.absolute_path) or '<root>'}: {e.message[:300]}" for e in errors[:20]
        )
        raise SbomError(f"SBOM does not match CycloneDX {spec} schema ({len(errors)} errors):\n{details}")

    refs: list[str] = []

    def collect(components: list[dict]) -> None:
        for comp in components:
            if "bom-ref" in comp:
                refs.append(comp["bom-ref"])
            collect(comp.get("components", []))

    collect(doc.get("components", []))
    root_ref = doc.get("metadata", {}).get("component", {}).get("bom-ref")
    if root_ref:
        refs.append(root_ref)
    duplicates = sorted(r for r, n in Counter(refs).items() if n > 1)
    if duplicates:
        raise SbomError(f"SBOM has duplicate bom-refs: {', '.join(duplicates[:10])}")
    known = set(refs)
    for dep in doc.get("dependencies", []):
        unknown = [r for r in [dep["ref"], *dep.get("dependsOn", [])] if r not in known]
        if unknown:
            raise SbomError(f"SBOM dependency graph references unknown bom-refs: {', '.join(unknown[:10])}")
