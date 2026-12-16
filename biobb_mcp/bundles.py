"""Store generated projects so users can download them: one folder per bundle, plus a zip."""

from __future__ import annotations

import io
import re
import secrets
import shutil
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path

ID_RE = re.compile(r"^[A-Za-z0-9_\-]{22}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}$")
MIME = {".ipynb": "application/x-ipynb+json", ".yml": "application/yaml", ".yaml": "application/yaml",
        ".md": "text/markdown", ".py": "text/x-python", ".json": "application/json", ".zip": "application/zip"}


@dataclass
class BundleFile:
    name: str
    size: int
    url: str | None
    uri: str
    mime: str


class BundleStore:
    def __init__(self, root: Path, base_url: str | None = None, ttl_days: float = 30):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.base_url = base_url.rstrip("/") if base_url else None
        self.ttl = ttl_days * 86400

    def _url(self, bid: str, name: str) -> str | None:
        return f"{self.base_url}/{bid}/{name}" if self.base_url else None

    def create(self, files: dict[str, str | bytes], zip_name: str) -> tuple[str, list[BundleFile], float]:
        bid = secrets.token_urlsafe(16)  # 128 bits -> 22 characters
        d = self.root / bid
        d.mkdir(parents=True)
        out: list[BundleFile] = []
        buf = io.BytesIO()
        folder = re.sub(r"[^A-Za-z0-9_\-]", "_", zip_name)
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, content in files.items():
                if not NAME_RE.match(name):
                    raise ValueError(f"unsafe file name {name!r}")
                data = content.encode() if isinstance(content, str) else content
                (d / name).write_bytes(data)
                zf.writestr(f"{folder}/{name}", data)
                out.append(BundleFile(name, len(data), self._url(bid, name), f"biobb://bundles/{bid}/{name}", MIME.get(Path(name).suffix, "text/plain")))
        zname = f"{folder}.zip"
        (d / zname).write_bytes(buf.getvalue())
        out.append(BundleFile(zname, len(buf.getvalue()), self._url(bid, zname), f"biobb://bundles/{bid}/{zname}", MIME[".zip"]))
        return bid, out, time.time() + self.ttl

    def path(self, bid: str, name: str) -> Path | None:
        """The file, if the id and name are well-formed, the bundle exists and has not expired."""
        if not ID_RE.match(bid) or not NAME_RE.match(name):
            return None
        d = self.root / bid
        p = d / name
        if not p.is_file() or p.resolve().parent != d.resolve():
            return None
        if time.time() - d.stat().st_mtime > self.ttl:
            return None
        return p

    def cleanup(self) -> int:
        n = 0
        now = time.time()
        for d in self.root.iterdir():
            if d.is_dir() and ID_RE.match(d.name) and now - d.stat().st_mtime > self.ttl:
                shutil.rmtree(d, ignore_errors=True)
                n += 1
        return n
