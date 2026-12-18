"""Generates/finalizes the SBOMs in ``<project folder>/sboms/`` for a release (see sbom/README.md).

Usage::

    python -m sbom.generate_sbom <project-dir> --name <project-name> --version <version> [--syft <path>]

Variant 1: ``.syft.yaml`` exists -> scan only the defined inputs centrally and
write ``sboms/<project-name>.cdx.json``.
Variant 2: no ``.syft.yaml`` but ``sboms/*.cdx.json`` exist (written by
apply-version, e.g. one per hardware) -> only finalize and validate each of them.
Otherwise nothing is done.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from sbom import SbomError, log, notice
from sbom.binaries import expand, scan_binary
from sbom.config import CONFIG_FILE, SbomConfig, load_config
from sbom.docker import final_base_image, scan_base_image
from sbom.finalize import finalize, merge, read, write
from sbom.npm import NpmLock, check_names, scan_npm_lock
from sbom.python_deps import scan_uv_lock
from sbom.python_runtime import python_runtime, runtime_version
from sbom.syft import Part, Syft, find_syft
from sbom.validate import validate

SYFT_CONFIG = ".syft.yaml"
SBOM_DIR = "sboms"
SBOM_SUFFIX = ".cdx.json"
LEGACY_SBOM_FILE = "sbom.cdx.json"
SKIP_DIRS = {"node_modules", "venv", "__pycache__"}


def find_files(project_dir: Path, name: str) -> list[Path]:
    """Files called ``name`` in the project folder and below.

    Skips hidden folders (.git, .venv, .tox, ...), node_modules and folders of
    other sub-projects (containing their own VERSION file).
    """
    found = []
    for current, dirs, files in os.walk(project_dir):
        current_path = Path(current)
        dirs[:] = sorted(
            d for d in dirs
            if not d.startswith(".") and d not in SKIP_DIRS and not (current_path / d / "VERSION").is_file()
        )
        if name in files:
            found.append(current_path / name)
    return sorted(found, key=lambda p: p.relative_to(project_dir).as_posix())


def collect_parts(syft: Syft, project_dir: Path, config: SbomConfig) -> list[Part]:
    parts: list[Part] = []
    dockerfile = project_dir / "Dockerfile"
    base_image = final_base_image(dockerfile) if dockerfile.is_file() else None  # fail fast on unpinned FROM

    uv_locks = find_files(project_dir, "uv.lock")
    for lock in uv_locks:
        log(f"Python dependencies from {lock.relative_to(project_dir).as_posix()}")
        parts.append(scan_uv_lock(syft, project_dir, lock, config.uv_package))
    if config.uv_package and not uv_locks:
        raise SbomError(f"{CONFIG_FILE}: uv-package is set but there is no uv.lock")

    npm_locks = [NpmLock(p) for p in find_files(project_dir, "package-lock.json")]
    if (config.npm_exclude or config.npm_include_dev) and not npm_locks:
        raise SbomError(f"{CONFIG_FILE}: npm-exclude/npm-include-dev set but there is no package-lock.json")
    check_names(npm_locks, config.npm_exclude, config.npm_include_dev)
    for lock in npm_locks:
        log(f"npm dependencies from {lock.path.relative_to(project_dir).as_posix()}")
        parts.append(scan_npm_lock(syft, project_dir, lock, config.npm_exclude, config.npm_include_dev))

    if dockerfile.is_file():
        log("Docker base image from Dockerfile")
        if base_image is None:
            log("  final stage is FROM scratch, no base image")
        else:
            parts.append(scan_base_image(syft, base_image))

    if config.python_runtime is False:
        log("Python runtime: disabled by python-runtime: false")
    elif uv_locks and not dockerfile.is_file() or isinstance(config.python_runtime, str):
        lock_dir = uv_locks[0].parent if uv_locks else project_dir
        version = runtime_version(lock_dir, project_dir, config.python_runtime or None)
        log(f"Python runtime {version} bundled into the application")
        parts.append(python_runtime(version))

    binaries = expand(project_dir, config.binary_paths)
    if binaries:
        log("Shipped binaries from binary-paths")
    for path in binaries:
        parts.append(scan_binary(syft, project_dir, path))

    if not parts:
        raise SbomError(
            f"{SYFT_CONFIG} exists but no input was found (uv.lock, package-lock.json, "
            f"Dockerfile, binary-paths in {CONFIG_FILE})"
        )
    return parts


def _finalize_and_write(doc: dict, name: str, version: str, output: Path) -> None:
    doc = finalize(doc, name, version)
    try:
        validate(doc)
    except SbomError as exc:
        raise SbomError(f"{SBOM_DIR}/{output.name}: {exc}") from exc
    write(doc, output)
    log(f"Wrote {SBOM_DIR}/{output.name} ({len(doc.get('components', []))} components, "
        f"CycloneDX {doc['specVersion']})")


def _product_name(doc: dict, path: Path) -> str:
    """Name written by the project into metadata.component, else the file name."""
    component = doc.get("metadata", {}).get("component") or {}
    name = component.get("name")
    return name if isinstance(name, str) and name else path.name[:-len(SBOM_SUFFIX)]


def generate(project_dir: Path, name: str, version: str, syft_path: str | None) -> list[Path]:
    project_dir = project_dir.resolve()
    if not project_dir.is_dir():
        raise SbomError(f"project folder {project_dir} does not exist")
    sbom_dir = project_dir / SBOM_DIR
    syft_config = project_dir / SYFT_CONFIG
    if (project_dir / LEGACY_SBOM_FILE).is_file():
        raise SbomError(f"{LEGACY_SBOM_FILE} in the project folder is no longer supported, "
                        f"SBOMs are expected in {SBOM_DIR}/*{SBOM_SUFFIX}")
    existing = sorted(sbom_dir.glob(f"*{SBOM_SUFFIX}")) if sbom_dir.is_dir() else []

    if syft_config.is_file():
        output = sbom_dir / f"{name}{SBOM_SUFFIX}"
        others = [p.name for p in existing if p != output]
        if others:
            raise SbomError(f"{SYFT_CONFIG} generates {SBOM_DIR}/{output.name}, but {SBOM_DIR}/ also contains "
                            f"{', '.join(others)} (do not mix central generation with project-written SBOMs)")
        log(f"Variant 1: {SYFT_CONFIG} found, generating SBOM centrally for {name} {version}")
        config = load_config(project_dir)
        syft = Syft(find_syft(syft_path), syft_config)
        doc = merge(collect_parts(syft, project_dir, config))
        sbom_dir.mkdir(exist_ok=True)
        _finalize_and_write(doc, name, version, output)
        return [output]
    if (project_dir / CONFIG_FILE).is_file():
        raise SbomError(f"{CONFIG_FILE} is only used together with {SYFT_CONFIG}, which is missing")
    if existing:
        log(f"Variant 2: {len(existing)} SBOM(s) provided by the project in {SBOM_DIR}/, "
            f"finalizing them for version {version}")
        for path in existing:
            doc = read(path)
            _finalize_and_write(doc, _product_name(doc, path), version, path)
        return existing
    notice(f"No SBOM generated: neither {SYFT_CONFIG} nor {SBOM_DIR}/*{SBOM_SUFFIX} "
           f"in {project_dir.name or project_dir}")
    return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("project_dir", type=Path, help="folder containing VERSION (dirname of version-file)")
    parser.add_argument("--name", required=True, help="project name (release-context output project-name)")
    parser.add_argument("--version", required=True, help="release version (release-context output version)")
    parser.add_argument("--syft", help="path of the Syft executable (default: $SYFT or syft on PATH)")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="backslashreplace")
    try:
        generate(args.project_dir, args.name, args.version, args.syft)
    except SbomError as exc:
        if os.environ.get("GITHUB_ACTIONS"):
            message = str(exc).replace("%", "%25").replace("\r", "").replace("\n", "%0A")
            print(f"::error title=SBOM::{message}", flush=True)
        else:
            print(f"ERROR: {exc}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
