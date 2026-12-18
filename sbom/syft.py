"""Running Syft and turning its output into a :class:`Part`."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from sbom import SbomError, log

SPEC_VERSION = "1.6"


@dataclass
class Part:
    """Components found by one input, before merging.

    ``anchor`` is the component the top-level components of this part hang
    below in the dependency graph (e.g. the Docker base image); ``None``
    means they hang directly below the project itself.
    """

    source: str
    components: list[dict] = field(default_factory=list)
    dependencies: list[dict] = field(default_factory=list)
    anchor: dict | None = None
    # bom-ref Syft gave the scanned source (metadata.component); refs to it
    # are redirected to the anchor / project
    source_ref: str | None = None
    tools: list[dict] = field(default_factory=list)


def find_syft(explicit: str | None) -> str:
    candidate = explicit or os.environ.get("SYFT") or shutil.which("syft")
    if not candidate or not Path(candidate).exists() and not shutil.which(candidate):
        raise SbomError("Syft not found: pass --syft, set SYFT or put syft on PATH")
    return candidate


class Syft:
    def __init__(self, executable: str, config_file: Path | None):
        self.executable = executable
        self.config_file = config_file
        version = subprocess.run(
            [executable, "version"], capture_output=True, text=True, check=True
        ).stdout
        self.version = next(
            (line.split(":", 1)[1].strip() for line in version.splitlines() if line.startswith("Version:")),
            "unknown",
        )
        log(f"Using Syft {self.version} ({executable})")

    def scan(self, source: str, *extra_args: str) -> dict:
        args = [self.executable, "scan", source, "-q", "-o", f"cyclonedx-json@{SPEC_VERSION}"]
        if self.config_file is not None:
            args += ["-c", str(self.config_file)]
        args += list(extra_args)
        env = dict(os.environ)
        # file cataloging would add hundreds of "file" components; env vars
        # override the project's .syft.yaml
        env["SYFT_FILE_METADATA_SELECTION"] = "none"
        env["SYFT_FILE_METADATA_DIGESTS"] = ""
        env["SYFT_CHECK_FOR_APP_UPDATE"] = "false"
        log(f"  syft scan {source} {' '.join(extra_args)}".rstrip())
        result = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", env=env)
        if result.returncode != 0:
            raise SbomError(f"Syft failed on {source}:\n{result.stderr.strip()}")
        return json.loads(result.stdout)


def part_from_syft(source: str, doc: dict, anchor: dict | None = None) -> Part:
    return Part(
        source=source,
        components=list(doc.get("components", [])),
        dependencies=list(doc.get("dependencies", [])),
        anchor=anchor,
        source_ref=(doc.get("metadata", {}).get("component") or {}).get("bom-ref"),
        tools=list((doc.get("metadata", {}).get("tools") or {}).get("components", [])),
    )


def mark_source(components: list[dict], source: str) -> None:
    """Records which input a component came from (property baltech:sbom:source)."""
    for comp in components:
        props = comp.setdefault("properties", [])
        if not any(p.get("name") == "baltech:sbom:source" for p in props):
            props.append({"name": "baltech:sbom:source", "value": source})
