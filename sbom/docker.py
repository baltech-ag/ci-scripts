"""Docker base image of the final stage of a Dockerfile.

Rule: every FROM that references an image must be pinned literally as
``image:tag@sha256:<digest>`` (no ARG/ENV substitution). The digest makes
the SBOM reproducible, the tag keeps it readable, Dependabot updates both.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from sbom import SbomError, log
from sbom.syft import Part, Syft, mark_source, part_from_syft

PLATFORM = "linux/amd64"
FROM_LINE = re.compile(r"^FROM\s+(?P<args>.*)$", re.IGNORECASE)
PINNED = re.compile(r"^(?P<image>[^@\s]+):(?P<tag>[^:/@\s]+)@(?P<digest>sha256:[0-9a-f]{64})$")


@dataclass(frozen=True)
class BaseImage:
    image: str
    tag: str
    digest: str

    @property
    def reference(self) -> str:
        return f"{self.image}:{self.tag}@{self.digest}"

    def component(self) -> dict:
        first, _, rest = self.image.partition("/")
        if rest and ("." in first or ":" in first or first == "localhost"):
            registry, path = first, rest
        else:
            registry, path = "index.docker.io", self.image if rest else f"library/{self.image}"
        name = path.rsplit("/", 1)[-1].lower()
        purl = (
            f"pkg:oci/{name}@{quote(self.digest, safe='')}"
            f"?arch=amd64&repository_url={quote(registry + '/' + path, safe='/')}&tag={quote(self.tag, safe='')}"
        )
        return {
            "type": "container",
            "name": self.image,
            "version": self.tag,
            "purl": purl,
            "hashes": [{"alg": "SHA-256", "content": self.digest.split(":", 1)[1]}],
            "properties": [
                {"name": "baltech:docker:digest", "value": self.digest},
                {"name": "baltech:docker:platform", "value": PLATFORM},
                {"name": "baltech:docker:tag", "value": self.tag},
            ],
        }


def _instructions(text: str) -> list[str]:
    """Logical lines (continuations joined, comments dropped)."""
    result, current = [], ""
    for line in text.splitlines():
        stripped = line.strip()
        if not current and (not stripped or stripped.startswith("#")):
            continue
        if stripped.startswith("#"):
            continue
        if stripped.endswith("\\"):
            current += stripped[:-1] + " "
            continue
        result.append(current + stripped)
        current = ""
    if current:
        result.append(current)
    return result


def final_base_image(dockerfile: Path) -> BaseImage | None:
    """Base image of the last stage; ``None`` for ``FROM scratch``."""
    stages: dict[str, BaseImage | None] = {}
    final: BaseImage | None = None
    found = False
    errors = []
    for instruction in _instructions(dockerfile.read_text(encoding="utf-8")):
        match = FROM_LINE.match(instruction)
        if not match:
            continue
        tokens = [t for t in match["args"].split() if not t.startswith("--")]
        if not tokens:
            raise SbomError(f"{dockerfile.name}: invalid FROM: {instruction}")
        ref = tokens[0]
        alias = tokens[2].lower() if len(tokens) >= 3 and tokens[1].lower() == "as" else None
        if ref.lower() in stages:
            base = stages[ref.lower()]
        elif ref.lower() == "scratch":
            base = None
        else:
            pinned = PINNED.match(ref)
            if "$" in ref or not pinned:
                errors.append(ref)
                base = None
            else:
                base = BaseImage(pinned["image"], pinned["tag"], pinned["digest"])
        if alias:
            stages[alias] = base
        final, found = base, True
    if errors:
        raise SbomError(
            f"{dockerfile.name}: every FROM must be pinned literally as image:tag@sha256:<digest> "
            f"(no ARG variables); not pinned: {', '.join(errors)}"
        )
    if not found:
        raise SbomError(f"{dockerfile.name}: no FROM instruction found")
    return final


def scan_base_image(syft: Syft, base: BaseImage) -> Part:
    log(f"  final base image {base.reference}")
    doc = syft.scan(f"registry:{base.reference}", "--platform", PLATFORM)
    anchor = base.component()
    part = part_from_syft("docker:Dockerfile", doc, anchor=anchor)
    mark_source(part.components + [anchor], part.source)
    log(f"  -> {len(part.components)} components in base image")
    return part
