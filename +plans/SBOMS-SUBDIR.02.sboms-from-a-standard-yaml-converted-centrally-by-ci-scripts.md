# SBOMs from a standard YAML, converted centrally by ci-scripts

## Context

Today the release step of ci-scripts either generates an SBOM with Syft (`.syft.yaml`)
or finalizes SBOMs a repo wrote itself in `apply-version`. In the ORG-334 workspaces,
BaltechSDK and IF Converter each carry an own converter plus drift checks (~500 lines
each, nearly identical) that turn hand-kept `sbom.source.yaml` lists into
`sboms/<product>.cdx.json`; PythonSW (Card Formatter) has a third converter and an
after-build drift check with an own YAML (`sbom-components.yaml`). The converter moves
into ci-scripts: if a project has no `.syft.yaml`, ci-scripts searches the project folder
for `sbom.source.yaml` files and derives `sboms/<product>.cdx.json` at every release.

User decisions:
- Bros2FW stays as it is (writes its build-derived SBOMs itself, ci-scripts finalizes).
- BaltechSDK, IF Converter, PythonSW keep **only their `sbom.source.yaml` files** — all
  SBOM-specific code, tasks, tests and workflow steps are removed (also: no SBOMs in
  BaltechSDK's ZIPs, nothing in its monthly release).
- One `sbom.source.yaml` per code folder (beside the vendored code), as before.

Work continues on branch `sboms-subdir` (PR #48); repo changes as local commits on the
`org-334-sbom` branches of the three workspaces (not pushed).

## Standard format `sbom.source.yaml` (ci-scripts, strictly validated)

Unifies the BaltechSDK and IF Converter formats; paths relative to the project folder.

- `product:` makes the file a product root (one SBOM each): `id` → `sboms/<id>.cdx.json`,
  `name`, `type` (application/library/firmware), `supplier` (default Baltech AG),
  optional `version` pin `{file, pattern}` (e.g. SDK baseline JSON; default: release version).
- `part:` a folder of our own that products ship: `name`, `description`, optional
  `version-file` (default: product version), `license`, `purl`.
- `depends-on:` folders whose lists the product/part also ships. A folder with `part`
  becomes its own component in the dependency graph; one without is merged into the
  folder depending on it; a path back to the product's own folder means the product
  itself (BaltechSDK: brp_lib is product and part).
- `components:` name, version, commit, type (any CycloneDX type except
  operating-system), supplier, `license` or `license-name`, purl, cpe, description,
  website, patches, `pins` (`file`, `pattern`, `value`).

Rules: unknown keys fail; purl/CPE carry version or commit; a component listed twice
must be identical; no cycles; every pin must still match; missing purl and CPE →
`::warning::` (PythonSW has such entries).

Output: components flat, dependency graph product → parts → components, patches as
pedigree, website as externalReference; then the existing finalize + schema validation.

## ci-scripts changes

- New module in `sbom/` (loader, validation, pin check, rendering), built from the
  IF Converter / BaltechSDK converters.
- Release step order: `.syft.yaml` → `sbom.source.yaml` files (existing file search,
  skipping other sub-projects) → `sboms/*.cdx.json` written by the repo → notice.
  `.syft.yaml` together with `sbom.source.yaml` fails; in the YAML case other
  `*.cdx.json` in `sboms/` fail. New CLI option `--check` (validate + pins, write
  nothing) for local use.
- `sbom/README.md` (format reference, local run), `sbom/tests/` (pytest, ported from the
  generic parts of the repos' tests).
- Plus whatever is chosen from "Candidates to move" below.

## Repo changes (all three: only `sbom.source.yaml` remains)

- **BaltechSDK**: delete `tools/sbom.py`, `tools/test_sbom.py`, the SBOM tasks, SBOM
  writing in `apply-version`/`apply-monthly-version`, SBOM entries of both ZIPs, the
  monthly-release SBOM step, the `pyyaml` dependency, the CLAUDE.md section and
  `sboms/`. Add `product:` to `brp_lib/` (depends-on `bindings/python/brp_lib`),
  `bindings/c/`, `bindings/python/baltech_sdk/` (SDK versions pinned from
  `bindings/baltech_sdk.release.json`).
- **IF Converter**: delete `tools/sbom.py`, `tests/unit/test_sbom.py`, the SBOM tasks and
  the SBOM part of `apply-version`, the deploy-workflow check step, docs/CLAUDE.md
  sections, `sboms/`. Add `product:` to `zephyr/` and `middleware/`; drop `module`,
  `not-shipped` and pins into `deps/` (only checkable after a firmware build).
- **PythonSW**: delete `sbom_tools/` completely, the `sbom`/`sbom-check` tasks, the
  drift check in `build`, the unit-test call, `pyyaml` in tox.ini, the CLAUDE.md section
  and `sboms/`. `sbom-components.yaml` → `sbom.source.yaml` (product `card_formatter`;
  files/modules/verify fields dropped).
- **Bros2FW**: no change.

## Functionality lost by removing the repo code

| # | Repo | Lost | Move to ci-scripts? |
|---|------|------|---------------------|
| 1 | BaltechSDK, IFC | pins checked in unit tests / on every CI run → now checked only when the release runs (drift fails the release instead of the PR) | **Yes**: an org workflow template (like `org-jira-pr`) running `--check` on PRs gives the early warning for every repo without repo code |
| 2 | BaltechSDK | every folder in `brp_lib/thirdparty` must be covered by an entry (a newly vendored library cannot be forgotten) | **Yes**, generic: top-level key `vendored: <dir>` — each subfolder must contain a pinned file |
| 3 | BaltechSDK | runtime dependencies in each Python package's `pyproject.toml` == its list | **Yes**, generic for Python products: key `python-package: <dir>` comparing `pyproject.toml` dependencies with the `pkg:pypi` components |
| 4 | IFC | every west module in `west.yml`'s allow-list is listed or marked not-shipped | Possible (reads only `west.yml`, which is in the repo), but Zephyr-specific — only worth it if more Zephyr products come |
| 5 | IFC | module commits vs Zephyr's own manifest, purl/CPE vs module metadata, pins into `deps/` | No: needs the west checkout, which only exists after the firmware build, not in the release step |
| 6 | PythonSW | after-build check: every file in `dist/` and module in `library.zip` owned by a component; versions probed in the Python 2.7 build env | No: needs the build output and the Py2.7 environment the release runner does not have |
| 7 | all | local `generate-sboms` task | Replaced by the ci-scripts CLI (documented in `sbom/README.md`) |
| 8 | all | CLAUDE.md "update the list in the same commit" guidance | Not code; recommend keeping a 2-line hint per repo (otherwise agents won't know the list exists) |
| 9 | BaltechSDK, IFC, PythonSW | SBOMs committed between releases; BaltechSDK SBOMs in the ZIPs | Dropped by decision; SBOMs exist in every release commit |

## Verification

- ci-scripts: `uv run pytest sbom/tests`; run the CLI on each repo workspace (generate,
  `--check`, twice for byte-identical output) and compare components with the SBOMs the
  repos' converters produced before removal (expected differences: dependency edges,
  normalisation, file names). Bros2FW: existing finalize on its committed SBOMs.
- Repos: remaining test suites still pass (nothing imports the removed code).
- No push; report commits per repo. Repos depend on PR #48 being merged.
