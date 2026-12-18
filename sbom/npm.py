"""npm dependencies (package-lock.json) reduced to what is shipped.

Syft drops entries marked ``dev`` but keeps ``devOptional`` ones (e.g.
typescript as optional peer of a runtime package) and cannot know which
dependencies are build tools (``npm-exclude``) or which dev dependencies are
shipped (``npm-include-dev``). So the lock file is filtered along its
dependency graph first and Syft scans the filtered copy.
"""
from __future__ import annotations

import json
import tempfile
from collections import deque
from pathlib import Path

from sbom import SbomError, log
from sbom.syft import Part, Syft, mark_source, part_from_syft


class NpmLock:
    def __init__(self, path: Path):
        self.path = path
        data = json.loads(path.read_text(encoding="utf-8"))
        if "packages" not in data:
            raise SbomError(
                f"{path}: lockfileVersion {data.get('lockfileVersion')} is not supported "
                "(needs lockfileVersion 2 or 3, run a current npm install)"
            )
        self.data = data
        self.packages: dict[str, dict] = data["packages"]
        self.root = self.packages.get("", {})

    def resolve(self, from_key: str, name: str) -> str | None:
        """Node's module resolution: nearest node_modules/<name> upwards."""
        parts = from_key.split("/") if from_key else []
        for i in range(len(parts), -1, -1):
            base = "/".join(parts[:i])
            candidate = f"{base}/node_modules/{name}" if base else f"node_modules/{name}"
            entry = self.packages.get(candidate)
            if entry is not None:
                return candidate
        return None

    def edges(self, key: str) -> list[str]:
        entry = self.packages.get(key, {})
        if entry.get("link"):
            target = entry.get("resolved")
            return [target] if target in self.packages else []
        optional_peers = {n for n, meta in entry.get("peerDependenciesMeta", {}).items() if meta.get("optional")}
        names = (
            list(entry.get("dependencies", {}))
            + list(entry.get("optionalDependencies", {}))
            + [n for n in entry.get("peerDependencies", {}) if n not in optional_peers]
        )
        result = []
        for name in names:
            target = self.resolve(key, name)
            if target is not None:
                result.append(target)
        return result

    def reachable(self, start: list[str]) -> set[str]:
        seen: set[str] = set()
        queue = deque(start)
        while queue:
            key = queue.popleft()
            if key in seen:
                continue
            seen.add(key)
            queue.extend(self.edges(key))
        return seen


def filter_lock(lock: NpmLock, exclude: tuple[str, ...], include_dev: tuple[str, ...]) -> tuple[dict, dict]:
    """Returns the filtered lock data and statistics.

    ``exclude``/``include_dev`` only contain names that exist in this lock
    (checked by the caller across all locks).
    """
    root_deps = {
        **lock.root.get("dependencies", {}),
        **lock.root.get("optionalDependencies", {}),
        **lock.root.get("peerDependencies", {}),
    }
    prod_roots = [lock.resolve("", n) for n in root_deps if n not in exclude]
    dev_roots = [lock.resolve("", n) for n in include_dev]
    prod = lock.reachable([k for k in prod_roots if k])
    dev = lock.reachable([k for k in dev_roots if k])

    kept: dict[str, dict] = {}
    stats = {"total": len(lock.packages) - 1, "dev": 0, "devOptional": 0, "excluded": 0, "unreachable": 0}
    for key, entry in lock.packages.items():
        if key == "":
            continue
        if key in dev:
            pass
        elif key not in prod:
            if entry.get("dev"):
                stats["dev"] += 1
            elif entry.get("devOptional"):
                stats["devOptional"] += 1
            elif exclude:
                stats["excluded"] += 1
            else:
                stats["unreachable"] += 1
            continue
        elif entry.get("dev") or entry.get("devOptional"):
            stats["devOptional" if entry.get("devOptional") else "dev"] += 1
            continue
        kept[key] = {k: v for k, v in entry.items() if k not in ("dev", "devOptional")}

    # without name/version Syft does not list the project itself as a dependency
    root = {k: v for k, v in lock.root.items() if k not in ("devDependencies", "name", "version")}
    data = {k: v for k, v in lock.data.items() if k not in ("name", "version")}
    data["packages"] = {"": root, **kept}
    stats["kept"] = len(kept)
    return data, stats


def check_names(locks: list[NpmLock], exclude: tuple[str, ...], include_dev: tuple[str, ...]) -> None:
    for name in exclude:
        if not any(name in {**lk.root.get("dependencies", {}), **lk.root.get("optionalDependencies", {})} for lk in locks):
            raise SbomError(f"npm-exclude: '{name}' is no (optional) dependency of any package-lock.json root")
    for name in include_dev:
        if not any(name in lk.root.get("devDependencies", {}) for lk in locks):
            raise SbomError(f"npm-include-dev: '{name}' is no devDependency of any package-lock.json root")


def scan_npm_lock(syft: Syft, project_dir: Path, lock: NpmLock, exclude: tuple[str, ...],
                  include_dev: tuple[str, ...]) -> Part:
    rel = lock.path.relative_to(project_dir).as_posix()
    root_names = set(lock.root.get("dependencies", {})) | set(lock.root.get("optionalDependencies", {}))
    data, stats = filter_lock(
        lock,
        tuple(n for n in exclude if n in root_names),
        tuple(n for n in include_dev if n in lock.root.get("devDependencies", {})),
    )
    log(
        f"  {rel}: {stats['total']} entries -> {stats['kept']} shipped "
        f"(dropped: {stats['dev']} dev, {stats['devOptional']} devOptional, "
        f"{stats['excluded']} via npm-exclude, {stats['unreachable']} unreachable)"
    )
    with tempfile.TemporaryDirectory(prefix="sbom-npm-") as tmp:
        (Path(tmp) / "package-lock.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
        part = part_from_syft(f"npm:{rel}", syft.scan(f"dir:{tmp}"))
    mark_source(part.components, part.source)
    log(f"  -> {len(part.components)} npm packages")
    return part
