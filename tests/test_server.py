import json
import time
import zipfile

import anyio
import pytest
from mcp import Client

from biobb_mcp.bundles import BundleStore
from biobb_mcp.server import mcp, state
from tests.scenarios import scenario_a, scenario_c


def _sc(r):
    return r.structured_content if r.structured_content is not None else json.loads(r.content[0].text)


def _run(coro_fn):
    return anyio.run(coro_fn)


def test_tools_listed():
    async def go():
        async with Client(mcp) as c:
            return {t.name for t in (await c.list_tools()).tools}
    assert _run(go) == {"list_packages", "search_blocks", "get_block", "search_workflows", "get_workflow",
                        "validate_workflow", "generate_project"}


def test_discovery_tools():
    async def go():
        async with Client(mcp) as c:
            pk = _sc(await c.call_tool("list_packages", {}))
            sb = _sc(await c.call_tool("search_blocks", {"query": "add ions", "package": "biobb_gromacs"}))
            gb = _sc(await c.call_tool("get_block", {"name": "genion"}))
            bad = _sc(await c.call_tool("get_block", {"name": "genio"}))
            sw = _sc(await c.call_tool("search_workflows", {"query": "protein ligand complex md setup"}))
            gw = _sc(await c.call_tool("get_workflow", {"name": "biobb_wf_md_setup", "flavour": "jupyter"}))
            return pk, sb, gb, bad, sw, gw
    pk, sb, gb, bad, sw, gw = _run(go)
    assert any(p["name"] == "biobb_gromacs" for p in pk["packages"])
    assert sb["results"][0]["name"] == "genion"
    assert gb["import"] == "from biobb_gromacs.gromacs.genion import genion"
    assert {"neutral", "concentration"} <= {p["name"] for p in gb["properties"]}
    assert "genion" in bad["did_you_mean"]
    assert sw["results"][0]["name"] == "biobb_wf_protein-complex_md_setup"
    assert gw["spec"]["based_on"] == "biobb_wf_md_setup/jupyter"
    assert any(s.get("code") == "@template" for s in gw["spec"]["steps"] if s["kind"] == "code")


def test_generate_and_download(catalog, tmp_path):
    spec = scenario_a(catalog)

    async def go():
        async with Client(mcp) as c:
            v = _sc(await c.call_tool("validate_workflow", {"spec": spec}))
            g = _sc(await c.call_tool("generate_project", {"spec": spec, "flavour": "jupyter"}))
            res = await c.read_resource(f"biobb://bundles/{g['bundle_id']}/README.md")
            return v, g, res
    v, g, res = _run(go)
    assert v["ok"], v
    assert g["ok"], g
    names = {f["name"] for f in g["files"]}
    assert names == {"lysozyme_md_setup.ipynb", "environment.yml", "README.md", "biobb_spec.json"}
    assert g["zip"]["url"].startswith("http://testserver/downloads/")
    assert "lysozyme" in res.contents[0].text.lower()
    p = state().bundles.path(g["bundle_id"], g["zip"]["name"])
    with zipfile.ZipFile(p) as z:
        assert sorted(n.split("/", 1)[1] for n in z.namelist()) == sorted(names)


def test_generate_errors_are_returned(catalog):
    spec = scenario_c()
    spec["steps"][1]["tool"] = "gmx_rmsd"

    async def go():
        async with Client(mcp) as c:
            return _sc(await c.call_tool("generate_project", {"spec": spec}))
    g = _run(go)
    assert not g["ok"]
    assert any("unknown block" in e["message"] for e in g["errors"])


def test_template_mode_and_parameters():
    async def go():
        async with Client(mcp) as c:
            ok = _sc(await c.call_tool("generate_project", {"template": "biobb_wf_md_setup", "parameters": {"pdbCode": "1UBQ"}}))
            bad = _sc(await c.call_tool("generate_project", {"template": "biobb_wf_md_setup", "parameters": {"nope": 1}}))
            return ok, bad
    ok, bad = _run(go)
    assert ok["ok"] and ok["project"] == "biobb_wf_md_setup"
    assert not bad["ok"]


def test_local_write_is_off_by_default(tmp_path):
    async def go():
        async with Client(mcp) as c:
            return _sc(await c.call_tool("generate_project", {"spec": scenario_c(), "output_dir": str(tmp_path / "out")}))
    g = _run(go)
    assert not g["ok"]
    assert not (tmp_path / "out").exists()


def test_bundle_store_safety(tmp_path):
    store = BundleStore(tmp_path, "https://x/downloads", ttl_days=1)
    bid, files, _ = store.create({"a.md": "hi"}, "proj")
    assert len(bid) == 22
    assert store.path(bid, "a.md") is not None
    for bad_id, bad_name in [(bid, "../a.md"), ("../../etc", "passwd"), (bid, "a.md/.."), (bid, "nope.md")]:
        assert store.path(bad_id, bad_name) is None
    with pytest.raises(ValueError):
        store.create({"../evil": "x"}, "p")
    # expiry
    import os
    old = time.time() - 3 * 86400
    os.utime(tmp_path / bid, (old, old))
    assert store.path(bid, "a.md") is None
    assert store.cleanup() == 1
