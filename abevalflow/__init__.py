"""Skill validation, AEH execution and evaluation evidence."""

from importlib.metadata import PackageNotFoundError, version


def package_version() -> str:
    """Use the installed distribution version for CLI output and persisted evidence."""
    try:
        return version("abevalflow")
    except PackageNotFoundError:
        return "unknown"
