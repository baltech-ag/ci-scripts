"""Shipped binaries (DLL/EXE) listed in ``binary-paths``."""
from __future__ import annotations

import hashlib
from pathlib import Path

from sbom import SbomError, log
from sbom.syft import Part, Syft, mark_source, part_from_syft


def expand(project_dir: Path, patterns: tuple[str, ...]) -> list[Path]:
    files: list[Path] = []
    for pattern in patterns:
        if Path(pattern).is_absolute() or ".." in Path(pattern).parts:
            raise SbomError(f"binary-paths: '{pattern}' must be relative to the project folder")
        matches = sorted(p for p in project_dir.glob(pattern) if p.is_file())
        if not matches:
            raise SbomError(f"binary-paths: '{pattern}' matches no file")
        files += [m for m in matches if m not in files]
    return files


def scan_binary(syft: Syft, project_dir: Path, path: Path) -> Part:
    rel = path.relative_to(project_dir).as_posix()
    sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    part = part_from_syft(f"binary:{rel}", syft.scan(f"file:{path}"))
    if not part.components:
        part.components = [{"type": "file", "name": path.name}]
    for comp in part.components:
        comp.setdefault("hashes", [{"alg": "SHA-256", "content": sha256}])
        comp.setdefault("properties", []).append({"name": "baltech:sbom:path", "value": rel})
    mark_source(part.components, part.source)
    log(f"  {rel}: " + ", ".join(f"{c['name']} {c.get('version', '')}".strip() for c in part.components))
    return part
