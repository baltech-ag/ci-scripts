"""Description of the SBOM's main component (``metadata.component``).

Shared by the ``product:`` block of ``sbom-config.yaml`` (Variant 1) and of
``sbom.source.yaml`` (Variant 2), so both describe a product the same way.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from sbom import SbomError

BALTECH = "Baltech AG"
PRODUCT_TYPES = ("application", "library", "firmware")
# keys every product block understands (callers may allow more)
PRODUCT_INFO_KEYS = {"type", "supplier", "license", "license-name", "purl", "description"}
VERSION_PLACEHOLDER = "{version}"
SPDX_OPERATORS = re.compile(r"\s(?:AND|OR|WITH)\s")


@dataclass(frozen=True)
class ProductInfo:
    type: str = "application"
    supplier: str = BALTECH
    license: str | None = None
    license_name: str | None = None
    purl: str | None = None  # with VERSION_PLACEHOLDER
    description: str | None = None

    def root_fields(self, version: str) -> dict:
        """Fields of ``metadata.component`` (besides bom-ref, name and version)."""
        fields: dict = {"type": self.type, "supplier": {"name": self.supplier}}
        if self.description:
            fields["description"] = self.description
        licenses = licenses_of(self.license, self.license_name)
        if licenses:
            fields["licenses"] = licenses
        if self.purl:
            fields["purl"] = self.purl.replace(VERSION_PLACEHOLDER, version)
        return fields


def licenses_of(license: str | None, license_name: str | None) -> list[dict] | None:
    if license_name is not None:
        return [{"license": {"name": license_name}}]
    if license is None:
        return None
    if SPDX_OPERATORS.search(license):
        return [{"expression": license}]
    return [{"license": {"id": license}}]


def parse_product_info(where: str, raw: dict, default_type: str = "application") -> ProductInfo:
    """Validates the PRODUCT_INFO_KEYS present in ``raw`` (other keys are the caller's)."""
    values = {}
    for key in PRODUCT_INFO_KEYS & set(raw):
        value = raw[key]
        if not isinstance(value, str) or not value.strip():
            raise SbomError(f"{where}: '{key}' must be a non-empty string, got {value!r}")
        values[key] = value
    ptype = values.get("type", default_type)
    if ptype not in PRODUCT_TYPES:
        raise SbomError(f"{where}: type must be one of {', '.join(PRODUCT_TYPES)}, got {ptype!r}")
    if "license" in values and "license-name" in values:
        raise SbomError(f"{where}: use either 'license' (SPDX) or 'license-name', not both")
    purl = values.get("purl")
    if purl is not None:
        if not purl.startswith("pkg:"):
            raise SbomError(f"{where}: purl must start with 'pkg:', got {purl!r}")
        if VERSION_PLACEHOLDER not in purl:
            raise SbomError(f"{where}: purl must contain {VERSION_PLACEHOLDER} (replaced by the release "
                            f"version), e.g. pkg:github/baltech-ag/bec2format@v{VERSION_PLACEHOLDER}")
    return ProductInfo(
        type=ptype,
        supplier=values.get("supplier", BALTECH),
        license=values.get("license"),
        license_name=values.get("license-name"),
        purl=purl,
        description=" ".join(values["description"].split()) if "description" in values else None,
    )
