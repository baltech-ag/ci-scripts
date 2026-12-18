"""Python dependencies of a uv project (uv.lock) without dev dependencies."""
from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import quote

from sbom import SbomError, log, warning
from sbom.syft import Part, Syft, mark_source, part_from_syft

# "name[extra] @ git+https://host/owner/repo(.git)@<commit>[#subdirectory=...] ; marker"
GIT_REQUIREMENT = re.compile(
    r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*@\s*git\+(?P<url>[^@\s#]+)@(?P<rev>[^\s#;]+)"
)
GITHUB_URL = re.compile(r"^https://github\.com/(?P<owner>[^/]+)/(?P<repo>[^/]+?)(?:\.git)?/?$")
COMMIT = re.compile(r"^[0-9a-f]{40}$")


def uv_export(lock_dir: Path, package: str | None) -> str:
    args = [
        "uv", "export", "--frozen", "--no-dev", "--no-emit-project", "--no-hashes",
        "--format", "requirements-txt",
    ]
    if package:
        args += ["--package", package]
    log(f"  {' '.join(args)}  (in {lock_dir})")
    result = subprocess.run(args, cwd=lock_dir, capture_output=True, text=True, encoding="utf-8")
    if result.returncode != 0:
        raise SbomError(f"uv export failed in {lock_dir}:\n{result.stderr.strip()}")
    return result.stdout


def git_components(requirements: str) -> list[dict]:
    """Git dependencies, which Syft silently drops from requirements files."""
    components = []
    for line in requirements.splitlines():
        match = GIT_REQUIREMENT.match(line.strip())
        if not match:
            continue
        name, url, rev = match["name"], match["url"], match["rev"]
        if not COMMIT.match(rev):
            raise SbomError(f"git dependency {name} is not locked to a commit: {line.strip()}")
        github = GITHUB_URL.match(url)
        if github:
            purl = f"pkg:github/{github['owner'].lower()}/{github['repo'].lower()}@{rev}"
        else:
            purl = f"pkg:generic/{quote(name.lower())}@{rev}?vcs_url={quote('git+' + url + '@' + rev, safe='')}"
        components.append({
            "type": "library",
            "name": name,
            "version": rev,
            "purl": purl,
            "externalReferences": [{"type": "vcs", "url": f"{url}@{rev}"}],
            "properties": [{"name": "syft:package:language", "value": "python"}],
        })
    return components


def check_unsupported(requirements: str, lock: str) -> None:
    for line in requirements.splitlines():
        stripped = line.strip()
        if stripped.startswith("-e ") or re.match(r"^\S+\s*@\s*file:", stripped):
            # workspace members / path dependencies are our own code
            warning(f"{lock}: local requirement not listed in SBOM: {stripped}")


def scan_uv_lock(syft: Syft, project_dir: Path, lock: Path, package: str | None) -> Part:
    rel = lock.relative_to(project_dir).as_posix()
    requirements = uv_export(lock.parent, package)
    check_unsupported(requirements, rel)
    with tempfile.TemporaryDirectory(prefix="sbom-uv-") as tmp:
        (Path(tmp) / "requirements.txt").write_text(requirements, encoding="utf-8")
        part = part_from_syft(f"uv:{rel}", syft.scan(f"dir:{tmp}"))
    known = {c.get("name", "").lower().replace("_", "-") for c in part.components}
    for comp in git_components(requirements):
        if comp["name"].lower().replace("_", "-") not in known:
            part.components.append(comp)
    mark_source(part.components, part.source)
    log(f"  -> {len(part.components)} Python packages")
    return part
