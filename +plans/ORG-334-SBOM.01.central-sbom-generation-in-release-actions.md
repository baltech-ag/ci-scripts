# Central SBOM generation in release actions

## Context

ORG-334 (CRA): every release generates a CycloneDX SBOM (Syft) that is checked
for vulnerabilities (Grype). The SBOM is written to `<project folder>/sbom.cdx.json`
(single repo: repo root; multirepo: the folder containing VERSION, i.e. dirname of
the `version-file` output) and is part of the `[release] <project> <version>`
commit. This is phase 1 (ci-scripts); product repos prepare their configs in
parallel and rely on this.

## Workflow (`.github/workflows/release-actions.yml`, job "Create PR")

- Check out ci-scripts (`inputs.ci-scripts-ref`) into `ci-scripts/` (not done there today).
- Install Syft v1.58.0 pinned (`anchore/sbom-action/download-syft`) and uv (`astral-sh/setup-uv`).
- Split "Prepare next Version": apply-version → new step "Generate SBOM"
  (`python ci-scripts/sbom/generate_sbom.py <dirname(version-file)> --name <project-name> --version <version>`)
  → commit step (`git add --all`, commit, push).
- `ci-scripts/` must not end up in the release commit: check out outside the
  workspace is not possible with actions/checkout, so check it out to
  `ci-scripts/` and exclude it from `git add` (`.git/info/exclude`).

## `sbom/` package

- `generate_sbom.py` – CLI + orchestration (variant detection, Variant 1 sources).
- `config.py` – strict loader for `sbom-config.yaml` (unknown keys → error).
- `npm.py` – package-lock.json filtering (dev, devOptional, npm-exclude, npm-include-dev).
- `docker.py` – Dockerfile FROM parsing (final stage, digest rule).
- `python_runtime.py` – CPython runtime + bundled native libs (with CPEs).
- `finalize.py` – metadata, drop serialNumber/timestamp, merge, dedupe, sort, write.
- `validate.py` + `schema/` – vendored CycloneDX 1.6 JSON schema (+ spdx/jsf refs), validation.
- Dependencies: PyYAML + jsonschema; run via `uv run --with` in CI so ci-scripts
  stays dependency-free otherwise.

### Variant 1 (`.syft.yaml` exists)
Scan only defined inputs, each with Syft (file cataloging disabled), then merge:
a) uv.lock → `uv export --frozen --no-dev --no-emit-project --no-hashes
   --format requirements-txt [--package]` into temp dir → Syft; git deps
   (`name @ git+https://github.com/<o>/<r>@<commit>`) added manually as
   `pkg:github/<o>/<r>@<commit>`.
b) package-lock.json → filtered copy of the lock in temp dir → Syft.
c) Dockerfile → final stage FROM, all FROM must be `image:tag@sha256:…`,
   scan `registry:<image>@<digest>` `--platform linux/amd64`, record tag+digest.
d) uv project without Dockerfile → CPython runtime (exact version from
   `requires-python ==X.Y.Z` / `.python-version` / config override) + OpenSSL,
   SQLite, zlib, Tcl/Tk read from the uv-managed interpreter, with CPEs.
e) `binary-paths` → Syft scan of each shipped binary.

### Variant 2 (no `.syft.yaml`, apply-version wrote `sbom.cdx.json`)
Finalize + validate only. Neither → notice, nothing.

### Finalize
metadata.component name/version, remove serialNumber + metadata.timestamp
(+ tool versions stay), dedupe by bom-ref/purl, sort components, dependencies
deterministically, validate, write with stable formatting. Byte-identical output
for identical input.

## README
New `sbom/README.md`: variants, `.syft.yaml`, `sbom-config.yaml` reference,
Docker digest rule (pinned by digest, tag literal, Dependabot), SBOM requirements.

## Testing
Local runs on fresh shallow clones of MobileIDManager, ToolSuite, MobileIDApp,
bec2format (temporary configs) and release-actions-test (single + multirepo):
Variant 1, Variant 2, none, Dockerfile FROM without digest (must fail),
determinism (run twice, compare bytes). Prepare steps for a real test release
on release-actions-test and ask the user – no push.
