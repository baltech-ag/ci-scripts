"""CPython runtime bundled into an application (e.g. py2exe) plus its native libs.

The versions of the bundled libraries are read from the uv-managed
interpreter of the exact Python version the project pins.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

try:
    import tomllib
except ImportError:  # Python < 3.11
    import tomli as tomllib

from sbom import SbomError, log
from sbom.config import EXACT_VERSION
from sbom.syft import Part, mark_source

PROBE = r"""
import json, platform
r = {"python": platform.python_version()}
try:
    import ssl; r["openssl"] = ssl.OPENSSL_VERSION
except Exception: pass
try:
    import sqlite3; r["sqlite"] = sqlite3.sqlite_version
except Exception: pass
try:
    import zlib; r["zlib"] = zlib.ZLIB_RUNTIME_VERSION
except Exception: pass
try:
    import pyexpat; r["expat"] = pyexpat.EXPAT_VERSION
except Exception: pass
try:
    import tkinter
    tcl = tkinter.Tcl()
    r["tcl"] = tcl.call("info", "patchlevel")
    # Tk is not loaded without a display; read its version from the pkgIndex next to Tcl
    import pathlib, re
    for index in pathlib.Path(tcl.eval("set tcl_library")).parent.glob("tk*/pkgIndex.tcl"):
        r.setdefault("tk", []).extend(re.findall(r"package ifneeded Tk (\S+)", index.read_text()))
except Exception: pass
print(json.dumps(r))
"""

# name -> (CPE vendor:product, pattern matched at the start; group "v" is the version)
LIBRARIES = {
    "openssl": ("openssl:openssl", r"OpenSSL (?P<v>\d+\.\d+\.\d+[a-z]?)"),
    "sqlite": ("sqlite:sqlite", r"(?P<v>\d+(?:\.\d+)+)"),
    "zlib": ("zlib:zlib", r"(?P<v>\d+(?:\.\d+)+)"),
    "expat": ("libexpat_project:libexpat", r"expat_(?P<v>\d+\.\d+\.\d+)"),
    "tcl": ("tcl:tcl", r"(?P<v>\d+(?:\.\d+)+)"),
    "tk": ("tcl:tk", r"(?P<v>\d+(?:\.\d+)+)"),
}


def runtime_version(lock_dir: Path, project_dir: Path, override: str | None) -> str:
    if override:
        return override
    pyproject = lock_dir / "pyproject.toml"
    if pyproject.is_file():
        requires = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("project", {}).get("requires-python")
        if requires:
            match = re.fullmatch(r"\s*===?\s*(\d+\.\d+\.\d+)\s*", requires)
            if match:
                return match[1]
    for folder in dict.fromkeys([project_dir, lock_dir]):
        python_version = folder / ".python-version"
        if python_version.is_file():
            value = python_version.read_text(encoding="utf-8").strip().splitlines()[0].strip()
            if EXACT_VERSION.match(value):
                return value
    raise SbomError(
        "The bundled Python version is not exact: set requires-python = \"==X.Y.Z\" in "
        "pyproject.toml, an exact .python-version, or python-runtime in sbom-config.yaml "
        "(python-runtime: false if no Python runtime is shipped)"
    )


def _component(name: str, version: str, cpe: str, extra_cpes: tuple[str, ...] = ()) -> dict:
    return {
        "type": "application" if name == "python" else "library",
        "name": name,
        "version": version,
        "cpe": f"cpe:2.3:a:{cpe}:{version}:*:*:*:*:*:*:*",
        "purl": f"pkg:generic/{name}@{version}",
        "properties": [
            {"name": "syft:cpe23", "value": f"cpe:2.3:a:{c}:{version}:*:*:*:*:*:*:*"} for c in extra_cpes
        ] + [
            # lets Grype treat it like a binary found by Syft (CPE matching)
            {"name": "syft:package:type", "value": "binary"},
        ],
    }


def python_runtime(version: str) -> Part:
    args = ["uv", "run", "--no-project", "--no-config", "--managed-python", "--python", version,
            "--", "python", "-c", PROBE]
    log(f"  uv run --no-project --managed-python --python {version} -- python -c <probe>")
    result = subprocess.run(args, capture_output=True, text=True, encoding="utf-8")
    if result.returncode != 0:
        raise SbomError(f"Could not run Python {version} via uv:\n{result.stderr.strip()}")
    found = json.loads(result.stdout.strip().splitlines()[-1])
    if found["python"] != version:
        raise SbomError(f"uv started Python {found['python']} instead of {version}")

    python = _component("python", version, "python:python", ("python_software_foundation:python",))
    libraries = []
    for name, (cpe, pattern) in LIBRARIES.items():
        raw = found.get(name)
        if name == "tk" and raw:
            raw = sorted(raw, key=lambda v: [int(x) for x in re.findall(r"\d+", v)])[-1]
        match = re.match(pattern, raw) if raw else None
        if not match:
            log(f"  {name}: not bundled / not detectable ({raw!r})")
            continue
        libraries.append(_component(name, match["v"], cpe))
    log("  -> CPython " + version + ": " + ", ".join(f"{c['name']} {c['version']}" for c in libraries))

    part = Part(source="python-runtime", components=[python] + libraries)
    part.dependencies = [{"ref": "__python__", "dependsOn": [f"__{c['name']}__" for c in libraries]}]
    python["bom-ref"] = "__python__"
    for comp in libraries:
        comp["bom-ref"] = f"__{comp['name']}__"
    mark_source(part.components, part.source)
    return part
