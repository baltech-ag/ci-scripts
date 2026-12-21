"""Tests of the sbom.source.yaml variant (component lists -> sboms/<product>.cdx.json).

Run: PYTHONPATH=. uv run --no-project --python 3.10 --with-requirements sbom/requirements.txt
     --with pytest pytest sbom/tests
"""
import json
import textwrap
from pathlib import Path

import pytest

from sbom import SbomError
from sbom.generate_sbom import generate


def write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")


CORE = """\
    part:
      name: core
      description: Shared core.
    vendored: core/thirdparty
    components:
      - name: miniz
        version: 3.0.2
        supplier: Rich Geldreich
        license: MIT
        purl: pkg:github/richgel999/miniz@3.0.2
        description: ZIP library.
        pins:
          - file: core/thirdparty/miniz/VERSION
            pattern: '^(\\S+)'
"""

APP = """\
    product:
      id: app
      name: The App
      type: application
    depends-on:
      - core
    components:
      - name: zlib
        version: 1.3.1
        supplier: Jean-loup Gailly and Mark Adler
        license: Zlib
        purl: pkg:generic/zlib@1.3.1
        website: https://zlib.net/
"""

FW = """\
    product:
      id: firmware
      name: The Firmware
      type: firmware
      version:
        file: fw/version.h
        pattern: '^(\\d+)_(\\d+)_(\\d+)'
    depends-on: core
"""


@pytest.fixture
def project(tmp_path: Path) -> Path:
    write(tmp_path, {
        "VERSION": "1.2.3\n",
        "core/sbom.source.yaml": CORE,
        "core/thirdparty/miniz/VERSION": "3.0.2\n",
        "app/sbom.source.yaml": APP,
        "fw/sbom.source.yaml": FW,
        "fw/version.h": "2_05_07\n",
    })
    return tmp_path


def run(project: Path, check_only: bool = False) -> list[Path]:
    return generate(project, "ignored", "1.2.3", None, check_only)


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_writes_one_deterministic_sbom_per_product(project):
    outputs = run(project)
    assert [p.name for p in outputs] == ["app.cdx.json", "firmware.cdx.json"]
    first = [p.read_bytes() for p in outputs]
    run(project)
    assert [p.read_bytes() for p in outputs] == first


def test_product_depends_on_part_which_depends_on_its_components(project):
    run(project)
    app = load(project / "sboms/app.cdx.json")
    assert app["metadata"]["component"]["name"] == "The App"
    assert app["metadata"]["component"]["version"] == "1.2.3"
    deps = {d["ref"]: d.get("dependsOn", []) for d in app["dependencies"]}
    root = app["metadata"]["component"]["bom-ref"]
    assert sorted(deps[root]) == ["pkg:generic/baltech/core@1.2.3", "pkg:generic/zlib@1.3.1"]
    assert deps["pkg:generic/baltech/core@1.2.3"] == ["pkg:github/richgel999/miniz@3.0.2"]
    zlib = next(c for c in app["components"] if c["name"] == "zlib")
    assert zlib["externalReferences"] == [{"type": "website", "url": "https://zlib.net/"}]


def test_product_version_is_read_from_its_pin(project):
    run(project)
    fw = load(project / "sboms/firmware.cdx.json")
    assert fw["metadata"]["component"]["version"] == "2.5.7"
    assert any(c["name"] == "core" and c["version"] == "2.5.7" for c in fw["components"])


def test_check_only_writes_nothing(project):
    assert run(project, check_only=True) == []
    assert not (project / "sboms").exists()


def test_a_bumped_pin_fails(project):
    (project / "core/thirdparty/miniz/VERSION").write_text("3.0.3\n")
    with pytest.raises(SbomError, match="pins 3.0.3, the list says 3.0.2"):
        run(project, check_only=True)


def test_an_unlisted_vendored_folder_fails(project):
    (project / "core/thirdparty/newlib").mkdir()
    with pytest.raises(SbomError, match="core/thirdparty/newlib is vendored"):
        run(project, check_only=True)


def test_a_stale_sbom_in_sboms_fails(project):
    write(project, {"sboms/old.cdx.json": "{}"})
    with pytest.raises(SbomError, match="also contains old.cdx.json"):
        run(project)


def test_unknown_keys_fail(project):
    write(project, {"app/sbom.source.yaml": APP + "    files: [x]\n"})
    with pytest.raises(SbomError, match="unknown key"):
        run(project)


@pytest.mark.parametrize("old, new, message", [
    ("license: Zlib", "license: Zlib\n        license-name: Other", "exactly one of"),
    ("purl: pkg:generic/zlib@1.3.1", "purl: pkg:generic/zlib@1.3.0", "purl does not carry"),
    ("version: 1.3.1", "version: 1.3", "must be a non-empty string"),
])
def test_a_malformed_component_fails(project, old, new, message):
    write(project, {"app/sbom.source.yaml": APP.replace(old, new)})
    with pytest.raises(SbomError, match=message):
        run(project)


def test_a_depends_on_cycle_fails(project):
    write(project, {"core/sbom.source.yaml": CORE + "    depends-on: [lib]\n",
                    "lib/sbom.source.yaml": "depends-on: [core]\n"})
    with pytest.raises(SbomError, match="cycle"):
        run(project)


def test_a_list_no_product_uses_fails(project):
    write(project, {"orphan/sbom.source.yaml": "components: []\n"})
    with pytest.raises(SbomError, match="orphan/sbom.source.yaml is not used by any product"):
        run(project)


def test_same_component_listed_differently_fails(project):
    write(project, {"app/sbom.source.yaml": APP + textwrap.indent(textwrap.dedent("""\
        - name: miniz
          version: 3.0.2
          supplier: Somebody else
          license: MIT
          purl: pkg:github/richgel999/miniz@3.0.2
    """), "      ")})
    with pytest.raises(SbomError, match="listed differently"):
        run(project)


def test_a_part_that_is_the_product_is_not_listed_in_its_own_sbom(tmp_path):
    write(tmp_path, {
        "VERSION": "4.0.0\n",
        "lib/sbom.source.yaml": """\
            product:
              id: lib
              name: lib
              type: library
              depends-on: [py]
            part:
              name: lib
              description: The library.
              version-file: VERSION
        """,
        "py/sbom.source.yaml": "depends-on: [lib]\n",
        "sdk/sbom.source.yaml": """\
            product:
              id: sdk
              name: SDK
              type: library
            depends-on: [lib]
        """,
    })
    generate(tmp_path, "x", "9.9.9", None)
    lib = load(tmp_path / "sboms/lib.cdx.json")
    assert [c["name"] for c in lib.get("components", [])] == []
    sdk = load(tmp_path / "sboms/sdk.cdx.json")
    assert [(c["name"], c["version"]) for c in sdk["components"]] == [("lib", "4.0.0")]


def test_python_package_dependencies_must_match_the_list(tmp_path):
    write(tmp_path, {
        "VERSION": "1.0.0\n",
        "pkg/pyproject.toml": '[project]\nname = "pkg"\ndependencies = ["requests>=2", "other_pkg"]\n',
        "other/pyproject.toml": '[project]\nname = "other-pkg"\n',
        "other/sbom.source.yaml": "part: {name: other, description: Ours.}\n",
        "pkg/sbom.source.yaml": """\
            product: {id: pkg, name: pkg, type: library}
            python-package: true
            depends-on: [other]
            components:
              - name: urllib3
                version: 2.0.0
                supplier: x
                license: MIT
                purl: pkg:pypi/urllib3@2.0.0
        """,
    })
    with pytest.raises(SbomError) as exc:
        generate(tmp_path, "x", "1.0.0", None, True)
    assert "depends on requests, which is not in pkg/sbom.source.yaml" in str(exc.value)
    assert "lists urllib3, which pkg/pyproject.toml does not depend on" in str(exc.value)
    assert "other-pkg" not in str(exc.value)


def test_syft_config_and_source_yaml_exclude_each_other(project):
    (project / ".syft.yaml").write_text("")
    with pytest.raises(SbomError, match="exclude each other"):
        run(project)
