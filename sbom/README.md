# SBOM generation (CRA)

Every release creates the CycloneDX SBOMs of a project in the folder `sboms/`
of the **project folder** and commits them as part of the
`[release] <project> <version>` commit:

- single repo: repository root
- multirepo: the sub-project folder containing `VERSION`

There is one self-contained SBOM per shipped product, `sboms/<product>.cdx.json`
(e.g. one per hardware for firmware). `.syft.yaml` and `sbom-config.yaml` stay
in the project folder itself. A `sbom.cdx.json` directly in the project folder
(old layout) fails the step.

The step "Generate SBOM" of the job "Create PR" in
`.github/workflows/release-actions.yml` runs after `apply-version` and before the
release commit. It uses [Syft](https://github.com/anchore/syft) v1.58.0 (pinned)
and [uv](https://docs.astral.sh/uv/). The SBOM is meant to be checked with
[Grype](https://github.com/anchore/grype).

What happens depends on the project folder:

| project folder contains                  | behaviour                                              |
|------------------------------------------|--------------------------------------------------------|
| `.syft.yaml`                             | **Variant 1**: `sboms/<project-name>.cdx.json` is generated centrally |
| no `.syft.yaml`, but `sboms/*.cdx.json`  | **Variant 2**: SBOMs written by `apply-version` are finalized and validated |
| neither                                  | notice in the log, no SBOM                             |

A failing SBOM step fails the release (the release branch is deleted, as for a
failing `apply-version`).

## Variant 1: central generation

`.syft.yaml` is a plain [Syft configuration](https://github.com/anchore/syft/wiki/configuration)
(it may be empty) and switches central generation on. It writes exactly one
SBOM, named after the project (release-context output `project-name`); other
`*.cdx.json` files in `sboms/` fail the step. Syft does **not** scan the
whole folder: a folder scan would also list build tools (Inno Setup, fastlane gems,
GitHub Actions, test tools, ...). Only these inputs are scanned and merged:

| input | found by | what is listed |
|-------|----------|----------------|
| Python dependencies | every `uv.lock` | `uv export --frozen --no-dev --no-emit-project` (optionally `--package <uv-package>`), i.e. runtime dependencies without dev groups. Git dependencies are added as `pkg:github/<owner>/<repo>@<commit>` (Syft drops them). |
| npm dependencies | every `package-lock.json` (lockfileVersion 2/3) | packages reachable from the root's `dependencies`/`optionalDependencies`/`peerDependencies` in the lock's dependency graph, without `dev` and `devOptional` entries, adjusted by `npm-exclude` / `npm-include-dev` |
| Docker base image | `Dockerfile` in the project folder | full content of the base image of the **final stage** (scanned from the registry for `linux/amd64`, no Docker needed), plus a `container` component with tag and digest |
| Python runtime | a `uv.lock` and **no** `Dockerfile` (Python bundled into an app, e.g. py2exe) | CPython and its bundled native libraries (OpenSSL, SQLite, zlib, expat, Tcl/Tk) with CPEs, versions read from the uv-managed interpreter of that exact Python version |
| shipped binaries | `binary-paths` in `sbom-config.yaml` | what Syft finds in each file (e.g. version resource of a DLL), always with SHA-256 |

`uv.lock` and `package-lock.json` are searched in the project folder and below,
skipping hidden folders, `node_modules`, `venv` and folders of other sub-projects
(folders with their own `VERSION`). Syft's file cataloging is switched off. If
`.syft.yaml` exists but none of the inputs is found, the step fails.

The Python runtime version is taken from (first match):
`python-runtime` in `sbom-config.yaml`, `requires-python = "==X.Y.Z"` in the
`pyproject.toml` next to `uv.lock`, an exact `.python-version` (`X.Y.Z`).
A non-exact version fails the step. Libraries or tools that do not ship a Python
runtime (e.g. packages on PyPI) set `python-runtime: false`.

### `sbom-config.yaml`

Optional, next to `.syft.yaml`, only valid together with it. Our own format,
strictly validated: unknown keys and wrong types fail the step (Syft silently
ignores unknown keys, so these settings are not in `.syft.yaml`).

```yaml
# uv workspace: export only this member (uv export --package)
uv-package: api

# root dependencies of package-lock.json that are not shipped (build tools),
# removed together with everything only they need
npm-exclude:
  - nativescript

# devDependencies that are shipped, added together with their dependencies
npm-include-dev:
  - "@nativescript/android"
  - "@nativescript/ios"

# shipped binaries, glob patterns relative to the project folder; each pattern
# must match at least one file
binary-paths:
  - baltech/comport/cp210x.dll
  - baltech/tools/vcruntime-for-local-deployment/*.dll

# exact CPython version bundled into the app ("X.Y.Z", quoted), or false
python-runtime: "3.13.16"
```

Names in `npm-exclude` must be root `dependencies`/`optionalDependencies`, names in
`npm-include-dev` root `devDependencies` of at least one `package-lock.json`.

### Docker digest rule

Every `FROM` of a `Dockerfile` that references an image must be pinned literally
by digest:

```dockerfile
FROM python:3.13.11-slim-trixie@sha256:2b9c9803c6a287cafa0a8c917211dddd23dcd2016f049690ee5219f5d3f1636e
```

- tag **and** digest, the tag is written literally (no `ARG`/`${...}` in `FROM`)
- `FROM <earlier stage>` and `FROM scratch` are allowed
- updates are done by Dependabot (`package-ecosystem: docker`), which updates tag
  and digest together

The digest is read from the Dockerfile; the SBOM therefore describes exactly the
image that is built, and the same commit always gives the same SBOM.

## Variant 2: SBOM from `apply-version`

Projects that cannot be covered by Variant 1 (e.g. firmware) write their SBOMs
(CycloneDX JSON 1.5 or 1.6) themselves in `apply-version`, one
`sboms/<product>.cdx.json` per shipped product (e.g. per hardware). The step
finalizes and validates every `sboms/*.cdx.json` in place. The product name is
taken from `metadata.component.name` written by the project, otherwise from the
file name.

## Finalize (both variants)

- `metadata.component` gets the product name (Variant 1: project name) and the
  release version
- `serialNumber` and `metadata.timestamp` are removed
- bom-refs are derived from the content (purl, otherwise type/name/version/hash),
  duplicates are merged, components and dependencies are sorted
- license ids unknown to the vendored SPDX list are kept as license names
- validation against the vendored CycloneDX JSON schema plus bom-ref consistency

The same input always gives a byte-identical SBOM.

## SBOM requirements

- list only what is **shipped** to customers (no build, test or dev tools)
- components carry a purl and, where possible, a CPE, so Grype can match them
- deterministic: no timestamps or random ids, stable order
- valid CycloneDX JSON (1.5 or 1.6), `metadata.component` = product and version
- self-contained: one SBOM per product, no references to other SBOMs

## Running locally

Needs uv and Syft 1.58.0 (`syft` on PATH, `SYFT=<path>` or `--syft <path>`):

```shell
PYTHONPATH=<ci-scripts> uv run --no-project --no-config --python 3.10 \
  --with-requirements <ci-scripts>/sbom/requirements.txt \
  python -m sbom.generate_sbom <project folder> --name <project-name> --version <version>
```

Check the result with `grype sbom:<project folder>/sboms/<product>.cdx.json`.

## Files

| file | responsibility |
|------|----------------|
| `generate_sbom.py` | command line, variant detection, collecting the Variant 1 inputs |
| `config.py` | loading and validating `sbom-config.yaml` |
| `syft.py` | running Syft (file cataloging off, `.syft.yaml` as config) |
| `python_deps.py` | `uv export` + git dependencies |
| `npm.py` | filtering `package-lock.json` along its dependency graph |
| `docker.py` | Dockerfile parsing, digest rule, base image scan |
| `python_runtime.py` | CPython runtime and bundled native libraries |
| `binaries.py` | `binary-paths` |
| `finalize.py` | merging, deterministic normalization, writing |
| `validate.py` | schema and bom-ref validation |
| `schema/` | CycloneDX JSON schemas 1.5/1.6 (spec tag 1.6.1) and SPDX license list (spec commit fa52ed6), Apache License 2.0 |
