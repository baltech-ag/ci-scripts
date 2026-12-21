# SBOM generation (CRA)

Every release creates the CycloneDX SBOMs of a project in the folder `sboms/`
of the **project folder** and commits them as part of the
`[release] <project> <version>` commit:

- single repo: repository root
- multirepo: the sub-project folder containing `VERSION`

There is one self-contained SBOM per shipped product, `sboms/<product>.cdx.json`
(e.g. one per hardware for firmware). `.syft.yaml`, `sbom-config.yaml` and
`sbom.source.yaml` stay in the project folder (or below it) itself. A `sbom.cdx.json` directly in the project folder
(old layout) fails the step.

The step "Generate SBOM" of the job "Create PR" in
`.github/workflows/release-actions.yml` runs after `apply-version` and before the
release commit. It uses [Syft](https://github.com/anchore/syft) v1.58.0 (pinned)
and [uv](https://docs.astral.sh/uv/). The SBOM is meant to be checked with
[Grype](https://github.com/anchore/grype).

What happens depends on the project folder:

| project folder contains                  | behaviour                                              |
|------------------------------------------|--------------------------------------------------------|
| `.syft.yaml`                             | **Variant 1**: `sboms/<project-name>.cdx.json` is generated centrally with Syft |
| `sbom.source.yaml` (in it or below)      | **Variant 2**: `sboms/<product-id>.cdx.json` per product is generated from hand-kept component lists |
| none of them, but `sboms/*.cdx.json`     | **Variant 3**: SBOMs written by `apply-version` are finalized and validated |
| nothing of that                          | notice in the log, no SBOM                             |

`.syft.yaml` together with `sbom.source.yaml` fails the step. In Variants 1 and 2,
any other `*.cdx.json` in `sboms/` fails the step, too (stale or project-written
SBOMs must not mix with generated ones).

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

# description of the main component (metadata.component); without it the
# product is a plain "application" with name and version only
product:
  type: library            # application (default) | library | firmware
  supplier: Baltech AG     # default
  license: MIT             # SPDX id or expression, or instead: license-name: <free text>
  purl: pkg:github/baltech-ag/bec2format@v{version}   # {version} = release version, mandatory in a purl
  description: ...         # optional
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

## Variant 2: hand-kept component lists (`sbom.source.yaml`)

For projects whose shipped third-party code carries no package metadata a scanner
could find (vendored C sources, firmware modules, prebuilt DLLs, a Python 2.7
runtime bundled by py2exe, ...). Every folder that brings third-party code into a
product keeps the list of that code beside it in `sbom.source.yaml`; ci-scripts
searches the project folder for these files (like the lock files of Variant 1)
and writes one SBOM per product. The project contains no SBOM code of its own.

```yaml
product:                  # this folder is the root of a product -> sboms/<id>.cdx.json
  id: firmware
  name: Ethernet Converter Firmware
  # type, supplier, license / license-name, purl, description: as the product
  # block of sbom-config.yaml (Variant 1); {version} is the product version
  type: firmware
  version:                # optional; default: the release version
    file: bindings/baltech_sdk.release.json
    pattern: '"versions": \{[^}]*"c": "([^"]+)"'
  depends-on: [bindings/python/brp_lib]   # optional: shipped by the product only, not by the part below

part:                     # our own code in this folder, shipped by other products
  name: ifconverter-core
  description: Shared core of the Ethernet Converter products.
  version-file: VERSION   # optional; default: the version of the product shipping it
  license: MIT            # optional

depends-on:               # folders whose lists this product/part ships, too
  - ifconverter

vendored: brp_lib/thirdparty   # optional: every sub-folder must contain a file some pin names

python-package: true      # optional: the runtime dependencies of the pyproject.toml beside
                          # this file must be exactly its pkg:pypi components

components:
  - name: miniz
    version: 3.0.2        # strings only, quote numbers ("214")
    commit: ...           # optional, if the version is a commit or the purl names one
    type: library         # any CycloneDX type except operating-system; default library
    supplier: Rich Geldreich
    license: MIT          # SPDX id or expression, or instead: license-name: <free text>
    purl: pkg:github/richgel999/miniz@3.0.2
    cpe: cpe:2.3:a:miniz_project:miniz:3.0.2:*:*:*:*:*:*:*
    description: ZIP/deflate library.   # optional
    website: https://...  # optional, becomes an externalReference
    patches: zephyr/patches/zephyr      # optional folder of *.patch, becomes pedigree
    pins:                 # where the build pins the version
      - file: tasks.py
        pattern: '^MINIZ_VERSION = "([^"]+)"'
        value: ...        # optional: expected value if it is not the version/commit
```

Paths are relative to the project folder. In `depends-on`, a folder **with**
`part` becomes a component of its own in the dependency tree (depending on its
components); a folder **without** `part` is merged into the one depending on it;
a path back to the product's own folder means the product itself (a part that is
also shipped as product on its own is not listed in its own SBOM). A part's purl is
always `pkg:generic/baltech/<name>@<version>`, the same in every repository.

Checks (they fail the release, and `--check` runs them without writing):

- unknown keys, missing mandatory keys, non-string values
- a purl that does not carry the version or commit (left behind by a bump); a CPE
  without them, or a component with neither purl nor CPE, only gives a warning
- a pin whose file is missing, whose pattern no longer matches, or which finds a
  different value (numeric groups are joined with `.` and lose leading zeros)
- a `vendored` sub-folder no pin points into, `python-package` mismatches
- the same purl listed differently in two lists of one product, `depends-on` cycles,
  a list no product uses, no product at all

What these lists cannot check (it would need the build): whether everything the
build compiles in is listed. Update the list in the same change as the build.

The pull request check `templates/org-sbom-check.yml` (reusable workflow
`.github/workflows/sbom-check.yml`) runs `--check` for every project folder of a
repository, so a stale list fails the pull request instead of the release.

## Variant 3: SBOM from `apply-version`

Projects that cannot be covered by Variant 1 or 2 (e.g. firmware) write their SBOMs
(CycloneDX JSON 1.5 or 1.6) themselves in `apply-version`, one
`sboms/<product>.cdx.json` per shipped product (e.g. per hardware). The step
finalizes and validates every `sboms/*.cdx.json` in place. The product name is
taken from `metadata.component.name` written by the project, otherwise from the
file name.

## Finalize (all variants)

- `metadata.component` gets the product name (Variant 1: project name, Variant 2:
  `product.name`) and the version (Variant 2: the product's version)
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

Needs uv, for Variant 1 also Syft 1.58.0 (`syft` on PATH, `SYFT=<path>` or
`--syft <path>`). `--check` only validates and writes nothing:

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
| `source_yaml.py` | Variant 2: loading, checking and rendering `sbom.source.yaml` |
| `tests/` | pytest tests (Variant 2) |
| `config.py` | loading and validating `sbom-config.yaml` |
| `product.py` | the `product:` block (main component) of both config formats |
| `syft.py` | running Syft (file cataloging off, `.syft.yaml` as config) |
| `python_deps.py` | `uv export` + git dependencies |
| `npm.py` | filtering `package-lock.json` along its dependency graph |
| `docker.py` | Dockerfile parsing, digest rule, base image scan |
| `python_runtime.py` | CPython runtime and bundled native libraries |
| `binaries.py` | `binary-paths` |
| `finalize.py` | merging, deterministic normalization, writing |
| `validate.py` | schema and bom-ref validation |
| `schema/` | CycloneDX JSON schemas 1.5/1.6 (spec tag 1.6.1) and SPDX license list (spec commit fa52ed6), Apache License 2.0 |
