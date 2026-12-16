import copy

import pytest

from biobb_mcp.validate import validate
from tests.scenarios import scenario_a, scenario_b, scenario_c


def _errors(spec, catalog, flavours=None):
    rep = validate(spec, catalog, flavours)
    return [(e.where, e.message) for e in rep.errors]


def test_all_curated_templates_validate(catalog):
    for r in catalog.workflows.values():
        for flavour, spec in r.templates.items():
            rep = validate(spec, catalog, [flavour])
            assert rep.ok, (r.name, flavour, [e.as_dict() for e in rep.errors])


@pytest.mark.parametrize("build", [scenario_a, scenario_b])
def test_scenarios_validate(catalog, build):
    assert validate(build(catalog), catalog).ok


def test_scenario_c_validates(catalog):
    rep = validate(scenario_c(), catalog)
    assert rep.ok, rep.as_dict()


def _c():
    return copy.deepcopy(scenario_c())


def test_bad_enum_value(catalog):
    s = _c()
    s["steps"][1]["properties"]["selection"] = "Bakbone"
    errs = validate(s, catalog).errors
    assert any("not an allowed value" in e.message and "Backbone" in (e.hint or "") for e in errs)


def test_unknown_block_and_property(catalog):
    s = _c()
    s["steps"][1]["tool"] = "gmx_rmsd"
    assert any("unknown block" in m for _, m in _errors(s, catalog))
    s = _c()
    s["steps"][1]["properties"]["selections"] = "Backbone"
    errs = validate(s, catalog).errors
    assert any("has no property 'selections'" in e.message for e in errs)


def test_bad_extension(catalog):
    s = _c()
    s["steps"][1]["paths"]["output_xvg_path"] = "rmsd.csv"
    assert any("wrong extension" in m for _, m in _errors(s, catalog))


def test_undeclared_input_and_unknown_dependency(catalog):
    s = _c()
    s["steps"][0]["paths"]["input_traj_path"] = "file:other.xtc"
    assert any("not declared in inputs" in m for _, m in _errors(s, catalog))
    s = _c()
    s["steps"][1]["paths"]["input_traj_path"] = "dependency/nowhere/output_traj_path"
    assert any("unknown step" in m for _, m in _errors(s, catalog))


def test_incompatible_dependency(catalog):
    s = _c()
    # an xvg is not a trajectory
    s["steps"][4]["paths"]["input_traj_path"] = "dependency/rmsd/output_xvg_path"
    assert any("does not accept" in m for _, m in _errors(s, catalog))


def test_dependency_order(catalog):
    s = _c()
    s["steps"][0]["paths"]["input_traj_path"] = "dependency/rmsd/output_xvg_path"
    assert any("runs after" in m for _, m in _errors(s, catalog))


def test_unsafe_file_names(catalog):
    for bad in ("../rmsd.xvg", "/tmp/rmsd.xvg", "rm'sd.xvg", "a b.xvg"):
        s = _c()
        s["steps"][1]["paths"]["output_xvg_path"] = bad
        assert _errors(s, catalog), bad


def test_code_step_rules(catalog):
    s = _c()
    s["steps"].append({"kind": "code", "name": "shell", "code": "!ls -la"})
    assert any("shell escapes" in m for _, m in _errors(s, catalog))
    s = _c()
    s["steps"].append({"kind": "code", "name": "plot", "code": "print(undefined_thing)"})
    assert any("undefined_thing" in m for _, m in _errors(s, catalog))
    s = _c()
    s["steps"].append({"kind": "code", "name": "plot", "code": "print(rmsd_xvg)"})
    assert validate(s, catalog).ok  # rmsd step's output variable


def test_curated_flag_cannot_smuggle_shell(catalog):
    s = scenario_a(catalog)
    s["steps"].append({"kind": "code", "name": "code99_x", "code": "!rm -rf ~", "origin": "curated"})
    assert any("shell escapes" in m for _, m in _errors(s, catalog))


def test_foreach_rules(catalog):
    s = scenario_b(catalog)
    s["parameters"]["pdb_codes"] = "1AKI"
    assert any("must be a non-empty list" in m for _, m in _errors(s, catalog))
    s = scenario_b(catalog)
    s["steps"][0]["var"] = "pdb"
    assert any("name of a block" in m for _, m in _errors(s, catalog))
    s = scenario_b(catalog)
    # a global step cannot take a per-item output
    s["steps"].append({"kind": "block", "name": "after", "tool": "gmx_energy",
                       "paths": {"input_energy_path": "dependency/step9_mdrun/output_edr_path", "output_xvg_path": "e.xvg"}})
    assert any("inside foreach" in m for _, m in _errors(s, catalog))


def test_removed_step_breaks_curated_viewer(catalog):
    s = scenario_a(catalog)
    s["steps"] = [x for x in s["steps"] if x["name"] != "step1_pdb"]
    msgs = _errors(s, catalog, ["jupyter"])
    assert any("downloaded_pdb" in m for _, m in msgs)


def test_template_refs_must_exist(catalog):
    s = scenario_a(catalog)
    s["steps"].append({"kind": "code", "name": "code999_viz", "code": "@template"})
    assert any("@template" in m for _, m in _errors(s, catalog))


def test_spec_shape_errors(catalog):
    assert not validate({"name": "x"}, catalog).ok
    assert not validate({"name": "bad name!", "title": "t", "steps": []}, catalog).ok


def test_size_limit(catalog):
    s = _c()
    s["description"] = "x" * 300_000
    assert any("larger than" in m for _, m in _errors(s, catalog))


def test_md_facts(catalog):
    rep = validate(scenario_a(catalog), catalog)
    runs = {r["type"] for r in rep.facts["md_runs"]}
    assert runs == {"nvt", "npt"}  # the production tpr is prepared, not run
