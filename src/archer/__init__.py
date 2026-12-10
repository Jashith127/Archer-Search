"""Archer: personal AI search engine served on localhost."""

import os

# numpy's OpenBLAS reserves a buffer per CPU thread at import (~350 MB committed on 12 threads).
# Archer's matrices are a few thousand rows of history vectors, which one thread handles as fast.
for _var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS"):
    os.environ.setdefault(_var, "1")

# Read from the installed package metadata, so it always matches pyproject.toml.
try:
    from importlib.metadata import PackageNotFoundError, version as _version
    __version__ = _version("archer")
except PackageNotFoundError:  # running from a source tree that was never installed
    __version__ = "0.4.0"
