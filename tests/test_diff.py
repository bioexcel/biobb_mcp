from biobb_mcp.catalog.diff import diff_catalogs
from biobb_mcp.catalog.model import Port, Property


def _copy(catalog):
    return catalog.model_copy(deep=True)


def test_no_change(catalog):
    assert diff_catalogs(catalog, _copy(catalog)).classification == "none"


def test_version_bump_and_new_block_are_additive(catalog):
    new = _copy(catalog)
    new.packages["biobb_gromacs"].version = "9.9.9"
    blk = new.blocks["genion"].model_copy(deep=True)
    blk.name = "genion_new"
    new.blocks["genion_new"] = blk
    new.blocks["genion"].properties.append(Property(name="brand_new", type="boolean", default=False))
    d = diff_catalogs(catalog, new)
    assert d.classification == "additive", d.markdown(catalog, new)


def test_new_package_is_additive(catalog):
    new = _copy(catalog)
    pk = new.packages["biobb_cp2k"].model_copy(deep=True)
    pk.name = "biobb_lsvs"
    new.packages["biobb_lsvs"] = pk
    assert diff_catalogs(catalog, new).classification == "additive"


def test_removed_property_is_breaking(catalog):
    new = _copy(catalog)
    new.blocks["genion"].properties = [p for p in new.blocks["genion"].properties if p.name != "neutral"]
    d = diff_catalogs(catalog, new)
    assert d.classification == "breaking"
    assert any("neutral" in c.what for c in d.changes)


def test_enum_value_used_by_curated_workflow_is_breaking(catalog):
    new = _copy(catalog)
    p = new.blocks["pdb2gmx"].prop("force_field")
    p.enum = [v for v in p.enum if v != "amber99sb-ildn"]
    assert diff_catalogs(catalog, new).classification == "breaking"


def test_new_required_port_and_retired_package_are_breaking(catalog):
    new = _copy(catalog)
    new.blocks["genion"].ports.append(Port(name="input_extra_path", io="input", required=True))
    assert diff_catalogs(catalog, new).classification == "breaking"
    new = _copy(catalog)
    del new.packages["biobb_cp2k"]
    for b in [b for b in new.blocks.values() if b.package == "biobb_cp2k"]:
        del new.blocks[b.name]
    assert diff_catalogs(catalog, new).classification == "breaking"
