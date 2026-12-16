from biobb_mcp.catalog.build import DENYLIST, entry_points, pick_release
from biobb_mcp.catalog.search import search_blocks, search_workflows


def test_catalog_contents(catalog):
    assert len(catalog.packages) >= 19
    assert len(catalog.blocks) >= 240
    assert len(catalog.workflows) == 19
    for discontinued in ("biobb_md", "biobb_ml"):
        assert discontinued not in catalog.packages
        assert discontinued in catalog.skipped
    for name in DENYLIST:
        assert name not in catalog.packages


def test_every_block_is_usable(catalog):
    for b in catalog.blocks.values():
        assert b.module.startswith(b.package + "."), b.name
        assert b.package in catalog.packages, b.name
        assert catalog.packages[b.package].version, b.name
        assert b.examples, f"{b.name} has no example"
        assert b.ports, f"{b.name} has no file arguments"


def test_every_workflow_has_a_template(catalog):
    for r in catalog.workflows.values():
        assert "python" in r.templates, r.name
        assert r.tools, r.name


def test_registry_tooling_is_not_a_package(catalog):
    assert "biobb_mcp" in DENYLIST
    assert "biobb_mcp" not in catalog.packages


def test_entry_points_formats():
    setup = '''entry_points={"console_scripts": ["a = pkg.mod.a:main", "b = pkg.mod.b:B.main"]}'''
    assert entry_points(setup) == {"a": "pkg.mod.a", "b": "pkg.mod.b"}


def test_pick_release_requires_bioconda():
    class FakeSources:
        def tags(self, pkg):
            return ["v5.4.1", "v5.4.0", "v5.3.0", "nightly"]

        def bioconda_main_versions(self, pkg):
            return ["5.3.0", "5.4.0"]

    tag, version, reason = pick_release(FakeSources(), "biobb_x")  # type: ignore[arg-type]
    assert (tag, version) == ("v5.4.0", "5.4.0")
    assert "5.4.1" in reason


def test_search_blocks(catalog):
    names = [b.name for b, _ in search_blocks(catalog, "gromacs topology", limit=3)]
    assert "pdb2gmx" in names
    xtc = {b.name for b, _ in search_blocks(catalog, "", consumes="xtc", limit=50)}
    assert {"gmx_rms", "gmx_rgyr", "gmx_image"} <= xtc
    assert search_blocks(catalog, "rmsd", consumes="xtc", limit=5)


def test_search_workflows_lysozyme(catalog):
    res = search_workflows(catalog, "lysozyme crystal structure simulate in water neutral relaxed equilibration")
    assert res[0][0].name == "biobb_wf_md_setup"


def test_search_workflows_specific(catalog):
    cases = {
        "dock a ligand into a protein pocket": "biobb_wf_virtual-screening_fpocket",
        "dna helical parameters": "biobb_wf_dna_helparms",
        "free energy of a mutation": "biobb_wf_pmx_tutorial",
        "check structure of a pdb": "biobb_wf_structure_checking",
    }
    for q, wf in cases.items():
        assert search_workflows(catalog, q)[0][0].name == wf, q
