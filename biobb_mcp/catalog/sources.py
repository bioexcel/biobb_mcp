"""Read-only access to GitHub and anaconda.org for the catalog builder, with an on-disk cache.

Files are fetched from raw.githubusercontent.com at immutable refs (tags or commit SHAs), so they are
cached forever; API listings (tags, trees, Bioconda versions) are cached for a short time only.
Set GITHUB_TOKEN (or GH_TOKEN) to raise the GitHub API rate limit.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Iterable

USER_AGENT = "biobb-mcp-catalog-builder"
API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
ANACONDA = "https://api.anaconda.org"


class SourceError(RuntimeError):
    pass


class Sources:
    def __init__(self, cache_dir: Path | None = None, owner: str = "bioexcel", api_ttl: int = 3600, offline: bool = False):
        self.owner = owner
        self.cache_dir = Path(cache_dir or os.environ.get("BIOBB_MCP_CACHE", Path.home() / ".cache" / "biobb_mcp"))
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.api_ttl = api_ttl
        self.offline = offline
        self.token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")

    # -- HTTP --------------------------------------------------------------------------------
    def _get(self, url: str, api: bool = False, retries: int = 3) -> bytes:
        headers = {"User-Agent": USER_AGENT}
        if api and url.startswith(API):
            headers["Accept"] = "application/vnd.github+json"
            if self.token:
                headers["Authorization"] = f"Bearer {self.token}"
        last: Exception | None = None
        for attempt in range(retries):
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=60) as r:
                    return r.read()
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    raise SourceError(f"404 Not Found: {url}") from e
                last = e
                if e.code in (403, 429):
                    time.sleep(5 * (attempt + 1))
            except (urllib.error.URLError, TimeoutError) as e:
                last = e
                time.sleep(2 * (attempt + 1))
        raise SourceError(f"GET {url} failed: {last}")

    def _cache_path(self, kind: str, key: str) -> Path:
        h = hashlib.sha256(key.encode()).hexdigest()[:32]
        p = self.cache_dir / kind / h[:2] / h
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def _cached(self, kind: str, key: str, url: str, ttl: int | None, api: bool) -> bytes:
        p = self._cache_path(kind, key)
        if p.exists() and (ttl is None or time.time() - p.stat().st_mtime < ttl or self.offline):
            return p.read_bytes()
        if self.offline:
            raise SourceError(f"offline and not cached: {url}")
        data = self._get(url, api=api)
        tmp = p.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(p)
        return data

    # -- GitHub ------------------------------------------------------------------------------
    def api_json(self, path: str, ttl: int | None = None) -> Any:
        url = f"{API}/{path.lstrip('/')}"
        return json.loads(self._cached("api", url, url, self.api_ttl if ttl is None else ttl, api=True))

    def raw(self, repo: str, ref: str, path: str) -> bytes:
        """A file at an immutable ref (tag or SHA): cached forever."""
        url = f"{RAW}/{self.owner}/{repo}/{ref}/{urllib.parse.quote(path)}"
        return self._cached("raw", url, url, None, api=False)

    def raw_text(self, repo: str, ref: str, path: str) -> str:
        return self.raw(repo, ref, path).decode("utf-8", errors="replace")

    def raw_url(self, repo: str, ref: str, path: str) -> str:
        return f"https://github.com/{self.owner}/{repo}/raw/{ref}/{path}"

    def raw_many(self, repo: str, ref: str, paths: Iterable[str], workers: int = 16) -> dict[str, bytes | None]:
        paths = list(paths)

        def one(p: str) -> tuple[str, bytes | None]:
            try:
                return p, self.raw(repo, ref, p)
            except SourceError:
                return p, None

        with ThreadPoolExecutor(max_workers=workers) as ex:
            return dict(ex.map(one, paths))

    def tags(self, repo: str) -> list[str]:
        data = self.api_json(f"repos/{self.owner}/{repo}/tags?per_page=100")
        return [t["name"] for t in data]

    def commit_sha(self, repo: str, ref: str) -> str:
        return self.api_json(f"repos/{self.owner}/{repo}/commits/{ref}")["sha"]

    def tree(self, repo: str, ref: str) -> list[dict[str, Any]]:
        """Recursive tree: entries with 'path', 'type' (blob/tree/commit) and 'sha' (submodule commit for 'commit')."""
        ttl = None if re.fullmatch(r"[0-9a-f]{40}", ref) else self.api_ttl
        data = self.api_json(f"repos/{self.owner}/{repo}/git/trees/{ref}?recursive=1", ttl=ttl)
        return data.get("tree", [])

    # -- Bioconda ----------------------------------------------------------------------------
    def bioconda_main_versions(self, package: str) -> list[str]:
        """Versions of a Bioconda package that have at least one file with the 'main' label."""
        url = f"{ANACONDA}/package/bioconda/{package}"
        try:
            data = json.loads(self._cached("anaconda", url, url, self.api_ttl, api=False))
        except SourceError:
            return []
        versions = {f.get("version") for f in data.get("files", []) if "main" in (f.get("labels") or [])}
        return sorted((v for v in versions if v), key=version_key)


def version_key(v: str) -> tuple:
    parts = re.findall(r"\d+|[A-Za-z]+", v)
    return tuple((0, int(p)) if p.isdigit() else (-1, p) for p in parts)
