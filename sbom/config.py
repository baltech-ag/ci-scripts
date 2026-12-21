"""Loader for ``sbom-config.yaml`` (our own format, strictly validated)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from sbom import SbomError
from sbom.product import PRODUCT_INFO_KEYS, ProductInfo, parse_product_info

CONFIG_FILE = "sbom-config.yaml"
EXACT_VERSION = re.compile(r"^\d+\.\d+\.\d+$")


@dataclass(frozen=True)
class SbomConfig:
    uv_package: str | None = None
    npm_exclude: tuple[str, ...] = ()
    npm_include_dev: tuple[str, ...] = ()
    binary_paths: tuple[str, ...] = ()
    # None: derive from the project, False: no runtime, "X.Y.Z": explicit version
    python_runtime: str | bool | None = None
    # description of the main component (metadata.component), None: plain application
    product: ProductInfo | None = None
    present: bool = field(default=False, compare=False)


def _str_list(key: str, value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise SbomError(f"{CONFIG_FILE}: '{key}' must be a list of non-empty strings")
    if len(set(value)) != len(value):
        raise SbomError(f"{CONFIG_FILE}: '{key}' contains duplicates")
    return tuple(value)


def load_config(project_dir: Path) -> SbomConfig:
    path = project_dir / CONFIG_FILE
    if not path.is_file():
        return SbomConfig()
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise SbomError(f"{CONFIG_FILE}: invalid YAML: {exc}") from exc
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise SbomError(f"{CONFIG_FILE}: top level must be a mapping")

    known = {"uv-package", "npm-exclude", "npm-include-dev", "binary-paths", "python-runtime", "product"}
    unknown = sorted(str(k) for k in raw if k not in known)
    if unknown:
        raise SbomError(
            f"{CONFIG_FILE}: unknown key(s) {', '.join(unknown)} (allowed: {', '.join(sorted(known))})"
        )

    uv_package = raw.get("uv-package")
    if uv_package is not None and (not isinstance(uv_package, str) or not uv_package):
        raise SbomError(f"{CONFIG_FILE}: 'uv-package' must be a non-empty string")

    python_runtime = raw.get("python-runtime")
    if python_runtime is not None:
        if python_runtime is True:
            raise SbomError(f"{CONFIG_FILE}: 'python-runtime' must be false or an exact version X.Y.Z")
        if python_runtime is not False:
            if not isinstance(python_runtime, str) or not EXACT_VERSION.match(python_runtime):
                raise SbomError(
                    f"{CONFIG_FILE}: 'python-runtime' must be false or an exact version X.Y.Z "
                    f"(quote it in YAML), got {python_runtime!r}"
                )

    product = None
    if "product" in raw:
        if not isinstance(raw["product"], dict):
            raise SbomError(f"{CONFIG_FILE}: 'product' must be a mapping")
        unknown = sorted(str(k) for k in raw["product"] if k not in PRODUCT_INFO_KEYS)
        if unknown:
            raise SbomError(f"{CONFIG_FILE}: product: unknown key(s) {', '.join(unknown)} "
                            f"(allowed: {', '.join(sorted(PRODUCT_INFO_KEYS))})")
        product = parse_product_info(f"{CONFIG_FILE}, product", raw["product"])

    return SbomConfig(
        uv_package=uv_package,
        npm_exclude=_str_list("npm-exclude", raw["npm-exclude"]) if "npm-exclude" in raw else (),
        npm_include_dev=_str_list("npm-include-dev", raw["npm-include-dev"]) if "npm-include-dev" in raw else (),
        binary_paths=_str_list("binary-paths", raw["binary-paths"]) if "binary-paths" in raw else (),
        python_runtime=python_runtime,
        product=product,
        present=True,
    )
