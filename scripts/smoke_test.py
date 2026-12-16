#!/usr/bin/env python3
"""Smoke test of a running server (staging after each deploy, or a local one).

    python scripts/smoke_test.py https://mmb.irbbarcelona.org/biobb-mcp-staging

Checks /health, lists the packages, generates the lysozyme project, downloads the zip, validates the notebook,
and checks that an unknown bundle returns 404.
"""

from __future__ import annotations

import io
import json
import sys
import urllib.error
import urllib.request
import zipfile

import anyio
import nbformat


def _sc(r):
    return r.structured_content if r.structured_content is not None else json.loads(r.content[0].text)


async def run(base: str) -> None:
    from mcp import Client
    with urllib.request.urlopen(base + "/health", timeout=20) as r:
        health = json.loads(r.read())
    print("health:", health)
    async with Client(base + "/mcp") as c:
        pk = _sc(await c.call_tool("list_packages", {}))
        assert len(pk["packages"]) >= 19, pk
        g = _sc(await c.call_tool("generate_project", {"template": "biobb_wf_md_setup", "flavour": "jupyter"}))
        assert g["ok"], g
    url = g["zip"]["url"]
    with urllib.request.urlopen(url, timeout=60) as r:
        z = zipfile.ZipFile(io.BytesIO(r.read()))
    names = {n.split("/", 1)[1] for n in z.namelist()}
    assert {"environment.yml", "README.md", "biobb_spec.json"} <= names, names
    nb_name = next(n for n in z.namelist() if n.endswith(".ipynb"))
    nbformat.validate(nbformat.reads(z.read(nb_name).decode(), as_version=4))
    missing = url.rsplit("/", 2)[0] + "/AAAAAAAAAAAAAAAAAAAAAA/README.md"
    try:
        urllib.request.urlopen(missing, timeout=20)
        raise AssertionError("an unknown bundle did not return 404")
    except urllib.error.HTTPError as e:
        assert e.code == 404, e.code
    print("smoke test passed:", g["project"], sorted(names))


if __name__ == "__main__":
    anyio.run(run, sys.argv[1].rstrip("/"))
