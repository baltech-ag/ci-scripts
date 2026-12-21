"""SBOMs from hand-kept component lists (``sbom.source.yaml``, see sbom/README.md).

Every folder that brings third-party code into a product keeps the list of that
code beside it in ``sbom.source.yaml``. A list with a ``product`` section is the
root of a product, which gets one SBOM ``sboms/<id>.cdx.json``. ``depends-on``
names further folders whose lists the product (or part) also ships:

- a folder with a ``part`` section (our own code with its own name, e.g. a shared
  core) becomes a component of its own in the dependency tree, depending on its
  own components;
- a folder without ``part`` is merged into the folder that depends on it;
- a path back to the product's own folder means the product itself (a part
  that is shipped on its own as product, too).

What keeps the lists honest is ``check()``: every ``pins`` entry names a file and
a pattern where the build pins the component's version, ``vendored`` folders must
be covered by pinned files, and ``python-package`` lists must match the runtime
dependencies of the ``pyproject.toml`` beside them.

Paths in the lists are relative to the project folder.
"""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from sbom import SbomError, warning
from sbom.product import BALTECH, PRODUCT_INFO_KEYS, ProductInfo, licenses_of, parse_product_info
from sbom.syft import SPEC_VERSION

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - CI runs Python 3.10
    import tomli as tomllib

SOURCE_FILE = "sbom.source.yaml"

SOURCE_KEYS = {"product", "part", "depends-on", "components", "vendored", "python-package"}
PRODUCT_KEYS = {"id", "name", "version", "depends-on"} | PRODUCT_INFO_KEYS
# no purl: a part is always pkg:generic/baltech/<name>@<version>, so it never goes
# stale and is named the same in every repository
PART_KEYS = {"name", "description", "version-file", "license"}
COMPONENT_KEYS = {
    "name", "version", "commit", "type", "supplier", "license", "license-name",
    "purl", "cpe", "description", "website", "patches", "pins",
}
REQUIRED_COMPONENT_KEYS = {"name", "version", "supplier"}
# CycloneDX component types; no "operating-system": Grype takes such a component
# for a Linux distribution and matches nothing against it.
COMPONENT_TYPES = {
    "application", "framework", "library", "container", "platform", "device",
    "device-driver", "firmware", "file", "machine-learning-model", "data",
    "cryptographic-asset",
}
PIN_KEYS = {"file", "pattern", "value"}
PRODUCT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


@dataclass(frozen=True)
class Pin:
    file: str
    pattern: str
    value: str | None


@dataclass(frozen=True)
class Component:
    source: str  # folder of the list it is in, for messages
    name: str
    version: str
    commit: str | None
    type: str
    supplier: str
    license: str | None
    license_name: str | None
    purl: str | None
    cpe: str | None
    description: str | None
    website: str | None
    patches: str | None
    pins: tuple[Pin, ...]

    @property
    def ref(self) -> str:
        return self.purl or f"{self.name}@{self.version}"

    @property
    def pinned_value(self) -> str:
        """What a pin without an explicit ``value`` must find in its file."""
        return self.commit or self.version

    def same_entry(self, other: Component) -> bool:
        """The same component listed identically (apart from where)."""
        return {**self.__dict__, "source": None} == {**other.__dict__, "source": None}


@dataclass(frozen=True)
class Product:
    id: str
    name: str
    info: ProductInfo  # type, supplier, license, purl, description
    version_pin: Pin | None
    # folders shipped by the product only, not by the part of the same folder
    depends_on: tuple[str, ...] = ()


@dataclass(frozen=True)
class Part:
    name: str
    description: str
    version_file: str | None
    license: str | None


@dataclass(frozen=True)
class SourceFile:
    directory: str  # relative to the project folder, "." for the folder itself
    product: Product | None
    part: Part | None
    depends_on: tuple[str, ...]
    components: tuple[Component, ...]
    vendored: tuple[str, ...]
    python_package: bool

    @property
    def where(self) -> str:
        return SOURCE_FILE if self.directory == "." else f"{self.directory}/{SOURCE_FILE}"


def _norm_dir(directory: str) -> str:
    parts = [p for p in directory.replace("\\", "/").split("/") if p not in ("", ".")]
    return "/".join(parts) or "."


def _mapping(where: str, entry: object, allowed: set[str], required: set[str]) -> dict:
    if not isinstance(entry, dict):
        raise SbomError(f"{where}: expected a mapping, got {entry!r}")
    unknown = sorted(str(k) for k in entry if k not in allowed)
    if unknown:
        raise SbomError(f"{where}: unknown key(s) {', '.join(unknown)} (allowed: {', '.join(sorted(allowed))})")
    missing = sorted(required - set(entry))
    if missing:
        raise SbomError(f"{where}: missing key(s) {', '.join(missing)}")
    return entry


def _string(where: str, key: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SbomError(f"{where}: '{key}' must be a non-empty string (quote numbers), got {value!r}")
    return value


def _strings(where: str, key: str, value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise SbomError(f"{where}: '{key}' must be a folder or a list of folders")
    return tuple(_norm_dir(v) for v in value)


def _pin(where: str, raw: object) -> Pin:
    raw = _mapping(where, raw, PIN_KEYS, {"file", "pattern"})
    pattern = _string(where, "pattern", raw["pattern"])
    try:
        re.compile(pattern)
    except re.error as exc:
        raise SbomError(f"{where}: invalid pattern {pattern!r}: {exc}") from exc
    value = raw.get("value")
    return Pin(_string(where, "file", raw["file"]), pattern,
               None if value is None else _string(where, "value", value))


def _component(project_dir: Path, source: str, where: str, raw: object) -> Component:
    raw = _mapping(where, raw, COMPONENT_KEYS, REQUIRED_COMPONENT_KEYS)
    where = f"{where} ({raw['name']})"
    values = {k: _string(where, k, v) for k, v in raw.items() if k != "pins"}
    ctype = values.get("type", "library")
    if ctype not in COMPONENT_TYPES:
        raise SbomError(f"{where}: type must be one of {', '.join(sorted(COMPONENT_TYPES))}")
    if ("license" in values) == ("license-name" in values):
        raise SbomError(f"{where}: needs exactly one of 'license' (SPDX) or 'license-name'")
    # a purl without the entry's version/commit was left behind by a bump; a CPE
    # may legitimately use the NVD's own version (e.g. visual_c++:2008)
    identity = (values["version"], values.get("commit") or values["version"])
    if "purl" in values and not any(v in values["purl"] for v in identity):
        raise SbomError(f"{where}: purl does not carry the version or commit")
    if "cpe" in values and not any(v in values["cpe"] for v in identity):
        warning(f"{where}: cpe does not carry the version or commit, check it is up to date")
    if "purl" not in values and "cpe" not in values:
        warning(f"{where}: neither purl nor cpe, vulnerability scanners cannot match it")
    raw_pins = raw.get("pins", [])
    if not isinstance(raw_pins, list):
        raise SbomError(f"{where}: 'pins' must be a list")
    patches = values.get("patches")
    if patches is not None and not (project_dir / patches).is_dir():
        raise SbomError(f"{where}: patches folder {patches} does not exist")
    return Component(
        source=source,
        name=values["name"],
        version=values["version"],
        commit=values.get("commit"),
        type=ctype,
        supplier=values["supplier"],
        license=values.get("license"),
        license_name=values.get("license-name"),
        purl=values.get("purl"),
        cpe=values.get("cpe"),
        description=" ".join(values["description"].split()) if "description" in values else None,
        website=values.get("website"),
        patches=patches,
        pins=tuple(_pin(f"{where}, pin #{i + 1}", p) for i, p in enumerate(raw_pins)),
    )


def load_source(project_dir: Path, directory: str) -> SourceFile:
    directory = _norm_dir(directory)
    path = project_dir / directory / SOURCE_FILE
    where = SOURCE_FILE if directory == "." else f"{directory}/{SOURCE_FILE}"
    if not path.is_file():
        raise SbomError(f"{where} does not exist")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise SbomError(f"{where}: invalid YAML: {exc}") from exc
    data = _mapping(where, data or {}, SOURCE_KEYS, set())

    product = None
    if "product" in data:
        raw = _mapping(f"{where}, product", data["product"], PRODUCT_KEYS, {"id", "name"})
        pid = _string(f"{where}, product", "id", raw["id"])
        if not PRODUCT_ID.match(pid):
            raise SbomError(f"{where}, product: id {pid!r} is no valid file name (letters, digits, . _ -)")
        version_pin = _pin(f"{where}, product version", raw["version"]) if "version" in raw else None
        if version_pin is not None and version_pin.value is not None:
            raise SbomError(f"{where}, product version: 'value' is not allowed here")
        product = Product(pid, _string(f"{where}, product", "name", raw["name"]),
                          parse_product_info(f"{where}, product", raw), version_pin,
                          _strings(f"{where}, product", "depends-on", raw["depends-on"]) if "depends-on" in raw else ())

    part = None
    if "part" in data:
        raw = _mapping(f"{where}, part", data["part"], PART_KEYS, {"name", "description"})
        values = {k: _string(f"{where}, part", k, v) for k, v in raw.items()}
        if "version-file" in values and not (project_dir / values["version-file"]).is_file():
            raise SbomError(f"{where}, part: version file {values['version-file']} does not exist")
        part = Part(values["name"], " ".join(values["description"].split()), values.get("version-file"),
                    values.get("license"))

    raw_components = data.get("components") or []
    if not isinstance(raw_components, list):
        raise SbomError(f"{where}: 'components' must be a list")
    python_package = data.get("python-package", False)
    if not isinstance(python_package, bool):
        raise SbomError(f"{where}: 'python-package' must be true or false")
    if python_package and not (path.parent / "pyproject.toml").is_file():
        raise SbomError(f"{where}: python-package is set but there is no pyproject.toml beside it")
    return SourceFile(
        directory=directory,
        product=product,
        part=part,
        depends_on=_strings(where, "depends-on", data["depends-on"]) if "depends-on" in data else (),
        components=tuple(
            _component(project_dir, directory, f"{where}, component #{i + 1}", c)
            for i, c in enumerate(raw_components)
        ),
        vendored=_strings(where, "vendored", data["vendored"]) if "vendored" in data else (),
        python_package=python_package,
    )


def read_pin(project_dir: Path, pin: Pin) -> str:
    """The value the pin's pattern finds in its file (groups joined with '.')."""
    path = project_dir / pin.file
    if not path.is_file():
        raise SbomError(f"{pin.file} does not exist")
    match = re.search(pin.pattern, path.read_text(encoding="utf-8", errors="replace"), re.MULTILINE)
    if match is None:
        raise SbomError(f"pattern {pin.pattern!r} no longer matches {pin.file}")
    # numeric groups lose their padding, so `3_19_04` in a file name reads 3.19.4;
    # optional groups that did not take part in the match are left out
    if match.groups():
        groups = [g for g in match.groups() if g is not None]
        if not groups:
            raise SbomError(f"pattern {pin.pattern!r} matches {pin.file}, but none of its groups does")
    else:
        groups = [match.group(0)]
    return ".".join(str(int(g)) if g.isdigit() else g for g in groups)


@dataclass
class _Node:
    """A product or part in the dependency tree with what it ships directly."""
    components: dict[str, Component] = field(default_factory=dict)
    parts: set[str] = field(default_factory=set)  # directories of part sources


@dataclass
class Project:
    project_dir: Path
    sources: dict[str, SourceFile]

    @property
    def products(self) -> list[SourceFile]:
        return sorted((s for s in self.sources.values() if s.product), key=lambda s: s.product.id)

    def _load(self, directory: str, needed_by: str) -> SourceFile:
        if directory not in self.sources:
            if not (self.project_dir / directory / SOURCE_FILE).is_file():
                raise SbomError(f"{needed_by}: depends-on {directory}, which has no {SOURCE_FILE}")
            self.sources[directory] = load_source(self.project_dir, directory)
        return self.sources[directory]

    def tree(self, product: SourceFile, visited: set[str] | None = None) -> dict[str, _Node]:
        """{directory of product/part: node}; folders without part are merged in.

        ``visited`` collects every folder the product reaches."""
        nodes: dict[str, _Node] = {}
        visited = set() if visited is None else visited

        def merge_into(node_dir: str, directory: str, chain: tuple[str, ...]) -> None:
            visited.add(directory)
            source = self.sources[directory]
            node = nodes[node_dir]
            for comp in source.components:
                known = node.components.get(comp.ref)
                if known is not None and not known.same_entry(comp):
                    raise SbomError(f"{comp.ref} is listed differently in {known.source} and {comp.source}")
                node.components.setdefault(comp.ref, comp)
            deps = source.depends_on
            if directory == product.directory:
                deps = deps + product.product.depends_on
            for dep in deps:
                if dep == product.directory:
                    continue  # back to the product: that is the product itself
                if dep in chain:
                    raise SbomError(f"depends-on cycle: {' -> '.join(chain + (dep,))}")
                dep_source = self._load(dep, source.where)
                if dep_source.part is None:
                    merge_into(node_dir, dep, chain + (dep,))
                else:
                    node.parts.add(dep)
                    if dep not in nodes:
                        nodes[dep] = _Node()
                        merge_into(dep, dep, chain + (dep,))

        nodes[product.directory] = _Node()
        merge_into(product.directory, product.directory, (product.directory,))
        return nodes

    def product_version(self, product: SourceFile, release_version: str) -> str:
        pin = product.product.version_pin
        if pin is None:
            return release_version
        try:
            return read_pin(self.project_dir, pin)
        except SbomError as exc:
            raise SbomError(f"{product.where}, product version: {exc}") from exc

    def part_version(self, part: Part, product_version: str) -> str:
        if part.version_file is None:
            return product_version
        return (self.project_dir / part.version_file).read_text(encoding="utf-8").strip()

    def render(self, product: SourceFile, release_version: str) -> tuple[dict, str, str]:
        """(CycloneDX document, product name, product version) of one product."""
        version = self.product_version(product, release_version)
        nodes = self.tree(product)
        root_ref = f"{product.product.id}@{version}"
        part_refs = {}
        for directory in nodes:
            if directory != product.directory:
                part = self.sources[directory].part
                part_refs[directory] = f"pkg:generic/baltech/{part.name}@{self.part_version(part, version)}"

        components: dict[str, dict] = {}
        dependencies = []
        for directory, node in sorted(nodes.items()):
            ref = root_ref if directory == product.directory else part_refs[directory]
            if directory != product.directory:
                part = self.sources[directory].part
                entry = {
                    "type": "library",
                    "bom-ref": ref,
                    "supplier": {"name": BALTECH},
                    "name": part.name,
                    "version": self.part_version(part, version),
                    "description": part.description,
                }
                if part.license:
                    entry["licenses"] = licenses_of(part.license, None)
                if ref.startswith("pkg:"):
                    entry["purl"] = ref
                components[ref] = entry
            for comp in node.components.values():
                existing = components.get(comp.ref)
                if existing is not None and existing.get("_comp") is not None and not existing["_comp"].same_entry(comp):
                    raise SbomError(f"{comp.ref} is listed differently in {existing['_comp'].source} and {comp.source}")
                components.setdefault(comp.ref, {**self._cdx_component(comp), "_comp": comp})
            dependencies.append({
                "ref": ref,
                "dependsOn": sorted([c.ref for c in node.components.values()] + [part_refs[p] for p in node.parts]),
            })
        for comp in components.values():
            comp.pop("_comp", None)
        doc = {
            "$schema": f"http://cyclonedx.org/schema/bom-{SPEC_VERSION}.schema.json",
            "bomFormat": "CycloneDX",
            "specVersion": SPEC_VERSION,
            "version": 1,
            "metadata": {
                "component": {"bom-ref": root_ref, **product.product.info.root_fields(version)},
            },
            "components": list(components.values()),
            "dependencies": dependencies,
        }
        return doc, product.product.name, version

    def _cdx_component(self, comp: Component) -> dict:
        out: dict = {
            "type": comp.type,
            "bom-ref": comp.ref,
            "supplier": {"name": comp.supplier},
            "name": comp.name,
            "version": comp.version,
        }
        if comp.description:
            out["description"] = comp.description
        out["licenses"] = licenses_of(comp.license, comp.license_name)
        if comp.cpe:
            out["cpe"] = comp.cpe
        if comp.purl:
            out["purl"] = comp.purl
        if comp.website:
            out["externalReferences"] = [{"type": "website", "url": comp.website}]
        if comp.patches:
            # relative to the project folder: the release commit carries the
            # patches beside the SBOM, so anyone triaging a CVE sees what we changed
            patch_files = sorted((self.project_dir / comp.patches).glob("*.patch"))
            out["pedigree"] = {"patches": [
                {"type": "unofficial", "diff": {"url": p.relative_to(self.project_dir).as_posix()}}
                for p in patch_files
            ]}
        return out

    # --- drift check -------------------------------------------------------------

    def check(self) -> list[str]:
        """Every way the lists disagree with the build; empty if they agree."""
        problems: list[str] = []
        used: set[str] = set()
        for product in self.products:
            try:
                self.tree(product, used)
                self.product_version(product, "0")
            except SbomError as exc:
                problems.append(str(exc))
        if not self.products:
            problems.append(f"no {SOURCE_FILE} has a 'product' section")
        by_id: dict[str, list[str]] = {}
        for product in self.products:
            by_id.setdefault(product.product.id, []).append(product.where)
        for pid, wheres in sorted(by_id.items()):
            if len(wheres) > 1:
                problems.append(f"product id {pid!r} is used by {' and '.join(wheres)} "
                                f"(each product needs its own sboms/<id>.cdx.json)")
        for directory, source in sorted(self.sources.items()):
            if self.products and directory not in used:
                problems.append(f"{source.where} is not used by any product (no 'product', no depends-on to it)")

        components = [c for s in self.sources.values() for c in s.components]
        for comp in components:
            for pin in comp.pins:
                try:
                    found = read_pin(self.project_dir, pin)
                except SbomError as exc:
                    problems.append(f"{comp.name} ({comp.source}): {exc}")
                    continue
                expected = pin.value if pin.value is not None else comp.pinned_value
                if found != expected:
                    problems.append(f"{comp.name} ({comp.source}): {pin.file} pins {found}, the list says {expected}")

        pinned_files = {_norm_dir(p.file) for c in components for p in c.pins}
        for source in self.sources.values():
            for vendored in source.vendored:
                folder = self.project_dir / vendored
                if not folder.is_dir():
                    problems.append(f"{source.where}: vendored folder {vendored} does not exist")
                    continue
                for sub in sorted(p for p in folder.iterdir() if p.is_dir()):
                    prefix = sub.relative_to(self.project_dir).as_posix() + "/"
                    if not any(f.startswith(prefix) for f in pinned_files):
                        problems.append(f"{prefix.rstrip('/')} is vendored, but no component pins a file in it")

        for source in self.sources.values():
            if source.python_package:
                problems += self._check_python_package(source)
        return problems

    def _check_python_package(self, source: SourceFile) -> list[str]:
        """Runtime dependencies of the pyproject.toml beside the list == its pypi components.

        Dependencies on packages of the project itself (the pyproject.toml of a
        folder the list depends on) are covered by depends-on.
        """
        required = set(_pyproject(self.project_dir / source.directory)[1])
        own = set()
        for dep in source.depends_on:
            if (self.project_dir / dep / "pyproject.toml").is_file():
                own.add(_pyproject(self.project_dir / dep)[0])
        required -= own
        listed = {_python_name(c.purl.split("/", 1)[1].split("@", 1)[0])
                  for c in source.components if c.purl and c.purl.startswith("pkg:pypi/")}
        problems = [
            f"{source.directory}/pyproject.toml depends on {name}, which is not in {source.where}"
            for name in sorted(required - listed)
        ]
        problems += [
            f"{source.where} lists {name}, which {source.directory}/pyproject.toml does not depend on"
            for name in sorted(listed - required)
        ]
        return problems


def _python_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _pyproject(folder: Path) -> tuple[str, list[str]]:
    """(normalized project name, normalized runtime dependency names)."""
    data = tomllib.loads((folder / "pyproject.toml").read_text(encoding="utf-8"))
    project = data.get("project", {})
    deps = [re.match(r"\s*([A-Za-z0-9_.\-]+)", d).group(1) for d in project.get("dependencies", [])]
    return _python_name(project.get("name", "")), [_python_name(d) for d in deps]


def load_project(project_dir: Path, source_files: list[Path]) -> Project:
    project = Project(project_dir, {})
    for path in source_files:
        directory = _norm_dir(path.parent.relative_to(project_dir).as_posix())
        project.sources[directory] = load_source(project_dir, directory)
    # folders reached only through depends-on (e.g. in skipped sub-folders) are loaded lazily
    return project
