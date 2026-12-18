"""Tychoscope: nightly architecture and security observation for Python repositories."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("tychoscope")
except PackageNotFoundError:  # run from a source tree that was never installed
    __version__ = "0+unknown"
