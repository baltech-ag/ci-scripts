"""Central SBOM generation for the Release Actions (see sbom/README.md)."""


class SbomError(Exception):
    """A problem the project has to fix; reported as ::error:: in CI."""


def log(msg: str) -> None:
    print(msg, flush=True)


def notice(msg: str) -> None:
    print(f"::notice::{msg}", flush=True)


def warning(msg: str) -> None:
    print(f"::warning::{msg}", flush=True)
