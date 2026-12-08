"""Download helpers: fetch a URL to a file, recording its size and SHA-256."""

import hashlib
from pathlib import Path

import requests

USER_AGENT = "aftdb-workflow (https://github.com/nismod/africa-transport-database)"


def fetch(url, path, timeout=300, session=None):
    """Download ``url`` to ``path`` (via a ``.part`` file); return size and SHA-256."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".part")
    digest = hashlib.sha256()
    size = 0
    getter = session or requests
    with getter.get(url, stream=True, timeout=timeout, headers={"User-Agent": USER_AGENT}) as response:
        response.raise_for_status()
        with partial.open("wb") as fh:
            for chunk in response.iter_content(chunk_size=1 << 20):
                fh.write(chunk)
                digest.update(chunk)
                size += len(chunk)
    partial.replace(path)
    return {"bytes": size, "sha256": digest.hexdigest()}


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 22), b""):
            digest.update(chunk)
    return digest.hexdigest()
