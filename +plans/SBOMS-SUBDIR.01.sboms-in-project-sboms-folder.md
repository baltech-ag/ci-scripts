# SBOMs in `<project>/sboms` folder

## Context

ORG-334 follow-up. All SBOMs of a project live in `<project folder>/sboms/`
instead of a single `<project folder>/sbom.cdx.json`. A project may ship several
products (e.g. firmware: one SBOM per hardware), each gets its own SBOM file.
Decision (user): no splitting into per-ecosystem sub-SBOMs; every SBOM is
self-contained.

## Changes

- Variant 1 (`.syft.yaml` in project folder): unchanged generation, output is
  `sboms/<project-name>.cdx.json` (folder created). Fails if `sboms/` already
  contains other `*.cdx.json` files (no mixing with project-written SBOMs).
- Variant 2 (no `.syft.yaml`): every `sboms/*.cdx.json` written by apply-version
  is finalized and validated in place. Version = release version; product name
  = the name the project wrote into `metadata.component`, else the file stem.
- Neither: notice, nothing.
- An old `<project folder>/sbom.cdx.json` fails the step with a hint to move it
  to `sboms/`.
- `.syft.yaml` and `sbom-config.yaml` stay in the project folder.
- README, workflow comment, module docstrings updated.

## Testing

Local runs on temporary project folders: Variant 2 with several files
(determinism, names), Variant 1 output path, mixing error, legacy file error,
none.
